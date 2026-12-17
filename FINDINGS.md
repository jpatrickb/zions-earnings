# Zions Bancorporation earnings dataset: data-source investigation

_Investigated 2026-12-16. CIK 0000109380 (ZIONS BANCORPORATION, NATIONAL ASSOCIATION /UT/)._

## Sources (all free, from SEC EDGAR, no API key; SEC only asks for a User-Agent header)

| # | Source | What it gives | Breakdowns | History | Format |
|---|--------|---------------|------------|---------|--------|
| A | `data.sec.gov/api/xbrl/companyfacts/CIK0000109380.json` | Consolidated totals: interest income (loans, securities, money market), interest expense, NII, noninterest income, noninterest expense, provision, pre-tax income, net income, EPS | **None** (dimensions are stripped) | 2008 → Q3 2026 | JSON, one call |
| B | Each 10-Q/10-K XBRL instance (`*_htm.xml`) | Everything in A **plus** the dimensional facts and Zions' custom tags | **Segment (affiliate bank)**, **Product × Segment** fee revenue, fee line items | ~2009 → present (axis names change, see below) | XML, about 60 filings |
| C | Each 10-Q/10-K HTML, MD&A table "Average Balance Sheets, Yields, and Rates" | Interest income **and** average balance **and** yield by loan category | **Commercial / Commercial Real Estate / Consumer** loans; deposit types | All years (HTML) | HTML table scrape |
| D (optional) | FFIEC Call Reports (Zions Bancorporation, N.A., since the 2018 holding-company merger) | Very granular interest/fee income by loan type | Regulatory loan categories | Quarterly | CSV/XBRL from FFIEC CDR |

**Monthly data does not exist** in any public filing. Quarterly is the finest grain available.

## What each breakdown looks like (example: Q3 2026 10-Q)

**Segments (affiliate banks)**: Zions Bank, Amegy, California Bank & Trust, National Bank of Arizona,
Nevada State Bank, Vectra Bank Colorado, The Commerce Bank of Washington/NW, plus "Other/Corporate".
Per segment: Net interest income, Noninterest income, Revenue, Provision, Noninterest expense (incl. salaries, IT, occupancy),
Pre-tax income, Average loans, Average deposits.

**Products (fee revenue, ASC 606)**, each one also split by segment (since 2018):
Commercial account fees, Card fees, Retail & business banking fees, Capital markets & FX fees,
Wealth management fees, Other customer-related fees.
The income statement also adds Loan-related fees & income, Capital markets fees & income (incl. non-606),
securities gains, and investment income.

**Customer-type proxy**: Zions does **not** report revenue by "commercial vs small business vs individual" customers.
The closest reported view is interest income by loan category from source C:
Q3 2026: Commercial $461M, Commercial real estate $220M, Consumer $205M (taxable-equivalent basis), with balances and yields.
"Retail & business banking fees" is the only fee line aimed at small businesses and individuals.

## Parsing considerations (already confirmed)

1. **Axis names change over time.** Segments use `StatementBusinessSegmentsAxis` in recent filings but `LegalEntityAxis`
   in about 2013–2018, and member names vary (`CaliforniaBankTrustMember` vs `CaliforniaBankAndTrustSegmentMember`).
   We need a normalization map from (axis, member) to a canonical segment name.
2. **Concept names change.** Fee lines were reorganized in 2018 (ASC 606), and custom tags differ by year
   (e.g. `ServiceChargesandFeesonDepositAccounts` → `CommercialAccountFees`). We need a concept-to-canonical-line-item map,
   with notes where a series breaks.
3. **Q4 is not reported directly.** 10-Ks give full year, so Q4 = FY − 9-month YTD (from Q3 10-Q).
4. **Restatements and recasts.** Each filing also re-reports prior periods. Keep both "as first reported" and "latest
   reported" values, and default to the latest value.
5. Recent values are rounded to $1M in XBRL (decimals=-6).

## Prototype code
- `src/xbrl_parse.py`: parses an XBRL instance into flat facts (concept, period, dimensions, value). Tested on 2013, 2018 and 2026 filings.
- `data/raw/`: cached downloads (submissions index, companyfacts, three sample filings).

## Proposed pipeline
1. `fetch.py`: list every 10-Q/10-K from the submissions JSON and download the XBRL instance and primary HTML (rate-limited, cached).
2. `extract_xbrl.py`: write all facts to a long table `facts.parquet` (filing, concept, start, end, dims, value).
3. `extract_yields.py`: scrape the average-balance/yield table, giving loan-category interest income, balances and yields.
4. `normalize.py`: apply the segment, product and line-item maps, derive Q4, choose the latest-reported value,
   and output a tidy table `period | period_type (Q/FY) | category | segment | product | metric | value`.
5. `build_workbook.py`: build the Excel workbook (see below).

## Proposed workbook
- **Data**: one long, tidy table (Excel Table object) that feeds everything else.
- **Dashboard**: dropdown toggles (Metric, Frequency Q/FY, Segment or Product view, Start and end date),
  with formula-driven chart ranges, so the charts redraw when a toggle changes:
  1. Time-series line for the selected metric (consolidated)
  2. Stacked column by segment (affiliate bank)
  3. Stacked column of fee revenue by product
  4. Loan-category interest income (Commercial / CRE / Consumer) and yields
- **Pivot-ready sheets** for free analysis: Income Statement (wide, by quarter), Segments, Fee Products, Loan Yields.
- **Sources & Notes**: every number traces back to its accession number and XBRL concept; definitions; series breaks.
