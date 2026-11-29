# Banker's Toolkit – rates feed

`rates_bundle.json` is what the Banker's Toolkit app downloads on launch. The app switches to it only when its `rates.lastUpdated` is newer than what the phone has and the file passes validation; otherwise it keeps its current rates.

## Updated automatically every day (GitHub Actions, free)
| Data | Source | How |
|---|---|---|
| Bank DA (12th BPS) + history | [Labour Bureau](https://labourbureau.gov.in/) CPI-IW, base 2016=100 | DA% = quarterly average CPI-IW (truncated to 2 decimals) − 123.03. Nov–Jan uses Jul–Sep, Feb–Apr uses Oct–Dec, May–Jul uses Jan–Mar, Aug–Oct uses Apr–Jun. |
| Gold loan valuation rate | [IBJA](https://ibjarates.com/) 22K (916) closing | Lower of previous day's close and the 30-day average (RBI gold lending directions, 2025). |
| Small savings rates | [National Savings Institute](https://www.nsiindia.gov.in/) | Latest rate row of each scheme's "Interest Rate Since Inception" page. |

Safety: values are range-checked and limited to a sensible change (DA ±6 points, gold ±15 %, small savings ±1.5 points). If a source fails or a value looks wrong, the old value stays and an issue titled **"Automatic rates update needs attention"** is opened (GitHub emails the owner). It closes itself once a run succeeds.

## Not automatic
Tax slabs, TDS limits, pay scales, HRA, pensioner DR, product cards and RBI rules change through circulars and the Budget. Edit them in the app project and run `bash tool/publish_rates.sh`; that keeps the automatic values above. A reminder issue opens every 2 February.

Run tests: `python3 -m unittest discover scripts`
