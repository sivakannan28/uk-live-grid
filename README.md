# UK Live Grid · Carbon, Fuel Mix & Wasted Wind (GitHub Pages + GitHub Actions, \$0.00)

A minimalist, mobile-first **GitHub Pages** dashboard tracking Great Britain's live electricity grid — **no Tableau Public, no servers, no API keys, \$0.00 forever**.

**Live URL (once GitHub Pages is enabled):** https://sivakannan28.github.io/uk-grid-tableau/

---

## What It Shows (Mobile & Desktop)
1. **Top KPIs (Current Hour):**
   * **UK Carbon Intensity (`gCO₂/kWh` + Optimal/Moderate/High band)** & **London Regional Grid (`UKPN London`)** — auto-topped up live to the current 30-minute NESO slot right in the browser
   * **Total Power (`GW`) & Clean Share (`%`)** — includes both **Elexon Transmission Wind**, **NESO Embedded Wind**, and **Sheffield Embedded Solar**
   * **Wasted Wind (`MWh` & `£` paid)** — latest settled hour + rolling 24h totals & UK homes powered equivalent
2. **Fuel Mix:** Clean 8-source view (`Wind`, `Imports`, `Nuclear`, `Natural Gas`, `Hydro`, `Biomass`, `Solar`, `Other & Storage`) plus expandable subsea interconnector breakdown (France, Denmark, Netherlands, Belgium, Norway, Ireland).
3. **24h Live Grid:** Interactive touch/hover chart switching smoothly between **Carbon (`g/kWh`)**, **Wind (`GW`)**, and **Wasted Wind (`MWh`)**, plus **Next 24h Cleanest Window vs. Peak to Avoid**.
4. **Wasted Wind by Farm:** Defaults to **Past 24h** (showing all curtailed UK wind farms — Moray East, Moray West, Hornsea 2, Seagreen, North Kyle, etc.) with a 1-tap toggle to **Latest Hour**.
5. **Regional Carbon Split:** All 14 GB DNO regions (`North Scotland` → `London` → `South West`) illustrating the North–South transmission bottleneck.
6. **Live Accuracy Verification (`Verified ✓`):** Reconciles fuel shares (`~100%`), embedded wind addition, and deltas vs. NESO's live `/generation` feed on every hourly run.

---

## Official Zero-Auth Data Sources
| Metric | Official Source |
| :--- | :--- |
| **GB & 14 Regional Carbon Intensity + 24h Forecast** | NESO Carbon Intensity API (`api.carbonintensity.org.uk`) |
| **Embedded Wind (`MW`)** | NESO Open Data Portal (`api.neso.energy`) |
| **Transmission Fuel Mix, Interconnectors, Frequency, System Price & Official BOAV Wasted Wind (`MWh` & `£`)** | Elexon Insights Solution / BMRS (`data.elexon.co.uk`) |
| **Embedded Solar (`MW`)** | Sheffield Solar PV Live (`api.solar.sheffield.ac.uk`) |

---

## Enable GitHub Pages in 2 Clicks (\$0.00)
1. Open **Settings → Pages** in your GitHub repository.
2. Under **Build and deployment → Source**, select **Deploy from a branch** → Branch **`main`** / Folder **`/ (root)`** → **Save**.
3. Wait ~30 seconds, then open **https://sivakannan28.github.io/uk-grid-tableau/** on your phone or desktop *(you can also tap "Add to Home Screen" on mobile)*.

Every hour at **`:10 UTC`**, GitHub Actions updates `data/dashboard.json` and `data/*.csv`, automatically runs [scripts/prune_data.py](scripts/prune_data.py) if `data/` ever approaches GitHub's size limits (`25 MB/file`, `40 MB total`), and GitHub Pages refreshes live automatically.

---

## Run Locally or Prune Data Manually
```powershell
# Refresh live UK data
python scripts/fetch_uk_grid.py

# Preview locally at http://localhost:8000
python -m http.server 8000

# Automatic size-guard check (leaves history untouched while under 25 MB/file)
python scripts/prune_data.py --max-file-mb 25 --max-total-mb 40

# Manual deletion options
python scripts/prune_data.py --keep-days 90 --dry-run
python scripts/prune_data.py --before 2026-06-01
```
