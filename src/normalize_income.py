"""Map as-printed income-statement lines to canonical metrics and build quarterly + annual series.

Input : data/interim/text_income_statement.parquet  (every filing, every column, as printed)
Output: data/interim/consolidated_long.parquet with columns
        metric, period_type (Q|FY), period_end, fiscal_year, quarter, basis (first|latest), value, accession, filed, derived
        data/interim/income_line_items.parquet  (as-reported line items with canonical mapping, for audit)
"""
import re, pathlib
import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTERIM = ROOT / 'data' / 'interim'

# (metric, section, regex). First match wins. Sections come from the row-order state machine below.
RULES = [
    # interest income
    ('II_TOTAL', 'interest income', r'^total interest income'),
    ('II_LOANS', 'interest income', r'interest and fees on loans|loans held for sale|^lease financing|^interest on loans'),
    ('II_MONEY_MARKET', 'interest income', r'money market'),
    # interest expense
    ('IE_TOTAL', 'interest expense', r'^total interest expense'),
    ('IE_DEPOSITS', 'interest expense', r'deposit'),
    # spread / provision
    ('NII', 'provision', r'^net interest income$'),
    ('PROVISION', 'provision', r'^total provision for credit losses|^provision for (loan|credit)( and lease)? losses$|^provision for loan and lease losses$'),
    ('NII_AFTER_PROVISION', 'provision', r'^net interest income after provision'),
    # noninterest income (subtotals excluded explicitly)
    ('_SKIP', 'noninterest income', r'^customer-related (noninterest income|fees)$|^less amounts recognized|^noncredit-related losses|recognized in other comprehensive income|^impairment losses on investment securities$'),
    ('NI_TOTAL', 'noninterest income', r'^total (noninterest|other operating) income'),
    ('NI_DEPOSIT_FEES', 'noninterest income', r'service charges (and fees )?on deposit|^commercial account fees|^retail and business banking fees'),
    ('NI_CARD_OTHER_SERVICE_FEES', 'noninterest income', r'^other service charges|^card fees|^other customer-related fees'),
    ('NI_WEALTH', 'noninterest income', r'trust|wealth management|investment management|brokerage'),
    ('NI_LOAN_FEES', 'noninterest income', r'loan sales and servicing|loan-related fees'),
    ('NI_CAPITAL_MARKETS', 'noninterest income', r'capital markets?|trading|underwriting|market making|foreign exchange|nonhedge derivative'),
    ('NI_INVESTMENT_SECURITIES', 'noninterest income', r'securities|dividends and other|investment income|securities conduit|impairment|first security corporation'),
    # noninterest expense
    ('NIE_TOTAL', 'noninterest expense', r'^total (noninterest|other operating) expenses?'),
    ('NIE_SALARIES', 'noninterest expense', r'^salaries'),
    ('NIE_OCCUPANCY_EQUIPMENT_TECH', 'noninterest expense', r'occupancy|furniture|equipment|technology'),
    # bottom line
    ('PRETAX_INCOME', 'bottom line', r'^income( \(loss\))?( from continuing operations)? before income tax'),
    ('INCOME_TAX', 'bottom line', r'^income taxes( \(benefit\))?$|^income tax expense'),
    ('NET_INCOME_CONTROLLING', 'bottom line', r'^net (income|earnings)( \(loss\))? applicable to controlling'),
    ('NET_INCOME_COMMON', 'bottom line', r'^net (income|earnings)( \(loss\))? (applicable|available) to common'),
    ('NET_INCOME', 'bottom line', r'^net (income|earnings)( \(loss\))?$'),
    ('SHARES_DILUTED', 'bottom line', r'^diluted shares|^weighted.*(diluted|common-equivalent)'),
    ('EPS_DILUTED', 'bottom line', r'^diluted: net (income|earnings)|^diluted$|^diluted \(|^net income per (common )?share|^diluted earnings|^diluted net'),
]

METRICS = {  # metric -> (group, display name, additive?)
    'II_LOANS': ('Interest income', 'Interest income: loans & leases', True),
    'II_SECURITIES_OTHER': ('Interest income', 'Interest income: securities & other', True),
    'II_MONEY_MARKET': ('Interest income', 'Interest income: money market investments', True),
    'II_TOTAL': ('Interest income', 'Total interest income', True),
    'IE_DEPOSITS': ('Interest expense', 'Interest expense: deposits', True),
    'IE_BORROWINGS': ('Interest expense', 'Interest expense: borrowings & debt', True),
    'IE_TOTAL': ('Interest expense', 'Total interest expense', True),
    'NII': ('Net interest income', 'Net interest income', True),
    'PROVISION': ('Credit', 'Provision for credit losses', True),
    'NI_DEPOSIT_FEES': ('Noninterest income', 'Deposit account & banking fees', True),
    'NI_CARD_OTHER_SERVICE_FEES': ('Noninterest income', 'Card & other service fees', True),
    'NI_WEALTH': ('Noninterest income', 'Wealth management & trust', True),
    'NI_LOAN_FEES': ('Noninterest income', 'Loan sales, servicing & loan fees', True),
    'NI_CAPITAL_MARKETS': ('Noninterest income', 'Capital markets, trading & FX', True),
    'NI_INVESTMENT_SECURITIES': ('Noninterest income', 'Securities gains & investment income', True),
    'NI_OTHER': ('Noninterest income', 'Other noninterest income', True),
    'NI_TOTAL': ('Noninterest income', 'Total noninterest income', True),
    'REVENUE': ('Revenue', 'Total revenue (NII + noninterest income)', True),
    'NIE_SALARIES': ('Noninterest expense', 'Salaries & benefits', True),
    'NIE_OCCUPANCY_EQUIPMENT_TECH': ('Noninterest expense', 'Occupancy, equipment & technology', True),
    'NIE_OTHER': ('Noninterest expense', 'Other noninterest expense', True),
    'NIE_TOTAL': ('Noninterest expense', 'Total noninterest expense', True),
    'PRETAX_INCOME': ('Earnings', 'Income before income taxes', True),
    'INCOME_TAX': ('Earnings', 'Income taxes', True),
    'NET_INCOME': ('Earnings', 'Net income', True),
    'NET_INCOME_COMMON': ('Earnings', 'Net income to common shareholders', True),
    'EPS_DILUTED': ('Per share', 'Diluted EPS (as reported, not split-adjusted)', False),
    'SHARES_DILUTED': ('Per share', 'Diluted shares (as reported)', False),
}


def assign_sections(g):
    """Row-order state machine; more robust than printed section headers (which vary 1993-2026)."""
    state, out, labels = 'interest income', [], []
    for lab in g.label.fillna('').str.lower():
        if lab == '' and state in ('noninterest income', 'noninterest expense'):
            lab = f'total {state}'  # 1993-95 statements print these totals without a label
        labels.append(lab)
        cur = state
        if re.match(r'^total interest income', lab):
            state = 'interest expense'
        elif re.match(r'^total interest expense', lab):
            state, cur = 'provision', 'interest expense'
        elif re.match(r'^net interest income after provision', lab):
            state = 'noninterest income'
        elif re.match(r'^total (noninterest|other operating) income', lab):
            state = 'noninterest expense'
        elif re.match(r'^total (noninterest|other operating) expense', lab):
            state = 'bottom line'
        if cur == 'interest expense' and re.match(r'^net interest income', lab):
            cur = state = 'provision'
        if cur == 'provision' and re.match(r'^net interest income after', lab):
            cur = 'provision'
        out.append(cur)
    return out, labels


def map_label(section, label):
    lab = label.lower().strip()
    for metric, sec, rx in RULES:
        if sec == section and re.search(rx, lab):
            return metric
    return None


def build_line_items():
    df = pd.read_parquet(INTERIM / 'text_income_statement.parquet')
    df = df.sort_values(['accession', 'col', 'line_no']).copy()
    res = [assign_sections(g) for _, g in df.groupby(['accession', 'col'], sort=False)]
    df['section2'] = np.concatenate([r[0] for r in res])
    df['label'] = np.concatenate([r[1] for r in res])
    df = df[df.label.str.len() > 0]
    df['metric'] = [map_label(s, l) for s, l in zip(df.section2, df.label)]
    # within the bottom line keep only the first occurrence of each metric per column (EPS: last "Diluted")
    df['occ'] = df.groupby(['accession', 'col', 'metric']).cumcount(ascending=True)
    df['occ_rev'] = df.groupby(['accession', 'col', 'metric']).cumcount(ascending=False)
    keep = df.metric.notna() & (df.metric != '_SKIP') & (
        ((df.metric == 'EPS_DILUTED') & (df.occ_rev == 0) & df.value.notna()) |
        ((df.metric != 'EPS_DILUTED') & ((df.occ == 0) | df.metric.str.startswith(('II_', 'IE_', 'NI_', 'NIE_')))))
    df['used'] = keep
    df.to_parquet(INTERIM / 'income_line_items.parquet')
    return df


def wide_by_column(df):
    d = df[df.used].copy()
    d['value'] = d.value.fillna(0.0)
    w = d.pivot_table(index=['accession', 'form', 'filed', 'col', 'start', 'end', 'months'], columns='metric',
                      values='value', aggfunc='sum').reset_index()
    for c in METRICS:
        if c not in w and c not in ('II_SECURITIES_OTHER', 'IE_BORROWINGS', 'NI_OTHER', 'NIE_OTHER', 'REVENUE'):
            w[c] = np.nan
    # remainders guarantee components add to totals
    w['II_SECURITIES_OTHER'] = w.II_TOTAL - w.II_LOANS - w.II_MONEY_MARKET
    w['IE_BORROWINGS'] = w.IE_TOTAL - w.IE_DEPOSITS
    fam = ['NI_DEPOSIT_FEES', 'NI_CARD_OTHER_SERVICE_FEES', 'NI_WEALTH', 'NI_LOAN_FEES', 'NI_CAPITAL_MARKETS', 'NI_INVESTMENT_SECURITIES']
    w['NI_OTHER'] = w.NI_TOTAL - w[fam].fillna(0).sum(axis=1)
    w['NIE_OTHER'] = w.NIE_TOTAL - w[['NIE_SALARIES', 'NIE_OCCUPANCY_EQUIPMENT_TECH']].fillna(0).sum(axis=1)
    w['REVENUE'] = w.NII + w.NI_TOTAL
    # filings that never report a separate provision line (all report NII after provision)
    w['PROVISION'] = w.PROVISION.fillna(w.NII - w.NII_AFTER_PROVISION)
    w['NET_INCOME'] = w.NET_INCOME_CONTROLLING.fillna(w.NET_INCOME) if 'NET_INCOME_CONTROLLING' in w else w.NET_INCOME
    w['NET_INCOME_COMMON'] = w.NET_INCOME_COMMON.fillna(w.NET_INCOME)
    return w


def to_long(w):
    m = w.melt(id_vars=['accession', 'form', 'filed', 'col', 'start', 'end', 'months'],
               value_vars=[c for c in METRICS if c in w], var_name='metric', value_name='value').dropna(subset=['value'])
    return m


def build_series(m, por_by_acc):
    """Choose one value per (metric, period) for each basis and derive single quarters from YTD figures.

    basis 'first'   : as originally reported (earliest filing covering the period)
    basis 'restated': as shown one year later as a prior-year comparative (same filing cycle for all
                      quarters and the full year of a fiscal year, so Q1..Q4 sum to FY); includes pooling
                      restatements and reclassifications. Falls back to 'first' for the most recent year.
    """
    m = m.copy()
    m['por'] = pd.to_datetime(m.accession.map(por_by_acc))
    m['end'] = pd.to_datetime(m.end)
    m['start'] = pd.to_datetime(m.start)
    m = m.sort_values('filed')
    m['is_comparative'] = (m.por.dt.year == m.end.dt.year + 1) & (m.por.dt.month == m.end.dt.month)
    keys = ['metric', 'start', 'end', 'months']
    first = m.groupby(keys).head(1).assign(basis='first')
    comp = m[m.is_comparative].groupby(keys).head(1)
    restated = pd.concat([comp, first[~first.set_index(keys).index.isin(comp.set_index(keys).index)]]).assign(basis='restated')
    p = pd.concat([first, restated])
    add = {k: v[2] for k, v in METRICS.items()}
    rows = []
    for (metric, basis), g in p.groupby(['metric', 'basis']):
        ytd = {(r.end, r.months): r for r in g.itertuples()}
        have_q = set(g[g.months == 3].end)
        for r in g.itertuples():
            if r.months in (3, 12):
                rows.append(dict(metric=metric, basis=basis, period_type='Q' if r.months == 3 else 'FY', period_end=r.end,
                                 value=r.value, accession=r.accession, filed=r.filed, derived=''))
        for (end, months), r in ytd.items():
            if not add[metric] and not (metric == 'EPS_DILUTED' and months == 12):
                continue
            if months in (6, 9, 12) and end not in have_q:
                prev = ytd.get((end - pd.offsets.MonthEnd(3), months - 3))
                if prev is not None:
                    note = f'{months}M minus {months - 3}M YTD' + ('' if add[metric] else ' (approximation: per-share)')
                    rows.append(dict(metric=metric, basis=basis, period_type='Q', period_end=end,
                                     value=r.value - prev.value, accession=r.accession, filed=r.filed, derived=note))
    s = pd.DataFrame(rows)
    s['fiscal_year'] = s.period_end.dt.year
    s['quarter'] = np.where(s.period_type == 'Q', s.period_end.dt.quarter, 0)
    return s


def main():
    df = build_line_items()
    w = wide_by_column(df)
    w.to_parquet(INTERIM / 'income_wide_by_column.parquet')
    por = pd.read_parquet(INTERIM / 'text_income_statement.parquet').groupby('accession').period_of_report.first()
    s = build_series(to_long(w), por.to_dict())
    s.to_parquet(INTERIM / 'consolidated_long.parquet')
    q = s[(s.period_type == 'Q') & (s.basis == 'restated') & (s.metric == 'NII')]
    print('quarters with NII:', len(q), q.period_end.min().date(), '->', q.period_end.max().date())
    print('annual with NII  :', len(s[(s.period_type == 'FY') & (s.basis == 'restated') & (s.metric == 'NII')]))
    unm = df[df.metric.isna() & df.section2.isin(['noninterest income']) & ~df.label.str.match(r'(?i)^other( income)?$')]
    print('unmapped noninterest-income labels (go to Other):', sorted(unm.label.unique())[:40])


if __name__ == '__main__':
    main()
