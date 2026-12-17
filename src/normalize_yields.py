"""Normalize average-balance / yield tables into series by loan type and funding source.

Output: data/interim/yields_long.parquet
  line, measure (interest|avg_balance|yield), basis, period_type, period_end, fiscal_year, quarter, value, derived
"""
import re, pathlib
import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTERIM = ROOT / 'data' / 'interim'

LINES = [  # (line id, display, regex on lowercase label)
    ('LOAN_COMMERCIAL', 'Commercial loans', r'^commercial( [-–] (ppp loans|excluding ppp loans))?$'),
    ('LOAN_CRE', 'Commercial real estate loans', r'^commercial real estate$'),
    ('LOAN_CONSUMER', 'Consumer loans', r'^consumer$'),
    ('LOAN_TOTAL', 'Total loans & leases', r'^total loans( and leases)?$'),
    ('SECURITIES', 'Total securities', r'^total securities( \d)?$|^total investment securities$'),
    ('MONEY_MARKET', 'Money market investments', r'^total money market investments$|^money market investments$'),
    ('EARNING_ASSETS', 'Total interest-earning assets', r'^total interest-earning assets$'),
    ('DEPOSITS_INTEREST_BEARING', 'Interest-bearing deposits', r'^total interest-bearing deposits$'),
    ('DEPOSITS_NONINTEREST_BEARING', 'Noninterest-bearing demand deposits', r'^noninterest-bearing demand deposits$'),
    ('BORROWED_FUNDS', 'Borrowed funds', r'^total borrowed funds$'),
    ('INTEREST_BEARING_LIABILITIES', 'Total interest-bearing liabilities', r'^total interest-bearing liabilities$'),
]
ADDITIVE_SUBLINES = {'LOAN_COMMERCIAL'}  # PPP + ex-PPP rows (2020-2022) are summed


def map_line(lab):
    l = re.sub(r'\s+', ' ', lab.lower()).strip()
    for lid, _, rx in LINES:
        if re.search(rx, l):
            return lid
    return None


def main():
    y = pd.read_parquet(INTERIM / 'yields_raw.parquet')
    y = y[y.year.notna()].copy()
    y['line'] = y.label.map(map_line)
    y = y[y.line.notna()]
    y = y.drop_duplicates(['accession', 'months', 'year', 'label', 'avg_balance', 'interest'])
    # first matching table per filing+months+year+line (skip later duplicate tables); sum PPP split rows
    y['tno_rank'] = y.groupby(['accession', 'months', 'year', 'line']).table_no.rank(method='dense')
    y = y[y.tno_rank == 1]
    agg = y.groupby(['accession', 'form', 'filed', 'period_of_report', 'months', 'year', 'line']).agg(
        avg_balance=('avg_balance', 'sum'), interest=('interest', lambda s: s.sum(min_count=1)), n=('label', 'size'),
        rate=('rate', 'first')).reset_index()
    # recompute the yield for summed rows (PPP + non-PPP)
    multi = agg.n > 1
    agg.loc[multi, 'rate'] = agg.interest / agg.avg_balance * 100 * (12 / agg.months)
    # validation gate: taxable-equivalent interest on earning assets must be within -0.5%..+6% of the income
    # statement's total interest income for the same period; otherwise the table was misread -> drop it
    st = pd.read_parquet(INTERIM / 'income_wide_by_column.parquet')[['accession', 'end', 'months', 'II_TOTAL']]
    st_same = st.groupby(['accession', 'end', 'months']).II_TOTAL.first()   # same filing (same restatement vintage)
    stmt = st.groupby(['end', 'months']).II_TOTAL.median()
    por0 = pd.to_datetime(agg.period_of_report)
    agg['end_s'] = [(pd.Timestamp(int(yr), p.month, 1) + pd.offsets.MonthEnd(0)).strftime('%Y-%m-%d') for yr, p in zip(agg.year, por0)]
    ea = agg[agg.line == 'EARNING_ASSETS'].copy()
    ea['stmt'] = [st_same.get((a_, e, m), stmt.get((e, m), np.nan)) for a_, e, m in zip(ea.accession, ea.end_s, ea.months)]
    ea['ratio'] = ea.interest / ea.stmt
    good = ea[ea.ratio.between(0.995, 1.06)][['accession', 'months', 'year']]
    bad = ea[~ea.ratio.between(0.995, 1.06)]
    print(f'yield tables checked: {len(ea)}; rejected: {len(bad)}')
    if len(bad):
        print(bad[['accession', 'period_of_report', 'months', 'year', 'ratio']].round(3).to_string())
    agg = agg.merge(good, on=['accession', 'months', 'year'])
    agg.drop(columns='end_s').to_csv(INTERIM / 'validation_yields_ok.csv', index=False)
    por = pd.to_datetime(agg.period_of_report)
    agg['period_end'] = [pd.Timestamp(int(yr), p.month, 1) + pd.offsets.MonthEnd(0) for yr, p in zip(agg.year, por)]
    agg['is_comparative'] = (por.dt.year == agg.period_end.dt.year + 1)
    agg = agg.sort_values('filed')
    keys = ['line', 'months', 'period_end']
    first = agg.groupby(keys).head(1).assign(basis='first')
    comp = agg[agg.is_comparative].groupby(keys).head(1)
    rest = pd.concat([comp, first[~first.set_index(keys).index.isin(comp.set_index(keys).index)]]).assign(basis='restated')
    p = pd.concat([first, rest])
    rows = []
    for r in p.itertuples():
        pt = 'Q' if r.months == 3 else ('FY' if r.months == 12 else None)
        if pt is None:
            continue
        for meas, v in (('interest', r.interest), ('avg_balance', r.avg_balance), ('yield', r.rate)):
            if pd.notna(v):
                rows.append(dict(line=r.line, measure=meas, basis=r.basis, period_type=pt, period_end=r.period_end,
                                 value=v, accession=r.accession, derived=''))
    s = pd.DataFrame(rows)
    # Q4 from FY and Q1..Q3 of the same basis: interest exact; balance approximate (4*FY - Q1..Q3); yield annualized
    add = []
    for (line, basis), g in s.groupby(['line', 'basis']):
        q = g[g.period_type == 'Q'].pivot_table(index='period_end', columns='measure', values='value')
        fy = g[g.period_type == 'FY'].pivot_table(index='period_end', columns='measure', values='value')
        for end, f in fy.iterrows():
            qs = [end - pd.offsets.MonthEnd(k) for k in (9, 6, 3)]
            if end in q.index or not all(x in q.index for x in qs):
                continue
            prior = q.loc[qs]
            if 'interest' in f and pd.notna(f.get('interest')) and prior['interest'].notna().all():
                qi = f['interest'] - prior['interest'].sum()
                add.append(dict(line=line, measure='interest', basis=basis, period_type='Q', period_end=end, value=qi,
                                accession='', derived='FY minus Q1-Q3'))
            if pd.notna(f.get('avg_balance')) and prior['avg_balance'].notna().all():
                qb = 4 * f['avg_balance'] - prior['avg_balance'].sum()
                add.append(dict(line=line, measure='avg_balance', basis=basis, period_type='Q', period_end=end, value=qb,
                                accession='', derived='approx: 4xFY avg minus Q1-Q3'))
                if 'interest' in f and pd.notna(f.get('interest')) and prior['interest'].notna().all() and qb:
                    add.append(dict(line=line, measure='yield', basis=basis, period_type='Q', period_end=end,
                                    value=qi * 4 / qb * 100, accession='', derived='approx: annualized Q4'))
    s = pd.concat([s, pd.DataFrame(add)], ignore_index=True)
    s['fiscal_year'] = s.period_end.dt.year
    s['quarter'] = np.where(s.period_type == 'Q', s.period_end.dt.quarter, 0)
    s.to_parquet(INTERIM / 'yields_long.parquet')
    q = s[(s.measure == 'interest') & (s.period_type == 'Q') & (s.basis == 'restated')]
    print(q.groupby('line').period_end.agg(['min', 'max', 'count']).to_string())
    # check: loan-type interest sums to total loans interest (excl. loans held for sale)
    piv = q.pivot_table(index='period_end', columns='line', values='value')
    if {'LOAN_COMMERCIAL', 'LOAN_CRE', 'LOAN_CONSUMER', 'LOAN_TOTAL'} <= set(piv.columns):
        d = (piv.LOAN_COMMERCIAL + piv.LOAN_CRE + piv.LOAN_CONSUMER - piv.LOAN_TOTAL).dropna()
        print('loan types vs total loans interest: periods', len(d), 'max |diff| $M', round(d.abs().max() / 1e6, 2))


if __name__ == '__main__':
    main()
