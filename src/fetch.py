"""Download every Zions 10-K / 10-Q (and amendments) from SEC EDGAR into data/raw/filings/<accession>/.

- XBRL era (instance available): the XBRL instance + the primary HTML document.
- Pre-XBRL: the full submission .txt (contains the 10-K/10-Q and every exhibit, e.g. EX-13 annual report).

Re-running is cheap: files already on disk are skipped.
"""
import json, re, time, pathlib, sys
import requests

CIK = '109380'
ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW = ROOT / 'data' / 'raw'
UA = {'User-Agent': 'zions-earnings-research admin@example.org'}
FORMS = {'10-K', '10-Q', '10-K405', '10-K/A', '10-Q/A'}
_last = [0.0]


def get(url, binary=False):
    wait = 0.15 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    for attempt in range(5):
        r = requests.get(url, headers=UA, timeout=60)
        _last[0] = time.time()
        if r.status_code == 200:
            return r.content if binary else r.text
        if r.status_code in (429, 503):
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
    r.raise_for_status()


def filing_list():
    """Return list of dicts for all periodic filings, from the submissions JSON (+ paged history)."""
    sub_path = RAW / 'submissions.json'
    if not sub_path.exists():
        sub_path.write_text(get(f'https://data.sec.gov/submissions/CIK{int(CIK):010d}.json'))
    sub = json.loads(sub_path.read_text())
    blocks = [sub['filings']['recent']]
    for f in sub['filings'].get('files', []):
        p = RAW / f['name'].replace(f'CIK{int(CIK):010d}-', '')
        if not p.exists():
            p.write_text(get(f"https://data.sec.gov/submissions/{f['name']}"))
        blocks.append(json.loads(p.read_text()))
    out = {}
    for b in blocks:
        for i, form in enumerate(b['form']):
            if form not in FORMS:
                continue
            acc = b['accessionNumber'][i]
            out[acc] = dict(accession=acc, form=form, filed=b['filingDate'][i], report_date=b['reportDate'][i],
                            primary=b['primaryDocument'][i], is_xbrl=bool(b['isXBRL'][i]))
    return sorted(out.values(), key=lambda r: (r['report_date'], r['filed']))


def instance_names(names):
    """XBRL instance file(s) among a filing's documents (excludes linkbases, schemas, viewer R-files)."""
    return [n for n in names if n.endswith('.xml') and n not in ('FilingSummary.xml', 'defnref.xml')
            and not re.match(r'R\d+\.xml$', n) and not any(s in n for s in ('_cal.', '_def.', '_lab.', '_pre.', '_ref.'))]


def fetch_one(f):
    acc_nodash = f['accession'].replace('-', '')
    d = RAW / 'filings' / acc_nodash
    d.mkdir(parents=True, exist_ok=True)
    meta = d / 'meta.json'
    base = f'https://www.sec.gov/Archives/edgar/data/{CIK}/{acc_nodash}'
    if not meta.exists() or 'files' not in json.loads(meta.read_text()):
        items = json.loads(get(f'{base}/index.json'))['directory']['item']
        f = dict(f, files=[i['name'] for i in items])
        meta.write_text(json.dumps(f, indent=1))
    f = json.loads(meta.read_text())
    names = f['files']
    want = []
    inst = instance_names(names)
    if f['is_xbrl'] and inst:
        want.append(inst[0])
        if f['primary']:
            want.append(f['primary'])
    if not inst or f['report_date'] < '2012':
        want.append(f"{f['accession']}.txt")  # full submission: needed by the pre-XBRL text parser
    for n in want:
        p = d / n
        if not p.exists():
            p.write_bytes(get(f'{base}/{n}', binary=True))
    return f


def main():
    fl = filing_list()
    print(f'{len(fl)} periodic filings')
    for i, f in enumerate(fl):
        try:
            fetch_one(f)
        except Exception as e:  # keep going; report at end
            print('FAILED', f['accession'], e, file=sys.stderr)
        if i % 20 == 0:
            print(i, f['report_date'], f['form'])
    (RAW / 'filing_index.json').write_text(json.dumps(
        [json.loads((RAW / 'filings' / f['accession'].replace('-', '') / 'meta.json').read_text()) for f in fl], indent=1))


if __name__ == '__main__':
    main()
