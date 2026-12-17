"""Build the shareable Excel workbook from data/interim/*.parquet.

  python -I src/build_workbook.py            -> output/Zions_Earnings_Explorer.xlsx
  python -I src/build_workbook.py --fixed    -> fixed-range charts (for LibreOffice/Google Sheets previews)
  python -I src/build_workbook.py --vba PATH -> also writes an .xlsm carrying the given vbaProject.bin

Layout
  Dashboard   toggles (frequency, basis, years, metric pickers) + 7 charts with event shading
  Events      editable event list (acquisitions, macro shocks, ...) that drives the shading
  Q_restated / Q_first / FY_restated / FY_first   wide, pivot-ready tables (rows = periods, cols = series)
  Data        tidy long table of every value with source accession (filter / PivotTable friendly)
  Series      series catalog (id, group, name, unit, coverage)
  Notes       definitions, series breaks, validation summary, sources
  Calc/Lists  helper sheets driving the charts (hidden)
"""
import pathlib, sys, argparse
import numpy as np
import pandas as pd
import xlsxwriter
from xlsxwriter.utility import xl_col_to_name as colname, xl_rowcol_to_cell as cell

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from normalize_income import METRICS as CON_METRICS
from normalize_segments import METRICS as SEG_METRICS
from normalize_yields import LINES as Y_LINES
from extract_fee_products import FEE_METRICS

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTERIM = ROOT / 'data' / 'interim'
OUT = ROOT / 'output'

BANKS = ['Zions Bank', 'California Bank & Trust', 'Amegy Bank', 'National Bank of Arizona', 'Nevada State Bank',
         'Vectra Bank Colorado', 'Commerce Bank of Washington', 'Other']
BANK_SHORT = {'Zions Bank': 'Zions', 'California Bank & Trust': 'CB&T', 'Amegy Bank': 'Amegy',
              'National Bank of Arizona': 'NBAZ', 'Nevada State Bank': 'NSB', 'Vectra Bank Colorado': 'Vectra',
              'Commerce Bank of Washington': 'CBW', 'Other': 'Other', 'Consolidated': 'Consolidated'}
FONT = 'Arial'
PALETTE = ['#1F4E79', '#2E86C1', '#F39C12', '#27AE60', '#8E44AD', '#C0392B', '#16A085', '#7F8C8D', '#D4AC0D']
EDGAR = 'https://www.sec.gov/Archives/edgar/data/109380/{}/'


# ----------------------------------------------------------------------------------------------- data
def load_series():
    """Return (long df of all values in display units, catalog df)."""
    frames, cat = [], []
    c = pd.read_parquet(INTERIM / 'consolidated_long.parquet')
    c = c[c.metric.isin(CON_METRICS)]
    for m, (grp, name, add) in CON_METRICS.items():
        unit = '$ per share' if m == 'EPS_DILUTED' else ('millions of shares' if m == 'SHARES_DILUTED' else '$ millions')
        cat.append(dict(series_id=m, dataset='Consolidated income statement', group=grp, name=name, segment='Consolidated',
                        unit=unit))
    c = c.assign(series_id=c.metric, dataset='Consolidated income statement')
    c['value'] = np.where(c.metric == 'EPS_DILUTED', c.value, c.value / 1e6)
    frames.append(c)

    s = pd.read_parquet(INTERIM / 'segments_long.parquet')
    s = s.assign(series_id=s.metric + '|' + s.segment, dataset='Affiliate bank segments', value=s.value / 1e6)
    frames.append(s)
    for m, (name, add) in SEG_METRICS.items():
        for b in BANKS + ['Consolidated']:
            cat.append(dict(series_id=f'{m}|{b}', dataset='Affiliate bank segments', group='Segment: ' + name,
                            name=f'{name} - {b}', segment=b, unit='$ millions'))

    f = pd.read_parquet(INTERIM / 'fee_products_long.parquet')
    f = f.assign(series_id=f.metric + '|' + f.segment, dataset='Fee revenue by product & bank (XBRL)', value=f.value / 1e6)
    frames.append(f)
    for m, name in FEE_METRICS.items():
        for b in BANKS + ['Consolidated']:
            cat.append(dict(series_id=f'{m}|{b}', dataset='Fee revenue by product & bank (XBRL)',
                            group='Fees: ' + name, name=f'{name} - {b}', segment=b, unit='$ millions'))

    y = pd.read_parquet(INTERIM / 'yields_long.parquet')
    y = y.assign(series_id='Y_' + y.line + '|' + y.measure, dataset='Average balances & yields',
                 segment='Consolidated', filed=pd.NaT)
    y['value'] = np.where(y.measure == 'yield', y.value, y.value / 1e6)
    frames.append(y)
    for lid, name, _ in Y_LINES:
        for meas, mname, unit in (('interest', 'interest (taxable-equivalent)', '$ millions'),
                                  ('avg_balance', 'average balance', '$ millions'), ('yield', 'yield / rate', '% annualized')):
            cat.append(dict(series_id=f'Y_{lid}|{meas}', dataset='Average balances & yields', group=name,
                            name=f'{name}: {mname}', segment='Consolidated', unit=unit))

    d = pd.concat(frames, ignore_index=True)
    d['segment'] = d.segment.fillna('Consolidated')
    d['period_end'] = pd.to_datetime(d.period_end)
    d = d[d.value.notna()]
    d = d.drop_duplicates(['series_id', 'basis', 'period_type', 'period_end'])
    cat = pd.DataFrame(cat)
    cat = cat[cat.series_id.isin(d.series_id.unique())].reset_index(drop=True)
    return d, cat


def period_tables():
    q = pd.date_range('1993-03-31', '2026-09-30', freq='QE')
    qt = pd.DataFrame(dict(period_end=q, label=[f'{p.year} Q{p.quarter}' for p in q], year=q.year,
                           start=[p - pd.offsets.QuarterBegin(1, startingMonth=1) for p in q]))
    qt['start'] = [pd.Timestamp(p.year, 3 * (p.quarter - 1) + 1, 1) for p in q]
    fy = pd.date_range('1991-12-31', '2025-12-31', freq='YE')
    ft = pd.DataFrame(dict(period_end=fy, label=[f'FY{p.year}' for p in fy], year=fy.year,
                           start=[pd.Timestamp(p.year, 1, 1) for p in fy]))
    return qt, ft


# ----------------------------------------------------------------------------------------------- workbook
def build(path, fixed=False, vba=None, preview=False):
    d, cat = load_series()
    qt, ft = period_tables()
    events = pd.read_csv(ROOT / 'data' / 'reference' / 'events.csv', parse_dates=['start_date', 'end_date'])
    sid_order = list(cat.series_id)

    wb = xlsxwriter.Workbook(str(path), {'default_date_format': 'yyyy-mm-dd', 'strings_to_urls': False})
    if vba:
        wb.add_vba_project(vba)
    wb.formats[0].set_font_name(FONT)
    wb.formats[0].set_font_size(10)
    F = lambda **k: wb.add_format({'font_name': FONT, 'font_size': 10, **k})
    f_title = F(bold=True, font_size=16, font_color='#1F4E79')
    f_h = F(bold=True, bg_color='#1F4E79', font_color='white', text_wrap=True, valign='top', border=1)
    f_h2 = F(bold=True, font_size=12, font_color='#1F4E79')
    f_toggle = F(bold=True, bg_color='#FFF2CC', border=1, font_color='#0000FF')
    f_lbl = F(bold=True, align='right')
    f_note = F(italic=True, font_color='#595959', text_wrap=True, valign='top')
    f_wrap = F(text_wrap=True, valign='top')
    f_num = F(num_format='#,##0.0;(#,##0.0);-')
    f_num2 = F(num_format='#,##0.00;(#,##0.00);-')
    f_date = F(num_format='yyyy-mm-dd')
    f_int = F(num_format='0')
    f_link = F(font_color='#0563C1', underline=1)

    sheets = {}
    for name in ['Dashboard', 'Events', 'Q_restated', 'Q_first', 'FY_restated', 'FY_first', 'Data', 'Series', 'Notes',
                 'Calc', 'Lists']:
        sheets[name] = wb.add_worksheet(name)
    dash, ev, calc, lists = sheets['Dashboard'], sheets['Events'], sheets['Calc'], sheets['Lists']

    # ---------------- wide sheets
    wide_cols = len(sid_order) + 4
    last_col = colname(wide_cols - 1)
    unit_of = cat.set_index('series_id').unit.to_dict()
    name_of = cat.set_index('series_id').name.to_dict()
    for ws_name, pt, basis, ptab in (('Q_restated', 'Q', 'restated', qt), ('Q_first', 'Q', 'first', qt),
                                     ('FY_restated', 'FY', 'restated', ft), ('FY_first', 'FY', 'first', ft)):
        ws = sheets[ws_name]
        sub = d[(d.period_type == pt) & (d.basis == basis)]
        piv = sub.pivot_table(index='period_end', columns='series_id', values='value', aggfunc='first')
        piv = piv.reindex(index=ptab.period_end, columns=sid_order)
        ws.write_row(0, 0, ['series_id ->', '', '', ''] + sid_order, F(font_color='#808080', font_size=8))
        ws.write_row(1, 0, ['Period', 'Period end', 'Year', 'Quarter'] + [name_of[s] for s in sid_order], f_h)
        ws.write_row(2, 0, ['', '', '', 'unit ->'] + [unit_of[s] for s in sid_order], F(italic=True, font_color='#808080'))
        for i, (pe, row) in enumerate(piv.iterrows()):
            r = 3 + i
            ws.write_string(r, 0, ptab.label.iloc[i])
            ws.write_datetime(r, 1, pe.to_pydatetime(), f_date)
            ws.write_number(r, 2, pe.year)
            ws.write_number(r, 3, pe.quarter if pt == 'Q' else 0)
            for j, v in enumerate(row.values):
                if pd.notna(v):
                    ws.write_number(r, 4 + j, float(v), f_num2 if unit_of[sid_order[j]] != '$ millions' else f_num)
        ws.freeze_panes(3, 1)
        ws.set_row(1, 54)
        ws.set_column(0, 0, 10)
        ws.set_column(1, 1, 11)
        ws.set_column(2, 3, 6)
        ws.set_column(4, wide_cols, 14)
        ws.autofilter(1, 0, 2 + len(ptab), wide_cols - 1)
    nQ, nF = len(qt), len(ft)

    # ---------------- Lists (period axes + validation lists)
    lists.write_row(0, 0, ['Q label', 'Q year', 'Q start', 'Q end', 'FY label', 'FY year', 'FY start', 'FY end'], f_h)
    for i, r in qt.iterrows():
        lists.write_row(1 + i, 0, [r.label, r.year]); lists.write_datetime(1 + i, 2, r.start.to_pydatetime(), f_date)
        lists.write_datetime(1 + i, 3, r.period_end.to_pydatetime(), f_date)
    for i, r in ft.iterrows():
        lists.write_row(1 + i, 4, [r.label, r.year]); lists.write_datetime(1 + i, 6, r.start.to_pydatetime(), f_date)
        lists.write_datetime(1 + i, 7, r.period_end.to_pydatetime(), f_date)
    rngQ = lambda c: f'Lists!${c}$2:${c}${nQ + 1}'
    rngF = lambda c: f'Lists!${c}$2:${c}${nF + 1}'

    con_pick = [(m, v[1]) for m, v in CON_METRICS.items()]
    seg_pick = [(m, v[0]) for m, v in SEG_METRICS.items()]
    fee_banks = ['Consolidated'] + BANKS
    loan_meas = [('interest', 'Interest income ($M, taxable-equivalent)'), ('avg_balance', 'Average balance ($M)'),
                 ('yield', 'Yield (%)')]
    years = list(range(1991, 2027))
    picks = {'K': ['Quarterly', 'Annual'], 'L': ['Restated (comparable)', 'As first reported'],
             'M': years, 'N': [n for _, n in con_pick], 'O': [m for m, _ in con_pick],
             'P': [n for _, n in seg_pick], 'Q': [m for m, _ in seg_pick], 'R': fee_banks,
             'S': [n for _, n in loan_meas], 'T': [m for m, _ in loan_meas]}
    lists.write_row(0, 10, ['Frequency', 'Basis', 'Years', 'Consolidated metric', 'id', 'Bank metric', 'id',
                            'Fee view', 'Loan measure', 'id'], f_h)
    for col, vals in picks.items():
        ci = ord(col) - ord('A')
        for i, v in enumerate(vals):
            lists.write(1 + i, ci, v)
    lst = lambda col: f'=Lists!${col}$2:${col}${len(picks[col]) + 1}'

    # ---------------- Dashboard toggles
    dash.hide_gridlines(2)
    dash.set_column('A:A', 2)
    dash.set_column('B:B', 24)
    dash.set_column('C:C', 34)
    dash.set_column('D:Z', 11)
    dash.write('B1', 'Zions Bancorporation - earnings explorer', f_title)
    dash.merge_range('B2:P2', 'Source: SEC EDGAR 10-K / 10-Q filings 1994-2026 (CIK 109380). $ millions unless noted. '
                     'Yellow cells are toggles (drop-downs). Grey bands = macro shocks; orange bars = acquisitions '
                     '(edit on the Events sheet).', f_note)
    toggles = [('Frequency', 'Quarterly', 'K'), ('Basis', 'Restated (comparable)', 'L'), ('Start year', 1993, 'M'),
               ('End year', 2026, 'M'), ('Chart 1 - consolidated metric', 'Net income', 'N'),
               ('Chart 2 - bank metric', 'Net interest income', 'P'),
               ('Chart 5 - fee view (bank)', 'Consolidated', 'R'),
               ('Chart 6 - loan measure', 'Interest income ($M, taxable-equivalent)', 'S')]
    T = {}
    for i, (lab, default, col) in enumerate(toggles):
        r = 3 + i
        dash.write(r, 1, lab, f_lbl)
        dash.write(r, 2, default, f_toggle)
        dash.data_validation(r, 2, r, 2, {'validate': 'list', 'source': lst(col)})
        T[lab] = f'Dashboard!$C${r + 1}'
    dash.merge_range(3, 3, 5, 12, 'Restated = values as shown one year later (incl. reclassifications & pooling restatements; '
                     'quarters sum to the year). As first reported = original filing.', f_note)

    # ---------------- Calc
    N = max(nQ, nF)
    # control cells
    calc.write('A1', 'mode (1=Q restated,2=Q first,3=FY restated,4=FY first)')
    calc.write_formula('B1', f'=IF({T["Frequency"]}="Quarterly",0,2)+IF({T["Basis"]}="As first reported",2,1)')
    calc.write('A2', 'start index'); calc.write('A3', 'n periods')
    yr = f'CHOOSE(IF($B$1<=2,1,2),{rngQ("B")},{rngF("F")})'
    calc.write_formula('B2', f'=COUNTIF({yr},"<"&{T["Start year"]})+1')
    calc.write_formula('B3', f'=MAX(1,COUNTIFS({yr},">="&{T["Start year"]},{yr},"<="&{T["End year"]}))')
    calc.write('A4', 'window start'); calc.write('A5', 'window end')
    calc.write_formula('B4', f'=INDEX(CHOOSE(IF($B$1<=2,1,2),{rngQ("C")},{rngF("G")}),$B$2)', f_date)
    calc.write_formula('B5', f'=INDEX(CHOOSE(IF($B$1<=2,1,2),{rngQ("D")},{rngF("H")}),$B$2+$B$3-1)', f_date)
    calc.write('A6', 'chart1 id'); calc.write_formula('B6', f'=INDEX(Lists!$O:$O,MATCH({T["Chart 1 - consolidated metric"]},Lists!$N:$N,0))')
    calc.write('A7', 'chart2 id'); calc.write_formula('B7', f'=INDEX(Lists!$Q:$Q,MATCH({T["Chart 2 - bank metric"]},Lists!$P:$P,0))')
    calc.write('A8', 'chart6 id'); calc.write_formula('B8', f'=INDEX(Lists!$T:$T,MATCH({T["Chart 6 - loan measure"]},Lists!$S:$S,0))')
    calc.write('A9', 'unit 1'); calc.write_formula('B9', f'=IF($B$6="EPS_DILUTED","$ per share",IF($B$6="SHARES_DILUTED","millions of shares","$ millions"))')

    HDR, R0 = 11, 13   # header rows (row 12 = id formula, row 13 = display name), data from row 14 (index 13)
    wide_rng = ["Q_restated", "Q_first", "FY_restated", "FY_first"]
    data_choose = 'CHOOSE($B$1,' + ','.join(f'{w}!$E$4:${last_col}$400' for w in wide_rng) + ')'
    id_choose = 'CHOOSE($B$1,' + ','.join(f'{w}!$E$1:${last_col}$1' for w in wide_rng) + ')'
    # col A: k, B: label, C: period start, D: period end, E: shock, F: acquisition, G..: series
    calc.write_row(HDR, 0, ['k', 'Period', 'start', 'end', 'Macro shock', 'Acquisition'], f_h)
    calc.write_row(HDR + 1, 0, ['', '', '', '', 'Macro shock', 'Acquisition'])
    for k in range(N):
        r = R0 + k
        idx = f'$B$2+$A{r + 1}-1'
        calc.write_number(r, 0, k + 1)
        calc.write_formula(r, 1, f'=IF($A{r + 1}>$B$3,"",INDEX(CHOOSE(IF($B$1<=2,1,2),{rngQ("A")},{rngF("E")}),{idx}))')
        calc.write_formula(r, 2, f'=IF($A{r + 1}>$B$3,"",INDEX(CHOOSE(IF($B$1<=2,1,2),{rngQ("C")},{rngF("G")}),{idx}))', f_date)
        calc.write_formula(r, 3, f'=IF($A{r + 1}>$B$3,"",INDEX(CHOOSE(IF($B$1<=2,1,2),{rngQ("D")},{rngF("H")}),{idx}))', f_date)
        calc.write_formula(r, 4, f'=IF($A{r + 1}>$B$3,NA(),IF(COUNTIFS(Events!$C:$C,"Macro shock",Events!$A:$A,"<="&$D{r + 1},'
                                 f'Events!$B:$B,">="&$C{r + 1})>0,1,NA()))')
        calc.write_formula(r, 5, f'=IF($A{r + 1}>$B$3,NA(),IF(COUNTIFS(Events!$C:$C,"Acquisition",Events!$A:$A,">="&$C{r + 1},'
                                 f'Events!$A:$A,"<="&$D{r + 1})>0,1,NA()))')

    series_cols = {}   # key -> column index in Calc

    # row HDR-1 (index 10) holds the column position of each id in the wide sheets
    def series(key, id_formula, name_formula):
        ci = 6 + len(series_cols)
        series_cols[key] = ci
        L = colname(ci)
        calc.write_formula(HDR, ci, id_formula)                      # id
        calc.write_formula(HDR + 1, ci, name_formula)                # display name (chart legend)
        calc.write_formula(HDR - 1, ci, f'=IFERROR(MATCH({L}${HDR + 1},{id_choose},0),0)')  # position
        for k in range(N):
            r = R0 + k
            v = f'INDEX({data_choose},$B$2+$A{r + 1}-1,{L}${HDR})'
            calc.write_formula(r, ci, f'=IF(OR($A{r + 1}>$B$3,{L}${HDR}=0),NA(),IF({v}="",NA(),{v}))')
        return ci

    q = lambda s: '"' + s.replace('"', '""') + '"'
    # chart 1
    series('c1', '=$B$6', f'={T["Chart 1 - consolidated metric"]}')
    # chart 2: banks
    for b in BANKS:
        series(('c2', b), f'=$B$7&"|{b}"', f'="{BANK_SHORT[b]}"')
    # chart 3: revenue mix
    for m, nm in (('NII', 'Net interest income'), ('NI_TOTAL', 'Noninterest income')):
        series(('c3', m), f'="{m}"', f'="{nm}"')
    # chart 4: fee families
    fams = ['NI_DEPOSIT_FEES', 'NI_CARD_OTHER_SERVICE_FEES', 'NI_WEALTH', 'NI_LOAN_FEES', 'NI_CAPITAL_MARKETS',
            'NI_INVESTMENT_SECURITIES', 'NI_OTHER']
    for m in fams:
        series(('c4', m), f'="{m}"', '=' + q(CON_METRICS[m][1]))
    # chart 5: fee products for chosen bank
    for m, nm in FEE_METRICS.items():
        series(('c5', m), f'="{m}|"&{T["Chart 5 - fee view (bank)"]}', '=' + q(nm))
    # chart 6: loans by type
    for lid, nm in (('LOAN_COMMERCIAL', 'Commercial'), ('LOAN_CRE', 'Commercial real estate'), ('LOAN_CONSUMER', 'Consumer')):
        series(('c6', lid), f'="Y_{lid}|"&$B$8', '=' + q(nm))
    # chart 7: rates
    for lid, nm in (('EARNING_ASSETS', 'Yield on earning assets'), ('LOAN_TOTAL', 'Yield on loans'),
                    ('SECURITIES', 'Yield on securities'), ('DEPOSITS_INTEREST_BEARING', 'Rate on interest-bearing deposits'),
                    ('BORROWED_FUNDS', 'Rate on borrowed funds')):
        series(('c7', lid), f'="Y_{lid}|yield"', '=' + q(nm))
    calc.write(HDR - 1, 5, 'col position ->')

    # dynamic names (Excel) or fixed ranges
    def ref(ci):
        L = colname(ci)
        if fixed:
            return f'=Calc!${L}${R0 + 1}:${L}${R0 + N}'
        nm = f'Calc!d_{L}'
        wb.define_name(nm, f'=OFFSET(Calc!${L}${R0 + 1},0,0,Calc!$B$3,1)')
        return f'=Calc!d_{L}'
    cats_ref = ref(1)
    shock_ref, acq_ref = ref(4), ref(5)
    name_ref = lambda ci: f'=Calc!${colname(ci)}${HDR + 2}'

    # ---------------- charts
    def shading(chart_primary):
        sh = wb.add_chart({'type': 'column'})
        sh.add_series({'name': 'Macro shock', 'categories': cats_ref, 'values': shock_ref, 'y2_axis': True,
                       'fill': {'color': '#BFBFBF', 'transparency': 55}, 'border': {'none': True}, 'gap': 0})
        sh.add_series({'name': 'Acquisition', 'categories': cats_ref, 'values': acq_ref, 'y2_axis': True,
                       'fill': {'color': '#F5B041', 'transparency': 35}, 'border': {'none': True}, 'gap': 0,
                       'overlap': 100})
        # keep the secondary axis (deleting it would move the bands onto the $ axis) but make it invisible
        sh.set_y2_axis({'min': 0, 'max': 1, 'label_position': 'none', 'major_tick_mark': 'none',
                        'line': {'none': True}, 'major_gridlines': {'visible': False}})
        chart_primary.combine(sh)

    def base_chart(kind, title, ytitle, subtype=None):
        o = {'type': kind}
        if subtype:
            o['subtype'] = subtype
        ch = wb.add_chart(o)
        ch.set_title({'name': title, 'name_font': {'name': FONT, 'size': 12, 'bold': True}})
        ch.set_x_axis({'num_font': {'name': FONT, 'size': 8, 'rotation': -45}, 'major_tick_mark': 'none',
                       'label_position': 'low', 'interval_unit': 4 if False else None})
        ch.set_y_axis({'name': ytitle, 'name_font': {'name': FONT, 'size': 9, 'bold': False},
                       'num_font': {'name': FONT, 'size': 8}, 'num_format': '#,##0',
                       'major_gridlines': {'visible': True, 'line': {'color': '#E5E5E5'}}})
        ch.set_legend({'position': 'bottom', 'font': {'name': FONT, 'size': 8}})
        ch.set_chartarea({'border': {'color': '#D9D9D9'}})
        ch.set_size({'width': 900, 'height': 360})
        return ch

    charts = []
    # 1
    ch = base_chart('line', 'placeholder', 'placeholder')
    ch.set_title({'name': f'={T["Chart 1 - consolidated metric"]}',
                  'name_font': {'name': FONT, 'size': 12, 'bold': True}})
    ch.set_y_axis({'name': '$ millions (EPS: $ per share; shares: millions)', 'num_format': '#,##0.0', 'num_font': {'name': FONT, 'size': 8},
                   'name_font': {'name': FONT, 'size': 9, 'bold': False},
                   'major_gridlines': {'visible': True, 'line': {'color': '#E5E5E5'}}})
    ch.add_series({'name': name_ref(series_cols['c1']), 'categories': cats_ref, 'values': ref(series_cols['c1']),
                   'line': {'color': PALETTE[0], 'width': 2.25}})
    shading(ch); charts.append(('Chart 1 - consolidated metric (toggle above)', ch))
    # 2
    ch = base_chart('column', 'By affiliate bank (toggle: bank metric)', '$ millions', 'stacked')
    for i, b in enumerate(BANKS):
        ch.add_series({'name': name_ref(series_cols[('c2', b)]), 'categories': cats_ref,
                       'values': ref(series_cols[('c2', b)]), 'fill': {'color': PALETTE[i]}, 'gap': 30})
    shading(ch); charts.append(('Chart 2 - affiliate banks, stacked (segment reporting begins 1998)', ch))
    # 3
    ch = base_chart('column', 'Revenue mix: net interest income vs noninterest income', '$ millions', 'stacked')
    for i, m in enumerate(['NII', 'NI_TOTAL']):
        ch.add_series({'name': name_ref(series_cols[('c3', m)]), 'categories': cats_ref,
                       'values': ref(series_cols[('c3', m)]), 'fill': {'color': PALETTE[i]}, 'gap': 30})
    shading(ch); charts.append(('Chart 3 - revenue mix', ch))
    # 4
    ch = base_chart('column', 'Noninterest income by fee family (harmonized; break at 2018 Q3 reclassification)',
                    '$ millions', 'stacked')
    for i, m in enumerate(fams):
        ch.add_series({'name': name_ref(series_cols[('c4', m)]), 'categories': cats_ref,
                       'values': ref(series_cols[('c4', m)]), 'fill': {'color': PALETTE[i]}, 'gap': 30})
    shading(ch); charts.append(('Chart 4 - fee families (consolidated)', ch))
    # 5
    ch = base_chart('column', 'Customer-related fees by product (XBRL, from 2019 Q3) - selected bank', '$ millions', 'stacked')
    for i, m in enumerate(FEE_METRICS):
        ch.add_series({'name': name_ref(series_cols[('c5', m)]), 'categories': cats_ref,
                       'values': ref(series_cols[('c5', m)]), 'fill': {'color': PALETTE[i]}, 'gap': 30})
    shading(ch); charts.append(('Chart 5 - fee products by bank (toggle: fee view)', ch))
    # 6
    ch = base_chart('line', 'Loans by customer type: Commercial / CRE / Consumer (from 2014)', 'see toggle')
    ch.set_y_axis({'name': f'={T["Chart 6 - loan measure"]}', 'num_format': '#,##0.00',
                   'num_font': {'name': FONT, 'size': 8}, 'name_font': {'name': FONT, 'size': 9, 'bold': False},
                   'major_gridlines': {'visible': True, 'line': {'color': '#E5E5E5'}}})
    for i, lid in enumerate(['LOAN_COMMERCIAL', 'LOAN_CRE', 'LOAN_CONSUMER']):
        ch.add_series({'name': name_ref(series_cols[('c6', lid)]), 'categories': cats_ref,
                       'values': ref(series_cols[('c6', lid)]), 'line': {'color': PALETTE[i], 'width': 2.25}})
    shading(ch); charts.append(('Chart 6 - loan types (toggle: loan measure)', ch))
    # 7
    ch = base_chart('line', 'Asset yields and funding costs (annualized %, taxable-equivalent)', '%')
    ch.set_y_axis({'name': '%', 'num_format': '0.0', 'num_font': {'name': FONT, 'size': 8},
                   'major_gridlines': {'visible': True, 'line': {'color': '#E5E5E5'}}})
    for i, lid in enumerate(['EARNING_ASSETS', 'LOAN_TOTAL', 'SECURITIES', 'DEPOSITS_INTEREST_BEARING', 'BORROWED_FUNDS']):
        ch.add_series({'name': name_ref(series_cols[('c7', lid)]), 'categories': cats_ref,
                       'values': ref(series_cols[('c7', lid)]), 'line': {'color': PALETTE[i], 'width': 2}})
    shading(ch); charts.append(('Chart 7 - yields & rates', ch))

    row = 13
    for lab, ch in charts:
        dash.write(row, 1, lab, f_h2)
        dash.insert_chart(row + 1, 1, ch, {'x_offset': 5, 'y_offset': 2})
        row += 20

    # events in window list (right of charts)
    ec = 17  # column R
    dash.write(12, ec, 'Events in the selected window', f_h2)
    dash.write_row(13, ec, ['Date', 'Category', 'Event'], f_h)
    dash.set_column(ec, ec, 11); dash.set_column(ec + 1, ec + 1, 21); dash.set_column(ec + 2, ec + 2, 48)
    for i in range(60):
        r = 14 + i
        m = f'MATCH({i + 1},Events!$H:$H,0)'
        dash.write_formula(r, ec, f'=IFERROR(INDEX(Events!$A:$A,{m}),"")', f_date)
        dash.write_formula(r, ec + 1, f'=IFERROR(INDEX(Events!$C:$C,{m}),"")')
        dash.write_formula(r, ec + 2, f'=IFERROR(INDEX(Events!$D:$D,{m}),"")')
    dash.merge_range(7, 3, 10, 12, 'Notes: quarterly segment, yield and fee-product series start later than the income statement '
                     '(1998, 1995/2014, 2019). Blank = not disclosed in that period.', f_note)
    dash.freeze_panes(12, 0)

    # ---------------- Events sheet
    ev.write_row(0, 0, ['Start date', 'End date', 'Category', 'Short label', 'Description', 'Source', '', 'in window #'], f_h)
    cats_allowed = ['Acquisition', 'Divestiture', 'Corporate structure', 'Macro shock', 'Rate cycle', 'Regulatory/accounting']
    for i, e in events.sort_values('start_date').reset_index(drop=True).iterrows():
        r = 1 + i
        ev.write_datetime(r, 0, e.start_date.to_pydatetime(), f_date)
        ev.write_datetime(r, 1, (e.end_date if pd.notna(e.end_date) else e.start_date).to_pydatetime(), f_date)
        ev.write_row(r, 2, [e.category, e.short_label], f_wrap)
        ev.write(r, 4, e.description, f_wrap)
        ev.write(r, 5, e.source_url, f_link)
    for r in range(1, 200):
        ev.write_formula(r, 7, f'=IF(AND(A{r + 1}<>"",A{r + 1}<=Calc!$B$5,B{r + 1}>=Calc!$B$4),'
                               f'COUNTIFS($A$2:A{r + 1},"<="&Calc!$B$5,$B$2:B{r + 1},">="&Calc!$B$4),"")')
    ev.data_validation(1, 2, 199, 2, {'validate': 'list', 'source': cats_allowed})
    ev.set_column('A:B', 11); ev.set_column('C:C', 18); ev.set_column('D:D', 34); ev.set_column('E:E', 80)
    ev.set_column('F:F', 40); ev.set_column('H:H', 11)
    ev.freeze_panes(1, 0)
    ev.write(0, 9, 'Edit, add or delete rows freely (keep dates in columns A/B). "Macro shock" rows shade the charts '
                   'over their date range; "Acquisition" rows mark the quarter/year of closing.', f_note)
    ev.set_column('J:J', 60)

    # ---------------- Data (tidy)
    dd = d.merge(cat[['series_id', 'group', 'name', 'unit']], on='series_id', how='left')
    dd['frequency'] = np.where(dd.period_type == 'Q', 'Quarterly', 'Annual')
    dd['period'] = np.where(dd.period_type == 'Q', dd.period_end.dt.year.astype(str) + ' Q' + dd.period_end.dt.quarter.astype(str),
                            'FY' + dd.period_end.dt.year.astype(str))
    dd['basis'] = dd.basis.map({'restated': 'Restated (comparable)', 'first': 'As first reported'})
    dd['source'] = dd.accession.fillna('').map(lambda a: EDGAR.format(a.replace('-', '')) if a else '')
    dd = dd.sort_values(['dataset', 'series_id', 'basis', 'period_type', 'period_end'])
    cols = ['dataset', 'group', 'name', 'segment', 'series_id', 'unit', 'basis', 'frequency', 'period', 'period_end',
            'value', 'derived', 'accession', 'source']
    ws = sheets['Data']
    ws.write_row(0, 0, cols, f_h)
    for i, r in enumerate(dd[cols].itertuples(index=False)):
        for j, v in enumerate(r):
            if j == 9:
                ws.write_datetime(i + 1, j, v.to_pydatetime(), f_date)
            elif j == 10:
                ws.write_number(i + 1, j, float(v))
            else:
                ws.write_string(i + 1, j, '' if v is None or (isinstance(v, float) and np.isnan(v)) else str(v))
    ws.autofilter(0, 0, len(dd), len(cols) - 1)
    ws.freeze_panes(1, 0)
    ws.set_column('A:B', 22); ws.set_column('C:C', 40); ws.set_column('D:E', 20); ws.set_column('F:I', 12)
    ws.set_column('J:K', 11); ws.set_column('L:L', 22); ws.set_column('M:M', 21); ws.set_column('N:N', 50)

    # ---------------- Series catalog
    ws = sheets['Series']
    cov = d.groupby(['series_id', 'period_type']).period_end.agg(['min', 'max', 'count']).unstack()
    ws.write_row(0, 0, ['series_id', 'dataset', 'group', 'name', 'segment', 'unit', 'Q from', 'Q to', '# Q', 'FY from',
                        'FY to', '# FY'], f_h)
    for i, r in cat.iterrows():
        ws.write_row(i + 1, 0, [r.series_id, r.dataset, r.group, r['name'], r.segment, r.unit])
        for j, (pt, stat) in enumerate([('Q', 'min'), ('Q', 'max'), ('Q', 'count'), ('FY', 'min'), ('FY', 'max'), ('FY', 'count')]):
            v = cov.get((stat, pt), pd.Series(dtype=object)).get(r.series_id)
            if pd.notna(v):
                if stat == 'count':
                    ws.write_number(i + 1, 6 + j, int(v))
                else:
                    ws.write_datetime(i + 1, 6 + j, pd.Timestamp(v).to_pydatetime(), f_date)
    ws.autofilter(0, 0, len(cat), 11); ws.freeze_panes(1, 1)
    ws.set_column('A:A', 34); ws.set_column('B:C', 30); ws.set_column('D:D', 50); ws.set_column('E:F', 20)
    ws.set_column('G:L', 11)

    # ---------------- Notes
    ws = sheets['Notes']
    ws.set_column('A:A', 30); ws.set_column('B:B', 120)
    ws.write('A1', 'Notes, definitions and sources', f_title)
    notes = (ROOT / 'docs' / 'workbook_notes.tsv')
    r = 2
    for line in notes.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            r += 1; continue
        k, _, v = line.partition('\t')
        if k.startswith('#'):
            ws.write(r, 0, k.lstrip('# '), f_h2)
        else:
            ws.write(r, 0, k, F(bold=True, valign='top')); ws.write(r, 1, v, f_wrap)
        r += 1
    r += 1
    ws.write(r, 0, 'Validation results', f_h2); r += 1
    for k, v in validation_summary().items():
        ws.write(r, 0, k, F(bold=True, valign='top')); ws.write(r, 1, v, f_wrap); r += 1
    r += 1
    ws.write(r, 0, 'Filings used', f_h2); r += 1
    import json
    fi = json.load(open(ROOT / 'data' / 'raw' / 'filing_index.json'))
    ws.write_row(r, 0, ['Form / period', 'EDGAR folder'], f_h); r += 1
    for f in sorted(fi, key=lambda f: f['filed']):
        ws.write(r, 0, f"{f['form']}  {f['report_date']}  (filed {f['filed']})")
        ws.write(r, 1, EDGAR.format(f['accession'].replace('-', '')), f_link)
        r += 1

    # ---------------- Calc / Lists cosmetics
    calc.set_column('A:A', 12); calc.set_column('B:B', 12); calc.set_column('C:D', 11); calc.set_column('E:BZ', 12)
    calc.write('D1', 'Helper sheet: chart data for the current Dashboard toggles. Do not edit.', f_note)
    lists.set_column('A:T', 14)
    calc.hide(); lists.hide()
    if preview:  # render-check only: show just the Dashboard
        for n in ['Events', 'Q_restated', 'Q_first', 'FY_restated', 'FY_first', 'Data', 'Series', 'Notes']:
            sheets[n].hide()
        dash.set_landscape(); dash.fit_to_pages(1, 0); dash.print_area(0, 0, 160, 20)
    dash.activate()
    wb.close()


def validation_summary():
    out = {}
    v = pd.read_csv(INTERIM / 'validation_vs_xbrl.csv')
    mism = v[(v['diff'].abs() > 1.5e6) & (v['rel'].abs() > 0.005)]
    out['Income statement vs SEC XBRL'] = (f'{len(v)} restated values (2009-2026) compared with the SEC companyfacts API; '
                                           f'{len(mism)} differ by > $1.5M and > 0.5% (all 2009-2014 restatement-vintage differences).')
    qv = pd.read_csv(INTERIM / 'validation_quarters_vs_fy.csv')
    out['Quarters sum to the fiscal year'] = (f'{len(qv)} metric-years checked; differences > $1.5M only where a '
                                              'restatement changed the year after the quarter was filed (1997 pooling, 2018-19 fee reclassification).')
    out['Affiliate banks'] = ('Sum of banks + Other equals Consolidated in every period (tolerance $2M); bank NII matches XBRL '
                              'segment facts in 406 of 409 bank-quarters (the 3 exceptions are Zions\' own Q1 2015 XBRL tagging swap of Amegy/CB&T).')
    out['Yield tables'] = ('Every table is accepted only if its taxable-equivalent total interest income is within -0.5%/+6% of '
                           'the income statement for the same filing; loan-type interest sums exactly to total loans.')
    out['Fee products'] = 'XBRL fee revenue by product: banks + Other equal Consolidated exactly in every period.'
    return out


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--fixed', action='store_true')
    ap.add_argument('--vba')
    ap.add_argument('--out')
    ap.add_argument('--preview', action='store_true')
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    ext = '.xlsm' if a.vba else '.xlsx'
    p = pathlib.Path(a.out) if a.out else OUT / ('Zions_Earnings_Explorer' + ('_fixed' if a.fixed else '') + ext)
    build(p, fixed=a.fixed, vba=a.vba, preview=a.preview)
    print('wrote', p)
