"""Customer-related fee revenue by product AND affiliate bank (ASC 606 disaggregation, XBRL ProductOrServiceAxis).

Available in Zions' XBRL from the Q3 2020 10-Q (with Q3 2019 comparatives) onward.
Output: data/interim/fee_products_long.parquet  (metric = FEE_*, segment = bank / Other / Consolidated)
"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pandas as pd
from normalize_income import build_series, METRICS as CM

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTERIM = ROOT / 'data' / 'interim'

PRODUCTS = {
    'ProductsAndServicesCommercialAccountFeesMember': ('FEE_COMMERCIAL_ACCOUNT', 'Commercial account fees'),
    'ProductsAndServicesCardFeesMember': ('FEE_CARD', 'Card fees'),
    'ProductsAndServicesRetailAndBusinessBankingFeesMember': ('FEE_RETAIL_BUSINESS_BANKING', 'Retail & business banking fees'),
    'ProductsAndServicesCapitalMarketsAndForeignExchangeFeesMember': ('FEE_CAPITAL_MARKETS', 'Capital markets & FX fees'),
    'ProductsAndServicesCapitalMarketsFeesMember': ('FEE_CAPITAL_MARKETS', 'Capital markets & FX fees'),
    'ProductsAndServicesWealthManagementFeesMember': ('FEE_WEALTH', 'Wealth management & trust fees'),
    'ProductsAndServicesWealthManagementAndTrustFeesMember': ('FEE_WEALTH', 'Wealth management & trust fees'),
    'ProductsAndServicesOtherCustomerRelatedFeesMember': ('FEE_OTHER_CUSTOMER', 'Other customer-related fees'),
}
BANKS = {
    'ZionsBankSegmentMember': 'Zions Bank', 'AmegyCorporationSegmentMember': 'Amegy Bank',
    'CaliforniaBankAndTrustSegmentMember': 'California Bank & Trust',
    'NationalBankOfArizonaSegmentMember': 'National Bank of Arizona', 'NevadaStateBankSegmentMember': 'Nevada State Bank',
    'VectraBankColoradoSegmentMember': 'Vectra Bank Colorado',
    'CommerceBankOfWashingtonSegmentMember': 'Commerce Bank of Washington',
    'TheCommerceBankNorthwestSegmentMember': 'Commerce Bank of Washington',
}
FEE_METRICS = {v[0]: v[1] for v in PRODUCTS.values()}


def main():
    x = pd.read_parquet(INTERIM / 'xbrl_facts.parquet')
    x = x[x.concept == 'RevenueFromContractWithCustomerExcludingAssessedTax'].copy()
    rows = []
    for r in x.itertuples():
        d = json.loads(r.dims) if r.dims else {}
        prod = PRODUCTS.get(d.get('ProductOrServiceAxis'))
        if not prod or not r.start:
            continue
        other = set(d) - {'ProductOrServiceAxis', 'StatementBusinessSegmentsAxis', 'ConsolidationItemsAxis'}
        if other:
            continue
        if 'StatementBusinessSegmentsAxis' in d:
            seg = BANKS.get(d['StatementBusinessSegmentsAxis'])
        elif d.get('ConsolidationItemsAxis') == 'CorporateReconcilingItemsAndEliminationsMember':
            seg = 'Other'
        elif 'ConsolidationItemsAxis' not in d:
            seg = 'Consolidated'
        else:
            seg = None
        if seg is None:
            continue
        s, e = pd.Timestamp(r.start), pd.Timestamp(r.end)
        months = round((e - s).days / 30.44)
        rows.append(dict(segment=seg, metric=prod[0], accession=r.accession, form=r.form, filed=r.filed,
                         period_of_report=r.report_date, start=s, end=e, months=months, value=r.value))
    f = pd.DataFrame(rows).drop_duplicates(['segment', 'metric', 'accession', 'start', 'end'])
    for k, name in FEE_METRICS.items():
        CM.setdefault(k, ('Fees by product', name, True))
    por = f.drop_duplicates('accession').set_index('accession').period_of_report.to_dict()
    out = []
    for seg, g in f.groupby('segment'):
        s = build_series(g.assign(col=0), por)
        s['segment'] = seg
        out.append(s)
    fp = pd.concat(out, ignore_index=True)
    fp.to_parquet(INTERIM / 'fee_products_long.parquet')
    q = fp[(fp.period_type == 'Q') & (fp.basis == 'restated')]
    print(q.groupby('segment').period_end.agg(['min', 'max', 'count']).to_string())
    tot = q[q.segment != 'Consolidated'].groupby(['metric', 'period_end']).value.sum()
    con = q[q.segment == 'Consolidated'].set_index(['metric', 'period_end']).value
    d = (tot - con).dropna()
    print('banks+Other vs Consolidated: periods', len(d), 'max |diff| $M', d.abs().max() / 1e6)


if __name__ == '__main__':
    main()
