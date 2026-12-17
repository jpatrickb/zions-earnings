"""Extract all numeric facts from every cached XBRL instance into data/interim/xbrl_facts.parquet."""
import json, pathlib, sys
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from xbrl_parse import parse_instance
from fetch import instance_names

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW = ROOT / 'data' / 'raw'
OUT = ROOT / 'data' / 'interim'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for f in json.loads((RAW / 'filing_index.json').read_text()):
        d = RAW / 'filings' / f['accession'].replace('-', '')
        inst = [d / n for n in instance_names(f['files']) if (d / n).exists()]
        if not inst:
            continue
        for x in parse_instance(inst[0]):
            dims = x.pop('dims')
            x['dims'] = json.dumps(dims, sort_keys=True) if dims else ''
            x.update(accession=f['accession'], form=f['form'], filed=f['filed'], report_date=f['report_date'])
            rows.append(x)
    df = pd.DataFrame(rows)
    df.to_parquet(OUT / 'xbrl_facts.parquet')
    print(len(df), 'facts from', df.accession.nunique(), 'filings')


if __name__ == '__main__':
    main()
