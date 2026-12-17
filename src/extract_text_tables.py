"""Extract the consolidated income statement, as printed, from every 10-K/10-Q (1993-present).

Output: data/interim/text_income_statement.parquet with one row per (filing, line, column):
 accession, form, period_end_report, section, label, line_no, col, start, end, months, value_usd
"""
import json, re, pathlib, sys, datetime as dt
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from doc_rows import filing_lines, document_lines

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW = ROOT / 'data' / 'raw'
OUT = ROOT / 'data' / 'interim'

TITLE = re.compile(r'consolidated statements? of (income|operations)', re.I)
SECTION = re.compile(r'^(interest income|interest expense|noninterest income|noninterest expense|'
                     r'other income|other expense|non-interest income|non-interest expense)\b', re.I)
UNIT = re.compile(r'in (thousands|millions)', re.I)


def period_of_report(txt):
    m = re.search(r'CONFORMED PERIOD OF REPORT:\s*(\d{8})', txt)
    d = dt.date(int(m.group(1)[:4]), int(m.group(1)[4:6]), int(m.group(1)[6:]))
    # a few filings carry the filing date instead of the quarter end: snap to the last quarter end on/before it
    if (d.month, d.day) not in ((3, 31), (6, 30), (9, 30), (12, 31)):
        qm = (d.month - 1) // 3 * 3
        d = dt.date(d.year - (qm == 0), qm or 12, 1)
        d = month_end(d.year, d.month)
    return d


def month_end(y, m):
    nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def add_months_start(end, months):
    """Start date of a period of `months` months ending at month-end `end`."""
    y, m = end.year, end.month - months + 1
    while m <= 0:
        m += 12
        y -= 1
    return dt.date(y, m, 1)


def is_year_row(nums):
    return len(nums) >= 2 and all(v is not None and 1985 <= v <= 2030 and float(v).is_integer() for v in nums)


def find_statements(lines):
    """Yield (start_index) of each consolidated income statement block that has data rows."""
    for i, l in enumerate(lines):
        if TITLE.search(l['label']) and len(l['label']) < 160 and not l['nums'] and 'condensed' not in l['label'].lower()[:40]:
            # must be followed by an interest income data row soon (skip table-of-contents hits)
            for k in range(i + 1, min(i + 25, len(lines))):
                if lines[k]['nums'] and re.search(r'interest|loans', lines[k]['label'], re.I) and \
                        sum(v is not None for v in lines[k]['nums']) >= 1 and not is_year_row(lines[k]['nums']):
                    yield i
                    break


def parse_statement(lines, i, form, por):
    head = ' '.join(l['raw'] for l in lines[i:i + 12])
    um = UNIT.search(head)
    mult = 1e6 if (um and um.group(1).lower() == 'millions') else 1e3
    years, rows, section, continued, ps = None, [], None, False, None
    for k in range(i + 1, min(i + 200, len(lines))):
        l = lines[k]
        lab, nums = l['label'], l['nums']
        if TITLE.search(lab or '') and re.search(r'continued', lab, re.I):
            continued = True  # statement carries over to the next page: its year header is not a new table
            continue
        if k > i + 3 and TITLE.search(lab) is None and re.match(r'^consolidated (statements?|balance)', lab, re.I):
            break
        if is_year_row(nums):
            if years is None:
                years = [int(v) for v in nums]
                continue
            if continued:
                continued = False
                continue
            if len(rows) > 15:
                break  # header of the next statement
            continue
        if rows and re.match(r'(other )?comprehensive income|net income for the period|balance at', lab, re.I) and len(rows) > 15:
            break
        if not nums and section == 'bottom line' and len(lab) < 70 and \
                re.match(r'(?i)^(basic|diluted)\b|.*per (common )?share', lab):
            ps = 'diluted' if re.search(r'(?i)diluted', lab) else 'basic'  # per-share sub-block header
            continue
        if not nums:
            if SECTION.match(lab):
                section = SECTION.match(lab).group(1).lower().replace('non-', 'non').replace('other income', 'noninterest income').replace('other expense', 'noninterest expense')
            continue
        if ps and not re.match(r'(?i)^(basic|diluted)', lab) and not re.search(r'(?i)shares', lab):
            lab = f'{ps}: {lab}'
        rows.append(dict(section=section, label=lab, nums=nums, line_no=k))
        if re.match(r'^total noninterest expense', lab, re.I):
            section = 'bottom line'
        if re.match(r'^(diluted|net income per (common )?share|net income \(loss\) per)', lab, re.I) and len(rows) > 20:
            # keep going a couple of lines for diluted EPS, then stop
            pass
        if re.match(r'^(dividends declared|cash dividends)', lab, re.I) and len(rows) > 25:
            break
    if not rows:
        return None
    from collections import Counter
    rows = [r for r in rows if r['label'] or len(r['nums']) > 1]  # drop bare page numbers
    ncol = Counter(len(r['nums']) for r in rows if len(r['nums']) >= 2).most_common(1)[0][0]
    cols = column_periods(ncol, years, form, por, head)
    return dict(mult=mult, years=years, cols=cols, rows=rows, head=head)


def column_periods(ncol, years, form, por, head):
    """Return list of (start, end, months) per column, or None if ambiguous."""
    end_m = por.month
    if form.startswith('10-K'):
        ys = years or [por.year - j for j in range(ncol)]
        return [(dt.date(y, 1, 1), dt.date(y, 12, 31), 12) for y in ys[:ncol]]
    ys = years or ([por.year, por.year - 1] * 2)[:ncol]
    ytd = end_m  # fiscal year = calendar year
    if ncol == 2:
        h = head.lower()
        months = 3 if ('three months' in h or 'quarter' in h or ytd == 3) else ytd
        return [(add_months_start(month_end(y, end_m), months), month_end(y, end_m), months) for y in ys[:2]]
    if ncol == 4:
        out = []
        for j, y in enumerate(ys[:4]):
            months = 3 if j < 2 else ytd
            out.append((add_months_start(month_end(y, end_m), months), month_end(y, end_m), months))
        return out
    return None


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    idx = json.loads((RAW / 'filing_index.json').read_text())
    recs, report = [], []
    for f in idx:
        d = RAW / 'filings' / f['accession'].replace('-', '')
        txt_p = d / f"{f['accession']}.txt"
        if txt_p.exists():
            txt = txt_p.read_text(encoding='latin-1')
            por = period_of_report(txt)
            lines = filing_lines(txt, {'10-', 'EX-13'})
        elif f['primary'] and (d / f['primary']).exists():
            por = dt.date.fromisoformat(f['report_date'])
            lines = document_lines((d / f['primary']).read_text(encoding='utf-8', errors='replace'))
        else:
            continue
        found = 0
        for i in find_statements(lines):
            st = parse_statement(lines, i, f['form'], por)
            if not st or not st['cols']:
                continue
            found += 1
            for r in st['rows']:
                lab = r['label']
                if re.search(r'per (common )?share|^(basic|diluted|primary|fully diluted)\b|^earnings per|^(basic|diluted): ', lab, re.I) \
                        and not re.search(r'shares|weighted', lab, re.I):
                    mult, unit = 1.0, 'usd/share'
                elif re.search(r'shares|weighted', lab, re.I):
                    mult, unit = (1e3 if 'thousands' in lab.lower() else st['mult']), 'shares'
                else:
                    mult, unit = st['mult'], 'usd'
                for c, v in enumerate(r['nums'][:len(st['cols'])]):
                    s, e, mo = st['cols'][c]
                    recs.append(dict(accession=f['accession'], form=f['form'], filed=f['filed'], period_of_report=por.isoformat(),
                                     table_no=found, section=r['section'], label=r['label'], line_no=r['line_no'], col=c,
                                     start=s.isoformat(), end=e.isoformat(), months=mo,
                                     value=None if v is None else v * mult, unit=unit, n_cols=len(st['cols'])))
            break  # first full statement per filing is the consolidated one
        report.append((f['accession'], f['form'], por.isoformat(), found))
    df = pd.DataFrame(recs)
    df.to_parquet(OUT / 'text_income_statement.parquet')
    miss = [r for r in report if r[3] == 0]
    print(len(df), 'values from', df.accession.nunique(), 'filings; no statement found in', len(miss))
    for r in miss:
        print('  MISSING', r)


if __name__ == '__main__':
    main()
