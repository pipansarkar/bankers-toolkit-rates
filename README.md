# Banker's Toolkit – rates feed

`rates_bundle.json` is what the Banker's Toolkit app downloads on launch. Phones switch to it only when its `rates.lastUpdated` is newer and the file passes validation; otherwise they keep their current rates.

## Automatic (daily 12:30 IST, GitHub Actions, free)
| Data | Source | Rule |
|---|---|---|
| Bank DA (12th BPS) + history + next quarter | [Labour Bureau](https://labourbureau.gov.in/) CPI-IW 2016=100 | DA% = quarterly average CPI-IW (truncated to 2 decimals) − 123.03. Nov–Jan uses Jul–Sep CPI, Feb–Apr Oct–Dec, May–Jul Jan–Mar, Aug–Oct Apr–Jun. |
| Pensioner DR, all 8 IBA categories | same CPI-IW | Half-yearly (Feb–Jul, Aug–Jan). Parts I–VII: 4-point slabs of the 1960-series index over the part's base × % per slab. Part VIII (retired from 01-11-2022): points over 123.03. Reproduces IBA orders of 06.02.2026 and 03.08.2026 exactly. |
| Gold loan valuation rate | [IBJA](https://ibjarates.com/) 22K (916) closing | Lower of previous day's close and 30-day average (RBI gold lending directions, 2025). |
| Small savings rates | [National Savings Institute](https://www.nsiindia.gov.in/) | Latest row of each scheme's "Interest Rate Since Inception" page. |
| Bank holidays (state-wise) | [RBI holiday matrix](https://www.rbi.org.in/Scripts/HolidayMatrixDisplay.aspx) | NI Act holidays for all RBI regional offices with names, Jan of this year to 12 months ahead; refreshed weekly. |
| Circular watch | RBI notification and press release RSS, AIBEA feed | Relevant new items are collected and posted as a **"Circulars to review"** issue every Monday. |

Safety: values are range-checked and limited to a plausible change (DA ±6 points, gold ±15 %, small savings ±1.5 points, DR ±10 %). If a source fails or a value looks wrong, the old value stays and an issue **"Automatic rates update needs attention"** opens (GitHub emails you). It closes itself after the next good run.

## Manual values: edit `manual.json` (works from the GitHub phone app)
Everything that only changes through circulars or the Budget lives in **manual.json**: tax slabs, TDS limits, pay scales, HRA, gratuity cap, LTV tiers, product cards and RBI rules.

1. Open `manual.json`, tap the pencil (edit) icon.
2. Change the number, then **Commit changes**.
3. About a minute later it is checked and live on every phone. A broken or invalid edit is **not** published; an issue tells you what to fix, and phones keep the previous values.

A checklist issue opens every 2 February after the Budget.

From the app project, `bash tool/publish_rates.sh` writes your local config into manual.json (same result).

Run tests: `python3 -m unittest discover scripts`
