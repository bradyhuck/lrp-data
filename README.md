# EmpowerAg LRP daily data

Builds `data/latest.json` for the LRP Calculator on empoweragtrading.com.

- `lrp_daily.py` downloads USDA RMA's daily LRP rate file (A00630), keeps the seven cattle types the calculator uses
  (Steers Wt 1 and 2, Heifers Wt 1 and 2, Unborn Bulls & Heifers Wt 1 and 2, Fed Cattle steers & heifers), checks the numbers,
  and writes `data/latest.json` plus a dated copy in `data/history/`.
- If any check fails, nothing is written and the run is marked failed. The website keeps showing the last good day.
- If RMA has not posted yet, or cattle sales are suspended that day (holidays, Cattle on Feed report days), the run saves nothing
  and writes a note to `data/status.json`.
- Subsidy percentages are not in this file. They are set once a crop year and live inside the calculator code.
- Runs hourly from 2:25 PM to 7:25 PM Central. Nothing here contains passwords or keys.

Source: USDA, RMA. Test it by hand: Actions tab, "Update LRP data", Run workflow.
