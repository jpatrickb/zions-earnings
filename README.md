# Zions Bancorporation earnings dataset

Reproducible extraction of Zions Bancorporation (CIK 109380) earnings from every 10-K / 10-Q on SEC EDGAR (1994-2026),
plus an Excel explorer workbook.

## Outputs (`output/`)
| File | Use |
|---|---|
| `Zions_Earnings_Explorer.xlsx` | Main workbook (Excel). Charts resize to the selected start/end years. |
| `Zions_Earnings_Explorer_compat.xlsx` | Same workbook with fixed chart ranges, for Google Sheets / LibreOffice / Mac Numbers (which don't support dynamic chart ranges). Charts start at the chosen year; later empty slots remain at the right. |
| `Zions_Earnings_Explorer.xlsm` | Macro version, built only once `vba/vbaProject.bin` exists (see below). |

## Rebuild
Only inputs are tracked in git (code, reference data, notes). Filings, intermediate tables and workbooks are regenerated.
Requires [uv](https://docs.astral.sh/uv/); it installs the right Python and the locked dependencies on first run.
```
uv run python -I src/run_all.py              # download filings + rebuild everything (~15 min, polite SEC rate limit)
uv run python -I src/run_all.py --skip-fetch # rebuild from data/raw only
```
Intermediate tidy tables are in `data/interim/*.parquet`; validation reports are `data/interim/validation_*.csv`.
Events used for chart shading are in `data/reference/events.csv` (also editable inside the workbook).

## Macro-enabled version (one-time, about 1 minute in Excel)
The workbook needs no macros. `vba/ZionsExplorer.bas` adds three optional helpers: ResetToggles, ExportChartsToPNG and ToggleHelperSheets.
A VBA project can only be produced by Excel itself, so:
1. Open `output/Zions_Earnings_Explorer.xlsx` in Excel, press Alt+F11, then File > Import File... > `vba/ZionsExplorer.bas`.
2. Save as *Excel Macro-Enabled Workbook* (`output/Zions_Earnings_Explorer.xlsm`). That file is ready to share.
3. (Optional, so future rebuilds include the macros automatically)
   `uv run vba_extract.py output/Zions_Earnings_Explorer.xlsm` and move the resulting `vbaProject.bin` into `vba/`.
