# UK Live Grid · Carbon, Fuel Mix & Wasted Wind

A minimalist, mobile-first **GitHub Pages** dashboard tracking Great Britain's live electricity grid using official open UK energy feeds and hourly GitHub Actions updates.

**Live Dashboard:** https://sivakannan28.github.io/uk-grid-tableau/

---

## What It Shows (Mobile & Desktop)
1. **Top KPIs (Current Hour):**
   * **UK Carbon Intensity (`gCO₂/kWh` + Optimal / Moderate / High band)** & **London Regional Grid (`UKPN London`)** — topped up live to the current 30-minute NESO slot in the browser
   * **Total Power (`GW`) & Clean Share (`%`)** — combines Elexon Transmission Wind, NESO Embedded Wind, and Sheffield Embedded Solar
   * **Wasted Wind (`MWh` & `£` paid)** — latest settled hour + rolling 24-hour totals & UK homes equivalent
2. **Fuel Mix:** Clean 8-source view (`Wind`, `Imports`, `Nuclear`, `Natural Gas`, `Hydro`, `Biomass`, `Solar`, `Other & Storage`) plus an expandable subsea interconnector breakdown (France, Denmark, Netherlands, Belgium, Norway, Ireland).
3. **24h Live Grid:** Interactive touch/hover chart switching smoothly between **Carbon (`g/kWh`)**, **Wind (`GW`)**, and **Wasted Wind (`MWh`)**, plus **Next 24h Cleanest Window vs. Peak to Avoid**.
4. **Wasted Wind by Farm:** Defaults to **Past 24h** (all curtailed UK wind farms — Moray East, Moray West, Hornsea 2, Seagreen, North Kyle, etc.) with a 1-tap toggle to **Latest Hour**.
5. **Regional Carbon Split:** All 14 GB DNO regions (`North Scotland` → `London` → `South West`) highlighting the North–South transmission bottleneck.
6. **Live Accuracy Verification (`Verified ✓`):** Reconciles fuel shares (`~100%`), embedded wind addition, and deltas against NESO's live `/generation` feed on every hourly run.

---

## Official Public Data Sources
| Metric | Official Source |
| :--- | :--- |
| **GB & 14 Regional Carbon Intensity + 24h Forecast** | NESO Carbon Intensity API (`api.carbonintensity.org.uk`) |
| **Embedded Wind (`MW`)** | NESO Open Data Portal (`api.neso.energy`) |
| **Transmission Fuel Mix, Interconnectors, Frequency, System Price & Official BOAV Wasted Wind (`MWh` & `£`)** | Elexon Insights Solution / BMRS (`data.elexon.co.uk`) |
| **Embedded Solar (`MW`)** | Sheffield Solar PV Live (`api.solar.sheffield.ac.uk`) |

---

## Enable GitHub Pages (1 Click)
1. Open **Settings → Pages** in this repository.
2. Under **Build and deployment → Source**, choose **GitHub Actions**.
3. Open **Actions → Refresh UK Live Grid & Deploy Pages → Run workflow** (or push to `main`). Within ~30 seconds your dashboard is live at **https://sivakannan28.github.io/uk-grid-tableau/** on desktop and mobile *(tap "Add to Home Screen" on mobile for an app-like experience)*.

Every hour at **`:10 UTC`**, GitHub Actions refreshes `data/dashboard.json` and `data/*.csv`, runs [scripts/prune_data.py](scripts/prune_data.py) automatically if `data/` ever nears GitHub's size limits (`25 MB/file`, `40 MB total`), and deploys the updated dashboard directly to GitHub Pages.

---

## Local Preview & Data Management
```powershell
# Refresh live UK grid data
python scripts/fetch_uk_grid.py

# Preview locally at http://localhost:8000
python -m http.server 8000

# Size-triggered pruning check (leaves history untouched while under 25 MB/file)
python scripts/prune_data.py --max-file-mb 25 --max-total-mb 40

# Manual deletion options
python scripts/prune_data.py --keep-days 90 --dry-run
python scripts/prune_data.py --before 2026-06-01
```
