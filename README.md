# UK Live Grid, Fuel Mix & Wasted Energy — Tableau Public + GitHub Actions (\$0.00)

A zero-cost hourly data pipeline + pre-wired **Tableau Public** dashboard combining **live UK grid vitals**, **full fuel mix (including embedded solar & every interconnector)**, and **current-hour wasted wind (curtailment MWh & £ cost)**.

---

## Live Public Data Sources (All Free, Zero API Keys)
| Metric | Source | Endpoint / Cadence |
| :--- | :--- | :--- |
| **GB & 14 Regional Carbon Intensity (`gCO₂/kWh`)** | NESO Carbon Intensity API | 30-min live + 24h history |
| **UK Fuel Mix (`GW` & `%`) + Subsea Interconnectors** | Elexon Insights Solution (BMRS) | `/generation/outturn/summary` (30-min) |
| **Embedded UK Solar (`MW`)** | Sheffield Solar PV Live | `v4/gsp/0` (30-min) |
| **Wasted Wind / Curtailment (`MWh`, `£`, per Wind Farm)** | Elexon Insights Solution (BMRS) | Official BOAV Acceptance Volumes + Indicative Cashflows |
| **Grid Frequency (`Hz`) & System Price (`£/MWh`)** | Elexon Insights Solution (BMRS) | `/system/frequency` + `/system-prices` |

---

## What's Inside
* `scripts/fetch_uk_grid.py` — Pure Python stdlib fetcher (zero `pip install`, runs in ~6 seconds) writing 6 clean Tableau-ready CSVs in `data/`:
  1. `data/current_hour_kpis.csv` — Current-hour executive scorecard (GB & London `g/kWh`, `GW`, Clean %, `Hz`, System Price, **Wasted Wind This Hour MWh & £**, 24h totals, UK homes equivalent)
  2. `data/fuel_mix_current.csv` — Current-hour UK fuel mix across Wind, Solar, Nuclear, Gas, Hydro, Biomass, Storage, and all individual Interconnectors
  3. `data/grid_timeseries_24h.csv` — Synchronized 24h half-hourly timeline (`gCO₂/kWh`, `Wind GW`, `Wasted Wind MWh`, curtailment %, `£/MWh`)
  4. `data/wasted_wind_farms.csv` — Individual curtailed wind farms (Moray East, Moray West, Seagreen, etc.) with `is_latest_hour` toggle
  5. `data/regional_carbon_current.csv` — All 14 GB DNO regions with lat/lon coordinates (`North Scotland` → `London` → `South West`)
  6. `data/hourly_history.csv` — Rolling 30-day hourly snapshot archive (up to 720 hours)
* `tableau/UK_Live_Grid_Dashboard.twb` — Ready-to-open Tableau Public workbook wired to `../data/*.csv` (6 sheets + 1 unified 1440×940 dashboard)
* `tableau/UK_Live_Grid_Dashboard.twbx` — Self-contained packaged workbook rebuilt every hour by GitHub Actions
* `scripts/prune_data.py` — **Automatic GitHub size-guard & manual deletion script**: leaves 100% of history untouched while below GitHub limits (`25 MB`/file, `40 MB` total; GitHub warns at `50 MB` and rejects at `100 MB`), and automatically trims the oldest rows down to 80% of the cap if ever exceeded.
* `.github/workflows/refresh_uk_grid.yml` — Runs every hour at `:10 UTC` on GitHub Free Tier (\$0.00), runs `prune_data.py`, commits only lightweight plain-text CSVs + `.twb` (no hourly binary `.twbx` git bloat), and attaches a fresh `.twbx` as a downloadable workflow artifact.
* `scripts/sync_to_gsheets.py` — Optional zero-cost bridge to mirror the CSVs into a Google Sheet for **Tableau Public Web 24-hour automatic refresh**

---

## Automatic & Manual Data Pruning (`scripts/prune_data.py`)
```powershell
# Automatic size-guard (runs automatically every hour in GitHub Actions)
python scripts/prune_data.py --max-file-mb 25 --max-total-mb 40

# Preview without deleting anything
python scripts/prune_data.py --keep-days 90 --dry-run

# Manual delete: keep only the last 90 days
python scripts/prune_data.py --keep-days 90

# Manual delete: remove everything before a specific UTC date
python scripts/prune_data.py --before 2026-06-01

# Manual reset: wipe prunable history back to headers only
python scripts/prune_data.py --reset
```

---

## Quick Start (3 Minutes, \$0.00)

### 1. Open Immediately in Tableau Public Desktop
1. Open **`tableau/UK_Live_Grid_Dashboard.twb`** (or double-click **`tableau/UK_Live_Grid_Dashboard.twbx`**) in **Tableau Public** (free download at https://public.tableau.com/).
2. Inspect the 6 pre-built sheets and the **`UK Live Grid & Wasted Energy`** dashboard.
3. Anytime you want the exact current hour locally, run:
   ```powershell
   python scripts/fetch_uk_grid.py
   ```
   Then press **F5** (Data → Refresh All Extracts) in Tableau Public.

### 2. Automate Hourly Updates on GitHub Actions (\$0.00)
1. Create a new **public** GitHub repository (public repos get **unlimited free GitHub Actions minutes**).
2. Push this folder to GitHub:
   ```powershell
   git init
   git add .
   git commit -m "Initial UK Live Grid & Wasted Wind Tableau pipeline"
   git branch -M main
   git remote add origin https://github.com/<your-username>/uk-grid-tableau.git
   git push -u origin main
   ```
3. In GitHub → **Settings → Actions → General → Workflow permissions**, enable **Read and write permissions**.
4. Go to **Actions → Refresh UK Grid & Wasted Wind (Hourly) → Run workflow** to verify. From then on, GitHub refreshes all CSVs + `.twbx` automatically every hour at `:10 UTC`.

### 3. Optional: Auto-Refresh on Tableau Public Web (Every 24 Hours, \$0.00)
> **Important Tableau Public platform note:** Tableau Public Web does not natively poll raw GitHub CSV URLs — it **does** natively auto-refresh **Google Sheets** once every 24 hours for free.

To turn on hands-free web refreshes on `public.tableau.com`:
1. Create one blank Google Sheet and copy its ID from the URL (`https://docs.google.com/spreadsheets/d/<GOOGLE_SHEET_ID>/edit`).
2. Share that Sheet as **Editor** with a free Google Cloud Service Account email.
3. Add two GitHub Repository Secrets (**Settings → Secrets and variables → Actions**):
   * `GOOGLE_SHEET_ID`
   * `GOOGLE_SHEETS_CREDENTIALS` *(full Service Account JSON)*
4. Run the workflow once — it populates all 6 tabs automatically.
5. In Tableau Public Desktop, swap the data connection to **Google Drive / Google Sheets** pointing at that Sheet, then **Save to Tableau Public** with *"Keep my data in sync with Google Sheets"* checked.

---

## Understanding Wasted Wind Numbers
* **Settlement Lag (~15–20 min):** Elexon publishes official BOAV wind curtailment volumes ~15 minutes after each 30-minute settlement period closes. `current_hour_kpis.csv` reports the **latest complete settled 1-hour window** (2 consecutive 30-min periods, clearly stamped in `curtailment_hour_window_utc`), while `grid_timeseries_24h.csv` leaves unsettled future/in-progress cells blank (`NULL`) instead of plotting a false drop to zero.
* **Net vs. Paid Constraint Cost (`£`):** `wasted_wind_paid_gbp` tracks gross £ paid out to wind farms to switch off (always `≥ £0`). `wasted_wind_gbp` tracks the net balancing cashflow (which can dip negative overnight when merchant wind farms submit positive turn-down bids during low/negative wholesale prices).
