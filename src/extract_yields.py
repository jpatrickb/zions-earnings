"""Extract 'Consolidated Average Balance Sheets, Yields and Rates' tables from every filing.

Each interest-bearing row has (average balance, interest, yield) per period column group; balance-only rows have
one number per period. Interest is on a taxable-equivalent basis, as printed.

Output: data/interim/yields_raw.parquet
  accession, form, filed, period_of_report, table_no, months, year, label, avg_balance, interest, rate
"""
import json, re, pathlib, sys, datetime as dt
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from doc_rows import filing_lines, document_lines
from extract_text_tables import period_of_report, is_year_row

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW = ROOT / 'data' / 'raw'
OUT = ROOT / 'data' / 'interim'

TITLE = re.compile(r'average balance sheets?,? yields|distribution of (average )?assets, liabilities', re.I)


def header_info(text, form, por):
    """(months, [years]) for the table, from its header text."""
    t = text.lower()
    months = 12 if form.startswith('10-K') else 3
    m = re.search(r'(three|six|nine) months', t)
    if m and not form.startswith('10-K'):
        months = {'three': 3, 'six': 6, 'nine': 9}[m.group(1)]
    years = [int(y) for y in re.findall(r'\b(19[89]\d|20[0-3]\d)\b', text)]
    # keep order of first appearance, unique
    seen, ys = set(), []
    for y in years:
        if y not in seen and abs(y - por.year) <= 2:
            seen.add(y)
            ys.append(y)
    return months, ys


def parse_tables(lines, form, por):
    out, tno = [], 0
    for i, l in enumerate(lines):
        if not (TITLE.search(l['raw']) and len(l['raw']) < 160 and not l['nums']):
            continue
        # header lines until first numeric row
        k = i + 1
        head = l['raw']
        while k < len(lines) and k < i + 12 and (len(lines[k]['nums']) < 3 or is_year_row(lines[k]['nums'])):
            head += ' ' + lines[k]['raw']
            k += 1
        months, years = header_info(head, form, por)
        if not years:
            continue
        tno += 1
        nper = None
        for r in lines[k:k + 120]:
            raw, nums, lab = r['raw'], r['nums'], r['label'] or ''
            if re.search(r'(?i)analysis of interest changes|changes due to', raw) or \
                    (TITLE.search(raw) and r is not lines[k] and nper is not None):
                break
            # a new header inside the table (YTD sub-table, or one panel per year) resets the period columns
            if is_year_row(nums) or (len(nums) == 1 and not lab and nums[0] and 1985 <= nums[0] <= 2030
                                      and float(nums[0]).is_integer()):
                ys = [int(v) for v in nums]
                years = list(dict.fromkeys(ys))
                nper = None
                continue
            if not nums:
                m = re.search(r'(?i)(three|six|nine|twelve) months', raw)
                if m and not form.startswith('10-K'):
                    months = {'three': 3, 'six': 6, 'nine': 9, 'twelve': 12}[m.group(1).lower()]
                    nper = None
                ys = [int(y) for y in re.findall(r'\b(19[89]\d|20[0-3]\d)\b', raw)]
                if ys and len(raw) < 200:
                    years = list(dict.fromkeys(ys))
                    nper = None
                continue
            if not lab:
                continue
            if nper is None and len(nums) % 3 == 0 and 0 < len(nums) // 3 <= len(years):
                nper = len(nums) // 3
            if nper and len(nums) == 3 * nper:
                for q in range(nper):
                    b, it, rt = nums[3 * q:3 * q + 3]
                    out.append(dict(table_no=tno, months=months, year=years[q] if q < len(years) else None,
                                    label=lab, avg_balance=b, interest=it, rate=rt))
            elif nper and len(nums) == nper:
                for q in range(nper):
                    out.append(dict(table_no=tno, months=months, year=years[q] if q < len(years) else None,
                                    label=lab, avg_balance=nums[q], interest=None, rate=None))
            if re.match(r'(?i)^(net interest income and )?net (interest margin|yield on (interest-)?earning)', lab) or \
                    re.match(r'(?i)^net interest margin', lab):
                if months in (3, 12) and not form.startswith('10-K'):
                    pass
        # unit
        mult = 1e3 if re.search(r'in thousands', head, re.I) else 1e6
        for o in out:
            if o['table_no'] == tno:
                o['mult'] = mult
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    idx = json.loads((RAW / 'filing_index.json').read_text())
    recs = []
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
        rows = parse_tables(lines, f['form'], por)
        for r in rows:
            r.update(accession=f['accession'], form=f['form'], filed=f['filed'], period_of_report=por.isoformat())
        recs += rows
    df = pd.DataFrame(recs)
    for c in ('avg_balance', 'interest'):
        df[c] = df[c] * df['mult']
    df.to_parquet(OUT / 'yields_raw.parquet')
    print(len(df), 'rows from', df.accession.nunique(), 'filings')


if __name__ == '__main__':
    main()
