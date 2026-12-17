"""Rebuild everything from SEC EDGAR:  uv run python -I src/run_all.py [--skip-fetch]

Steps: fetch filings -> XBRL facts -> income statements -> segments -> yields -> fee products -> validation -> workbook.
If vba/vbaProject.bin exists (see README), the macro-enabled .xlsm is rebuilt too.
"""
import subprocess, sys, pathlib, argparse

SRC = pathlib.Path(__file__).resolve().parent
ROOT = SRC.parent
STEPS = ['fetch.py', 'extract_xbrl.py', 'extract_text_tables.py', 'normalize_income.py', 'extract_segments.py',
         'normalize_segments.py', 'extract_yields.py', 'normalize_yields.py', 'extract_fee_products.py', 'validate.py']


def run(script, *args):
    print(f'\n=== {script} {" ".join(args)}', flush=True)
    subprocess.run([sys.executable, '-I', str(SRC / script), *args], check=True, cwd=ROOT)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--skip-fetch', action='store_true', help='reuse data/raw instead of re-downloading')
    a = ap.parse_args()
    for s in STEPS:
        if s == 'fetch.py' and a.skip_fetch:
            continue
        run(s)
    run('build_workbook.py')
    run('build_workbook.py', '--fixed', '--out', str(ROOT / 'output' / 'Zions_Earnings_Explorer_compat.xlsx'))
    vba = ROOT / 'vba' / 'vbaProject.bin'
    if vba.exists():
        run('build_workbook.py', '--vba', str(vba))
