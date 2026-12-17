"""Extract affiliate-bank (operating segment) tables from every filing.

Segment tables are wide: columns = segment x year (e.g. 'Zions Bank | CB&T | Amegy' then '2006 | 2005 | 2006 | 2005 ...').
HTML filings (2001+) give clean cells; 1998-2001 text filings are handled by character-position alignment.

Output: data/interim/segments_raw.parquet
  accession, form, filed, period_of_report, table_id, months, segment, year, label, value_usd
"""
import json, re, pathlib, sys, datetime as dt
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from doc_rows import filing_lines, document_lines, split_documents, _text_lines, _num, NUM_TOKEN, DASH
from extract_text_tables import period_of_report, is_year_row

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW = ROOT / 'data' / 'raw'
OUT = ROOT / 'data' / 'interim'

SEGMENTS = [  # (canonical, regex on lowercase text with all whitespace removed)
    ('Zions Bank', r'zionsbank|zionsfirst|^zfnb|zionsnationalbank'),
    ('California Bank & Trust', r'cb&t|californiabank|^cbt$'),
    ('Amegy Bank', r'amegy'),
    ('National Bank of Arizona', r'^nbaz?$|nationalbankofarizona|bankofarizona|^national$'),
    ('Nevada State Bank', r'^nsb$|nevadastate'),
    ('Vectra Bank Colorado', r'vectra'),
    ('Commerce Bank of Washington', r'tcbn?w|commercebankofwashington|bankofwashington|commercebanknorthwest|^thecommerce|commercebank$'),
    ('Commerce Bank of Oregon', r'tcbo|commercebankoforegon'),
    ('Other', r'^other$|^otherbanks|^other\(|^otheroperating'),
    ('Consolidated', r'^consolidated|^company$'),
]


def seg_of(text):
    t = re.sub(r'\s+', '', text.lower())
    t = t.replace('&amp;', '&').replace('-', '')
    for name, rx in SEGMENTS:
        if re.search(rx, t):
            return name
    return None


def months_from_text(t, form):
    t = t.lower()
    hits = [(m.start(), m.group(1)) for m in re.finditer(r'(three|six|nine|twelve) months|(years?) ended', t)]
    hits = [(p, w) for p, w in hits]
    for m in re.finditer(r'(three|six|nine|twelve) months|years? ended|quarter ended', t):
        pass
    found = None
    for m in re.finditer(r'(three|six|nine|twelve)[ -]months?|years? ended|year to date|quarter', t):
        found = m.group(0)
    if found is None:
        return 12 if form.startswith('10-K') else None
    return {'three': 3, 'six': 6, 'nine': 9, 'twelve': 12}.get(found.split()[0].split('-')[0], 12 if 'year' in found else 3)


def cells(raw):
    return [c.strip() for c in raw.split(' | ')]


def align_by_position(row, year_row, ncols):
    """Place a row's numbers under the year-header columns using colspan-aware cell positions.

    Needed when some cells are blank (e.g. Amegy has no 2005 column), which shifts the plain number list.
    """
    yg, rg = year_row.get('grid'), row.get('grid')
    if not yg or not rg:
        return None
    ycols = [(s, e) for s, e, t in yg if re.fullmatch(r'(19|20)\d\d', t.strip())]
    if len(ycols) != ncols:
        return None
    vals = [None] * ncols
    hit = False
    for s, e, t in rg[1:]:
        tt = t.replace(' ', '')
        if tt in ('$', ')', '%', ')%'):
            continue
        if not (NUM_TOKEN.match(tt) or tt in DASH):
            continue
        v = _num(tt)
        if v == 'X':
            continue
        c = (s + e) / 2
        inside = [k for k, (ys, ye) in enumerate(ycols) if ys <= s < ye or ys < e <= ye]
        k = inside[0] if inside else min(range(ncols), key=lambda q: abs((ycols[q][0] + ycols[q][1]) / 2 - c))
        vals[k] = v
        hit = True
    return vals if hit else None


def parse_html_segment_tables(lines, form, por):
    """Find header rows whose cells are segment names; parse following year row and data rows."""
    out, tid = [], 0
    i = 0
    context = ''
    while i < len(lines):
        l = lines[i]
        if not l['nums']:
            context = (context + ' ' + l['raw'])[-600:]
        cs = cells(l['raw']) if ' | ' in l['raw'] else []
        segs = [seg_of(c) for c in cs]
        recognized = [s for s in segs if s]
        # keep unrecognized header cells as placeholder columns so a renamed bank cannot shift the columns
        named = [s if s else f'?{c}' for s, c in zip(segs, cs)
                 if s or not re.match(r'(?i)^\(?(in|amounts in|dollar amounts in) (millions|thousands)|^$|^\(unaudited\)', c)]
        if len(recognized) >= 2 and len(set(named)) == len(named) and not l['nums']:
            # year row within next 3 lines (columns = segment x year) ...
            years, j = None, None
            for k in range(i + 1, min(i + 4, len(lines))):
                if is_year_row(lines[k]['nums']):
                    years, j = [int(v) for v in lines[k]['nums']], k
                    break
            # header split over several rows ("Vectra | The Commerce" / "Colorado | Washington | Other | Company"):
            # merge text-only rows between this one and the year row by colspan-aware column position
            if years is not None and j > i + 1 and l.get('grid'):
                hrows = [lines[k] for k in range(i, j) if not lines[k]['nums'] and lines[k].get('grid')]
                base = max(hrows, key=lambda r: len(r['grid']))['grid']
                base = [(s0, e0, []) for s0, e0, t in base
                        if not re.match(r'(?i)^\(?(in|amounts in|dollar amounts in) (millions|thousands)|^\(unaudited\)', t)]
                for hr in hrows:
                    for s0, e0, t in hr['grid']:
                        for bs, be, acc in base:
                            if s0 < be and bs < e0:
                                acc.append(t)
                merged = [' '.join(acc) for _, _, acc in base]
                msegs = [seg_of(t) for t in merged]
                if sum(1 for x in msegs if x) >= 2:
                    named = [x if x else f'?{t}' for x, t in zip(msegs, merged)]
            # ... or 10-K "year block" layout: columns = segments, rows grouped under "2005:" labels
            block_mode = years is None and any(re.match(r'^(19|20)\d\d:?$', lines[k]['label'] or '')
                                               for k in range(i + 1, min(i + 4, len(lines))))
            if not block_mode and (years is None or len(years) % len(named)):
                i += 1
                continue
            if block_mode:
                j = i
                colmap = [(sname, None) for sname in named]
            else:
                ny = len(years) // len(named)
                colmap = [(named[c // ny], years[c]) for c in range(len(years))]
            head = ' '.join(x['raw'] for x in lines[max(0, i - 6):j + 1])
            mult = 1e3 if re.search(r'in thousands', head, re.I) else 1e6
            # 10-K segment tables are always full-year; 10-Q tables say "three/six/nine months"
            months = 12 if form.startswith('10-K') else months_from_text(context + ' ' + head, form)
            tid += 1
            section, block_year = None, None
            for k in range(j + 1, min(j + 80, len(lines))):
                r = lines[k]
                rcs = cells(r['raw']) if ' | ' in r['raw'] else []
                if len([s for s in (seg_of(c) for c in rcs) if s]) >= 2 or is_year_row(r['nums']):
                    break  # next panel / next table's year header
                if not r['nums'] and len(r['raw']) > 90 and ' | ' not in r['raw']:
                    break  # prose paragraph: the table has ended
                ym = re.match(r'^((19|20)\d\d):?$', r['label'] or '')
                if block_mode and ym and not r['nums']:
                    block_year = int(ym.group(1))
                    continue
                if block_mode and re.match(r'^(19|20)\d\d$', r['raw'].strip()):
                    block_year = int(r['raw'].strip())
                    continue
                if not r['nums']:
                    if r['label'] and len(r['label']) < 60:
                        section = r['label']
                    continue
                vals = r['nums']
                if len(vals) != len(colmap):
                    vals = align_by_position(r, lines[j], len(colmap)) if not block_mode else None
                    if vals is None:
                        continue
                for (seg, yr), v in zip(colmap, vals):
                    out.append(dict(table_id=tid, months=months, segment=seg, year=yr if yr else block_year,
                                    section=section, label=r['label'], value=None if v is None else v * mult))
            i = j + 1
            continue
        i += 1
    return out


def parse_text_segment_tables(text, form, por):
    """1998-2002 fixed-width text tables.

    Anchor: the dashed rule under each segment's header block ('-------   -------' one run per segment).
    Header words above a run name the segment; years and numbers below are assigned by character position.
    """
    out, tid = [], 0
    raw = [re.sub(r'<[^>]+>', '', x) for x in text.splitlines()]
    n = len(raw)
    for i in range(1, n - 3):
        runs = [(m.start(), m.end()) for m in re.finditer(r'-{12,}', raw[i])]
        if len(runs) < 2 or re.sub(r'[-\s]', '', raw[i]):
            continue
        hdr = []
        for k in range(i - 1, max(i - 5, -1), -1):
            if not raw[k].strip() or re.search(r'\d', raw[k]) or re.search(r'-{6,}|={6,}', raw[k]):
                break
            hdr.insert(0, raw[k])
        if not hdr:
            continue
        names = []
        for s0, e0 in runs:
            parts = [h[max(0, s0 - 2):e0 + 2].strip() for h in hdr]
            names.append(seg_of(' '.join(p for p in parts if p)))
        if sum(1 for x in names if x) < 2:
            continue
        yl = None
        for k in range(i + 1, min(i + 4, n)):
            ys = [(m.start(), m.end(), int(m.group(1))) for m in re.finditer(r'\b(19[89]\d|20[0-3]\d)\b', raw[k])]
            if len(ys) >= len(runs):
                yl = (k, ys)
                break
        if yl is None:
            continue
        k0, ys = yl
        cols = []
        for s0, e0, y in ys:
            c = (s0 + e0) / 2
            seg = None
            for (rs, re_), nm in zip(runs, names):
                if rs - 3 <= c <= re_ + 3:
                    seg = nm
            cols.append((seg, y, c))
        context = '\n'.join(raw[max(0, i - 80):i])
        mult = 1e3 if re.search(r'in thousands', '\n'.join(raw[max(0, i - 6):k0 + 1]), re.I) else 1e6
        months = 12 if form.startswith('10-K') else months_from_text(context, form)
        tid += 1
        block = []
        for k in range(k0 + 1, min(k0 + 60, n)):
            ln = raw[k]
            if len(re.findall(r'-{12,}', ln)) >= 2 and not re.sub(r'[-\s]', '', ln) and block and \
                    re.search(r'\b(19|20)\d\d\b', ' '.join(raw[k + 1:k + 3])):
                break
            if re.match(r'\s*(For the|The following|ZIONS BANCORPORATION)', ln):
                break
            block.append(ln)
        for item in _text_lines('\n'.join(block)):
            nums = item['nums']
            if len(nums) != len(cols):
                continue
            for (seg, y, _), v in zip(cols, nums):
                if seg is None:
                    continue
                out.append(dict(table_id=1000 + tid, months=months, segment=seg, year=y, section=None,
                                label=item['label'], value=None if v is None else v * mult))
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    idx = json.loads((RAW / 'filing_index.json').read_text())
    recs, report = [], []
    for f in idx:
        if f['report_date'] < '1998':
            continue
        d = RAW / 'filings' / f['accession'].replace('-', '')
        txt_p = d / f"{f['accession']}.txt"
        rows = []
        if txt_p.exists():
            txt = txt_p.read_text(encoding='latin-1')
            por = period_of_report(txt)
            lines = filing_lines(txt, {'10-', 'EX-13'})
            rows = parse_html_segment_tables(lines, f['form'], por)
            if not rows:
                for dtype, body in split_documents(txt):
                    if dtype.startswith(('10-', 'EX-13')):
                        rows += parse_text_segment_tables(body, f['form'], por)
        elif f['primary'] and (d / f['primary']).exists():
            por = dt.date.fromisoformat(f['report_date'])
            lines = document_lines((d / f['primary']).read_text(encoding='utf-8', errors='replace'))
            rows = parse_html_segment_tables(lines, f['form'], por)
        else:
            continue
        for r in rows:
            r.update(accession=f['accession'], form=f['form'], filed=f['filed'], period_of_report=por.isoformat())
        recs += rows
        report.append((f['report_date'], f['form'], len(rows), len({r['table_id'] for r in rows}),
                       sorted({r['segment'] for r in rows})))
    df = pd.DataFrame(recs)
    df.to_parquet(OUT / 'segments_raw.parquet')
    for r in report:
        print(r[0], r[1], 'values', r[2], 'tables', r[3], len(r[4]), 'segments')


if __name__ == '__main__':
    main()
