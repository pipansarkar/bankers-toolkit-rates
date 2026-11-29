# Banker's Toolkit – rates

Rates and rules used by the Banker's Toolkit app (DA, HRA, pay scales, post office rates, TDS thresholds, gold loan LTV, tax slabs, product cards, RBI limits).

The app downloads `rates_bundle.json` on launch and switches to it only when its `rates.lastUpdated` date is newer than what the phone already has and the file passes validation. Otherwise it keeps its built-in rates.

Values are estimates for guidance; always check the latest circular.

Do not edit by hand: publish with `bash tool/publish_rates.sh` from the app project.
