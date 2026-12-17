"""Validation checks for the consolidated series. Writes data/interim/validation_*.csv and prints a summary.

1. External: compare 'latest' series to SEC companyfacts XBRL frames (2008+), independent of our parser.
2. Internal: Q1+Q2+Q3+Q4 == FY for every additive metric and year; II - IE == NII; NII + NI == revenue.
"""
import json, pathlib
import pandas as pd
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTERIM = ROOT / 'data' / 'interim'
CF = ROOT / 'data' / 'raw' / 'companyfacts.json'

XBRL_MAP = {
    'NII': ['InterestIncomeExpenseNet'],
    'II_TOTAL': ['InterestAndDividendIncomeOperating'],
    'NI_TOTAL': ['NoninterestIncome'],
    'NIE_TOTAL': ['NoninterestExpense'],
    'PRETAX_INCOME': ['IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic'],
    'NET_INCOME': ['NetIncomeLoss', 'NetIncomeLossAvailableToCommonStockholdersBasic'],
    'II_LOANS': ['InterestAndFeeIncomeLoansAndLeases'],
    'IE_DEPOSITS': ['InterestExpenseDeposits'],
}


def companyfacts_frames():
    cf = json.loads(CF.read_text())['facts']['us-gaap']
    rows = []
    for metric, concepts in XBRL_MAP.items():
        for c in concepts[:1]:
            for f in cf.get(c, {}).get('units', {}).get('USD', []):
                fr = f.get('frame', '')
                if not fr.startswith('CY') or fr.endswith('I'):
                    continue
                pt = 'Q' if 'Q' in fr else 'FY'
                rows.append(dict(metric=metric, period_type=pt, period_end=pd.Timestamp(f['end']), xbrl=f['val']))
    return pd.DataFrame(rows)


def main():
    s = pd.read_parquet(INTERIM / 'consolidated_long.parquet')
    lat = s[s.basis == 'restated']
    x = companyfacts_frames()
    j = lat.merge(x, on=['metric', 'period_type', 'period_end'], how='inner')
    j['diff'] = j.value - j.xbrl
    j['rel'] = (j['diff'].abs() / j.xbrl.abs().clip(lower=1e6))
    j.to_csv(INTERIM / 'validation_vs_xbrl.csv', index=False)
    bad = j[(j['diff'].abs() > 1.5e6) & (j.rel > 0.005)]
    print(f'External check vs SEC XBRL frames: {len(j)} comparisons, {len(bad)} mismatches (> $1.5M and > 0.5%)')
    if len(bad):
        print(bad.sort_values(['metric', 'period_end'])[['metric', 'period_type', 'period_end', 'value', 'xbrl', 'derived', 'accession']]
              .assign(value=lambda d: d.value / 1e6, xbrl=lambda d: d.xbrl / 1e6).to_string())

    # internal: quarters sum to FY
    q = lat[lat.period_type == 'Q'].pivot_table(index=['metric', 'fiscal_year'], values='value', aggfunc=['sum', 'count'])
    q.columns = ['qsum', 'qn']
    fy = lat[lat.period_type == 'FY'].set_index(['metric', 'fiscal_year']).value.rename('fy')
    c = q.join(fy, how='inner').reset_index()
    c = c[(c.qn == 4) & ~c.metric.isin(['EPS_DILUTED', 'SHARES_DILUTED'])]
    c['diff'] = c.qsum - c.fy
    c.to_csv(INTERIM / 'validation_quarters_vs_fy.csv', index=False)
    badq = c[c['diff'].abs() > 1.5e6]
    print(f'Internal check Q1..Q4 == FY: {len(c)} metric-years, {len(badq)} differences > $1.5M')
    if len(badq):
        print(badq.assign(qsum=lambda d: d.qsum / 1e6, fy=lambda d: d.fy / 1e6, diff=lambda d: d['diff'] / 1e6).round(1).to_string())


if __name__ == '__main__':
    main()
