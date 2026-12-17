"""Normalize affiliate-bank segment tables into quarterly/annual series.

Input : data/interim/segments_raw.parquet, data/interim/consolidated_long.parquet (for checks)
Output: data/interim/segments_long.parquet
        segment, metric, basis, period_type, period_end, fiscal_year, quarter, value, accession, derived
"""
import re, pathlib, sys
import numpy as np
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from normalize_income import build_series

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTERIM = ROOT / 'data' / 'interim'

RULES = [
    ('SEG_NII', r'^net interest income( \d)?$'),
    ('SEG_PROVISION', r'^provision (\(credit\) )?for (loan|credit) losses$'),
    ('SEG_NI_TOTAL', r'^(total )?non-?interest income( \d)?$'),
    ('SEG_NIE_TOTAL', r'^(total )?noninterest expense ?(\(?\d\)?)?$'),
    ('SEG_PRETAX', r'^(net )?(income|loss)( \(loss\))?( from continuing operations)? before (income )?taxes'),
    ('SEG_NET_INCOME', r'^net (income|loss)( \(loss\))?( applicable to controlling interest)?$'),
    ('SEG_NET_INCOME_COMMON', r'^net (earnings|income|loss)( \(loss\))? applicable to ?common'),
    ('SEG_AVG_ASSETS', r'^(total )?assets$'),
    ('SEG_AVG_LOANS', r'^net loans and leases|^total (average )?loans( and leases)?$'),
    ('SEG_AVG_DEPOSITS', r'^(total )?(average )?deposits$'),
    ('SEG_MINORITY', r'^minority interest$|^net income \(loss\) applicable to noncontrolling'),
    ('SEG_TAX', r'^income tax(es)?( expense)?( \(benefit\))?$'),
]

METRICS = {
    'SEG_NII': ('Net interest income', True),
    'SEG_NI_TOTAL': ('Noninterest income', True),
    'SEG_REVENUE': ('Total revenue (NII + noninterest income)', True),
    'SEG_PROVISION': ('Provision for credit losses', True),
    'SEG_NIE_TOTAL': ('Noninterest expense', True),
    'SEG_PRETAX': ('Income before income taxes', True),
    'SEG_NET_INCOME': ('Net income', True),
    'SEG_AVG_LOANS': ('Average loans & leases', False),
    'SEG_AVG_DEPOSITS': ('Average deposits', False),
    'SEG_AVG_ASSETS': ('Average assets', False),
}


def map_label(lab):
    l = re.sub(r'\s+', ' ', lab.lower()).strip()
    for m, rx in RULES:
        if re.search(rx, l):
            return m
    return None


def main():
    raw = pd.read_parquet(INTERIM / 'segments_raw.parquet')
    # keep only segment income tables (those that include a net interest income row)
    has_nii = raw.groupby(['accession', 'table_id']).label.apply(lambda s: s.str.match(r'(?i)^net interest income').any())
    raw = raw.set_index(['accession', 'table_id']).loc[has_nii[has_nii].index].reset_index()
    raw = raw[raw.months.notna() & raw.year.notna()]
    raw['metric'] = raw.label.map(map_label)
    raw = raw[raw.metric.notna()]
    # first occurrence of a metric within a table/segment/year (e.g. "Net income" before per-share rows)
    raw = raw.drop_duplicates(['accession', 'table_id', 'segment', 'year', 'metric'])
    w = raw.pivot_table(index=['accession', 'form', 'filed', 'period_of_report', 'table_id', 'months', 'segment', 'year'],
                        columns='metric', values='value', aggfunc='first').reset_index()
    for c in [r[0] for r in RULES]:
        if c not in w:
            w[c] = np.nan
    # derivations where a filing does not print the line
    w['SEG_PRETAX'] = w.SEG_PRETAX.fillna(w.SEG_NET_INCOME + w.SEG_TAX.fillna(0) + w.SEG_MINORITY.fillna(0))
    w['SEG_NIE_TOTAL'] = w.SEG_NIE_TOTAL.fillna(w.SEG_NII - w.SEG_PROVISION.fillna(0) + w.SEG_NI_TOTAL - w.SEG_PRETAX)
    w['SEG_REVENUE'] = w.SEG_NII + w.SEG_NI_TOTAL
    # period: a table column = (year, months) ending at the filing's period month
    por = pd.to_datetime(w.period_of_report)
    w['end'] = [pd.Timestamp(int(y), int(p.month), 1) + pd.offsets.MonthEnd(0) for y, p in zip(w.year, por)]
    w['start'] = [e - pd.offsets.MonthBegin(int(m)) for e, m in zip(w.end, w.months)]
    w['end'] = w.end.dt.strftime('%Y-%m-%d')
    w['start'] = w.start.dt.strftime('%Y-%m-%d')

    # ---- panel groups: a segment table is printed as 2-3 panels; the last one carries "Consolidated".
    # Validate each group (per period column) against the income statement: sum of banks == statement NII.
    # This rejects look-alike MD&A tables (e.g. with "% change" columns) and fixes 1000x unit errors.
    tabs = w[['accession', 'table_id']].drop_duplicates().sort_values(['accession', 'table_id'])
    has_con = set(map(tuple, w[w.segment == 'Consolidated'][['accession', 'table_id']].drop_duplicates().values))
    grp, cur_acc, g = [], None, 0
    for acc, tid in tabs.values:
        if acc != cur_acc:
            cur_acc, g = acc, 0
        grp.append(g)
        if (acc, tid) in has_con:
            g += 1
    tabs['group'] = grp
    w = w.merge(tabs, on=['accession', 'table_id'])
    allv = pd.read_parquet(INTERIM / 'income_wide_by_column.parquet')[['accession', 'end', 'months', 'NII']]
    stmt = allv.groupby(['accession', 'end', 'months']).NII.first()
    stmt_any = allv.groupby(['end', 'months']).NII.median()
    banks = w[w.segment != 'Consolidated'].groupby(['accession', 'group', 'end', 'months']).SEG_NII.sum()
    cons_ = w[w.segment == 'Consolidated'].groupby(['accession', 'group', 'end', 'months']).SEG_NII.first()
    chk = pd.DataFrame({'banks': banks, 'cons': cons_}).reset_index()
    chk['stmt'] = [stmt.get((a_, e, m), stmt_any.get((e, m), np.nan)) for a_, e, _, m in
                   zip(chk.accession, chk.end, chk.group, chk.months)]
    tol = lambda x: np.maximum(2.5e6, 0.006 * x.abs())
    chk['scale'] = np.where((chk.banks / chk.stmt).between(900, 1100), 1e-3, 1.0)
    chk['ok'] = ((chk.banks * chk.scale - chk.stmt).abs() <= tol(chk.stmt)) & \
                (chk.cons.isna() | ((chk.cons * chk.scale - chk.stmt).abs() <= tol(chk.stmt)))
    chk.to_csv(INTERIM / 'validation_segment_groups.csv', index=False)
    print(f"segment panel groups x periods: {len(chk)}; pass: {int(chk.ok.sum())}; fail: {int((~chk.ok).sum())}; "
          f"rescaled from thousands: {int((chk.scale < 1).sum())}")
    w = w.merge(chk[['accession', 'group', 'end', 'months', 'scale', 'ok']], on=['accession', 'group', 'end', 'months'], how='left')
    num = [c for c in w.columns if c.startswith('SEG_')]
    w[num] = w[num].mul(w.scale.fillna(1.0), axis=0)
    w = w[w.ok.fillna(False).astype(bool)]
    # sanity guard: a single bank's flow cannot exceed 3x the whole company's NII for the period
    lim = 3 * w.apply(lambda r: abs(stmt_any.get((r.end, r.months), np.nan)), axis=1)
    for c in ['SEG_NII', 'SEG_NI_TOTAL', 'SEG_REVENUE', 'SEG_PROVISION', 'SEG_NIE_TOTAL', 'SEG_PRETAX', 'SEG_NET_INCOME']:
        bad = w[c].abs() > lim
        if bad.any():
            print(f'  sanity guard: blanked {int(bad.sum())} implausible {c} values')
        w.loc[bad, c] = np.nan
    # a table can be duplicated (e.g. 10-Q/A); de-dup per accession/segment/period
    w = w.drop_duplicates(['accession', 'segment', 'end', 'months'])
    # a bank acquired mid-year (Amegy, Dec 2005) has a full-year column but no 9-month column: its
    # earlier year-to-date is zero, which lets Q4 be derived
    fy = w[w.months == 12]
    for r in fy.itertuples():
        same = w[(w.segment == r.segment) & (w.end.str[:4] == r.end[:4]) & (w.months < 12)]
        if same.empty and not w[(w.end.str[:4] == r.end[:4]) & (w.months == 9)].empty:
            z = w.loc[[r.Index]].copy()
            z['months'] = 9
            z['end'] = (pd.Timestamp(r.end) - pd.offsets.MonthEnd(3)).strftime('%Y-%m-%d')
            z['start'] = r.start
            for c in num:
                z[c] = 0.0 if METRICS.get(c, ('', True))[1] else np.nan
            w = pd.concat([w, z])

    out = []
    from normalize_income import METRICS as CM
    for seg, g in w.groupby('segment'):
        m = g.melt(id_vars=['accession', 'form', 'filed', 'start', 'end', 'months'], value_vars=list(METRICS),
                   var_name='metric', value_name='value').dropna(subset=['value'])
        m['col'] = 0
        # build_series uses the additive flag from the consolidated METRICS table: register ours
        for k, (name, add) in METRICS.items():
            CM.setdefault(k, ('Segment', name, add))
        porm = g.drop_duplicates('accession').set_index('accession').period_of_report.to_dict()
        s = build_series(m, porm)
        s['segment'] = seg
        out.append(s)
    seg = pd.concat(out, ignore_index=True)
    seg.to_parquet(INTERIM / 'segments_long.parquet')
    q = seg[(seg.metric == 'SEG_NII') & (seg.period_type == 'Q') & (seg.basis == 'restated')]
    print(q.groupby('segment').period_end.agg(['min', 'max', 'count']).to_string())

    # ---- check: sum of segments (excl. Consolidated) == Consolidated
    s2 = seg[(seg.basis == 'restated') & seg.metric.isin(['SEG_NII', 'SEG_NI_TOTAL', 'SEG_NET_INCOME'])]
    tot = s2[s2.segment != 'Consolidated'].groupby(['metric', 'period_type', 'period_end']).value.sum()
    con = s2[s2.segment == 'Consolidated'].set_index(['metric', 'period_type', 'period_end']).value
    d = (tot - con).dropna()
    print('sum-of-segments vs consolidated: periods', len(d), ' off by > $2M:', int((d.abs() > 2e6).sum()))
    print(d[d.abs() > 2e6].div(1e6).round(1).head(30).to_string())


if __name__ == '__main__':
    main()
