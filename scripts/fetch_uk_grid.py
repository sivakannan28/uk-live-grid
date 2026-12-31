#!/usr/bin/env python3
"""
UK Live Grid, Fuel Mix & Wasted Energy Pipeline for Tableau Public.

Pulls free, zero-auth live feeds every hour from:
  1. NESO Carbon Intensity API (GB National + 14 GB Regions + 24h history)
  2. Elexon Insights Solution (BMRS) API v1:
       - Generation Outturn Summary (live 24h fuel mix + interconnectors)
       - BM Units Reference (287+ Wind farms + capacity)
       - Acceptance Volumes / BOAV (exact curtailed MWh per BMU per 30-min SP)
       - Indicative Bid Cashflows (exact £ curtailment cost per BMU)
       - System Frequency (Hz) & System Prices (£/MWh)
  3. Sheffield Solar PV Live API (embedded UK Solar MW)

Writes 6 Tableau-ready CSVs under data/. Pure Python stdlib (zero pip installs).
"""

from __future__ import annotations

import csv
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

USER_AGENT = "uk-grid-tableau-pipeline/1.0"
OFGEM_UK_HOME_KWH_PER_DAY = 7.4  # ~2,700 kWh/yr Ofgem typical medium UK household

# Clean human-readable mapping for Elexon fuelType codes
FUEL_META: dict[str, tuple[str, str, bool]] = {
    # code: (display_name, category, is_clean)
    "WIND": ("Wind", "Renewable", True),
    "SOLAR": ("Solar (Embedded)", "Renewable", True),
    "NPSHYD": ("Hydro", "Renewable", True),
    "NUCLEAR": ("Nuclear", "Low Carbon", True),
    "BIOMASS": ("Biomass", "Low Carbon", True),
    "CCGT": ("Natural Gas (CCGT)", "Fossil", False),
    "OCGT": ("Peaking Gas (OCGT)", "Fossil", False),
    "COAL": ("Coal", "Fossil", False),
    "OIL": ("Oil", "Fossil", False),
    "PS": ("Pumped Storage", "Storage", True),
    "OTHER": ("Other / Batteries", "Other", False),
    # Individual Subsea Interconnectors
    "INTFR": ("France (IFA)", "Interconnector", False),
    "INTIFA2": ("France (IFA2)", "Interconnector", False),
    "INTELEC": ("France (ElecLink)", "Interconnector", False),
    "INTNED": ("Netherlands (BritNed)", "Interconnector", False),
    "INTNEM": ("Belgium (Nemo Link)", "Interconnector", False),
    "INTNSL": ("Norway (North Sea Link)", "Interconnector", True),
    "INTVKL": ("Denmark (Viking Link)", "Interconnector", True),
    "INTIRL": ("Ireland (Moyle)", "Interconnector", False),
    "INTEW": ("Ireland (East-West)", "Interconnector", False),
    "INTGRNL": ("Ireland (Greenlink)", "Interconnector", False),
}

# Approximate GB DNO region centroids for native Tableau map visualization
REGION_COORDS: dict[int, tuple[float, float]] = {
    1: (57.48, -4.22),   # North Scotland
    2: (55.86, -3.50),   # South Scotland
    3: (53.65, -2.65),   # North West England
    4: (54.97, -1.61),   # North East England
    5: (53.80, -1.55),   # Yorkshire
    6: (53.15, -3.50),   # North Wales & Merseyside
    7: (51.75, -3.55),   # South Wales
    8: (52.48, -1.90),   # West Midlands
    9: (52.85, -1.00),   # East Midlands
    10: (52.20, 0.50),   # East England
    11: (50.85, -3.55),  # South West England
    12: (51.15, -1.45),  # South England
    13: (51.51, -0.13),  # London
    14: (51.15, 0.55),   # South East England
}

CLEAN_BMU_FUELS = {"WIND", "NPSHYD", "NUCLEAR", "BIOMASS"}


def fetch_json(url: str, timeout: int = 25, retries: int = 3) -> Any:
    """HTTP GET JSON with exponential backoff."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (2**attempt))
    raise RuntimeError(f"Failed fetching {url}: {last_err}")


def parse_iso_utc(raw: str) -> datetime:
    """Parse ISO-8601 UTC string (with Z or +00:00) into aware UTC datetime."""
    cleaned = raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_tableau_dt(dt: datetime) -> str:
    """Format UTC datetime in Tableau-native YYYY-MM-DD HH:MM:SS format."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def floor_half_hour(dt: datetime) -> datetime:
    """Floor datetime to exact 30-minute boundary."""
    minute = 0 if dt.minute < 30 else 30
    return dt.replace(minute=minute, second=0, microsecond=0)


def fetch_bmu_lookup() -> dict[str, dict[str, Any]]:
    """Fetch Elexon BM Units reference table keyed by elexonBmUnit."""
    rows = fetch_json("https://data.elexon.co.uk/bmrs/api/v1/reference/bmunits/all", timeout=30)
    lookup: dict[str, dict[str, Any]] = {}
    for row in rows:
        bmu_id = row.get("elexonBmUnit")
        if not bmu_id:
            continue
        fuel = str(row.get("fuelType") or "OTHER").upper()
        try:
            cap = float(row.get("generationCapacity") or 0.0)
        except (TypeError, ValueError):
            cap = 0.0
        name = (row.get("leadPartyName") or row.get("bmUnitName") or bmu_id).strip()
        lookup[bmu_id] = {
            "bm_unit": bmu_id,
            "ng_bm_unit": (row.get("nationalGridBmUnit") or "").strip(),
            "fuel_type": fuel,
            "farm_name": name,
            "capacity_mw": round(cap, 2),
        }
    return lookup


def fetch_elexon_curtailment(
    dates: list[str], bmu_lookup: dict[str, dict[str, Any]]
) -> tuple[dict[datetime, dict[str, float]], list[dict[str, Any]], datetime | None]:
    """
    Fetch exact BOAV bid acceptance volumes + indicative cashflows across given settlement dates.

    Returns:
      - period_totals: dict keyed by period startTime UTC -> {wasted_wind_mwh, wasted_wind_gbp,
                       wasted_other_clean_mwh, wasted_other_clean_gbp, wind_farms_curtailed}
      - farm_rows: list of per-(period, wind_bmu) rows with curtailed_mwh and constraint_cost_gbp
      - latest_period_dt: latest settlement period UTC startTime present in BOAV
    """
    # Aggregate BOAV acceptance volumes by (startTime_utc, bmUnit)
    vol_by_key: dict[tuple[datetime, str, str, int], float] = defaultdict(float)
    cf_by_key: dict[tuple[datetime, str], float] = defaultdict(float)
    latest_period_dt: datetime | None = None

    for d_str in dates:
        try:
            acc_payload = fetch_json(
                f"https://data.elexon.co.uk/bmrs/api/v1/balancing/settlement/acceptance/volumes/all/bid/{d_str}",
                timeout=35,
            )
            acc_rows = acc_payload.get("data", []) if isinstance(acc_payload, dict) else []
        except Exception as exc:
            print(f"[warn] BOAV fetch failed for {d_str}: {exc}", file=sys.stderr)
            acc_rows = []

        for r in acc_rows:
            bmu = r.get("bmUnit")
            st_raw = r.get("startTime")
            if not bmu or not st_raw:
                continue
            st_dt = floor_half_hour(parse_iso_utc(st_raw))
            if latest_period_dt is None or st_dt > latest_period_dt:
                latest_period_dt = st_dt
            info = bmu_lookup.get(bmu)
            if not info or info["fuel_type"] not in CLEAN_BMU_FUELS:
                continue
            vol = abs(float(r.get("totalVolumeAccepted") or 0.0))
            if vol <= 0.0:
                continue
            s_date = str(r.get("settlementDate") or d_str)
            sp = int(r.get("settlementPeriod") or 0)
            vol_by_key[(st_dt, bmu, s_date, sp)] += vol

        try:
            cf_payload = fetch_json(
                f"https://data.elexon.co.uk/bmrs/api/v1/balancing/settlement/indicative/cashflows/all/bid/{d_str}",
                timeout=35,
            )
            cf_rows = cf_payload.get("data", []) if isinstance(cf_payload, dict) else []
        except Exception as exc:
            print(f"[warn] Cashflow fetch failed for {d_str}: {exc}", file=sys.stderr)
            cf_rows = []

        for r in cf_rows:
            bmu = r.get("bmUnit")
            st_raw = r.get("startTime")
            if not bmu or not st_raw:
                continue
            info = bmu_lookup.get(bmu)
            if not info or info["fuel_type"] not in CLEAN_BMU_FUELS:
                continue
            st_dt = floor_half_hour(parse_iso_utc(st_raw))
            # Negative Elexon cashflow = paid out by NESO/consumers to turn down generation
            cf_by_key[(st_dt, bmu)] += -float(r.get("totalCashflow") or 0.0)

    period_totals: dict[datetime, dict[str, Any]] = {}
    farm_rows: list[dict[str, Any]] = []

    for (st_dt, bmu, s_date, sp), mwh in sorted(vol_by_key.items()):
        info = bmu_lookup[bmu]
        cost_gbp = cf_by_key.get((st_dt, bmu), 0.0)
        slot = period_totals.setdefault(
            st_dt,
            {
                "wasted_wind_mwh": 0.0,
                "wasted_wind_gbp": 0.0,
                "wasted_wind_paid_gbp": 0.0,
                "wasted_other_clean_mwh": 0.0,
                "wasted_other_clean_gbp": 0.0,
                "wind_farms_set": set(),
            },
        )
        if info["fuel_type"] == "WIND":
            slot["wasted_wind_mwh"] += mwh
            slot["wasted_wind_gbp"] += cost_gbp
            slot["wasted_wind_paid_gbp"] += max(0.0, cost_gbp)
            slot["wind_farms_set"].add(bmu)
            avg_price = (cost_gbp / mwh) if mwh > 0 else 0.0
            farm_rows.append(
                {
                    "timestamp_utc": fmt_tableau_dt(st_dt),
                    "settlement_date": s_date,
                    "settlement_period": sp,
                    "bm_unit": bmu,
                    "ng_bm_unit": info["ng_bm_unit"],
                    "wind_farm_name": info["farm_name"],
                    "capacity_mw": info["capacity_mw"],
                    "curtailed_mwh": round(mwh, 3),
                    "constraint_cost_gbp": round(cost_gbp, 2),
                    "avg_bid_price_gbp_mwh": round(avg_price, 2),
                    "_st_dt": st_dt,
                }
            )
        else:
            slot["wasted_other_clean_mwh"] += mwh
            slot["wasted_other_clean_gbp"] += cost_gbp

    # Convert sets to counts
    for slot in period_totals.values():
        slot["wind_farms_curtailed"] = len(slot.pop("wind_farms_set"))

    return period_totals, farm_rows, latest_period_dt


def fetch_sheffield_solar(start_dt: datetime, end_dt: datetime) -> dict[datetime, float]:
    """Fetch Sheffield Solar PV Live embedded GB solar generation (MW) by 30-min timestamp."""
    s_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    e_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"https://api.solar.sheffield.ac.uk/pvlive/api/v4/gsp/0?start={s_iso}&end={e_iso}"
    try:
        payload = fetch_json(url, timeout=20)
        solar_map: dict[datetime, float] = {}
        for row in payload.get("data", []):
            if len(row) >= 3 and row[1] is not None:
                dt = floor_half_hour(parse_iso_utc(str(row[1])))
                mw = float(row[2] or 0.0)
                solar_map[dt] = max(0.0, mw)
        return solar_map
    except Exception as exc:
        print(f"[warn] Sheffield Solar fetch failed: {exc}", file=sys.stderr)
        return {}


def fetch_neso_intensity_history(start_dt: datetime, end_dt: datetime) -> dict[datetime, dict[str, Any]]:
    """Fetch NESO National GB carbon intensity history by 30-min timestamp."""
    s_iso = start_dt.strftime("%Y-%m-%dT%H:%MZ")
    e_iso = end_dt.strftime("%Y-%m-%dT%H:%MZ")
    payload = fetch_json(f"https://api.carbonintensity.org.uk/intensity/{s_iso}/{e_iso}", timeout=20)
    out: dict[datetime, dict[str, Any]] = {}
    for row in payload.get("data", []):
        dt = floor_half_hour(parse_iso_utc(row["from"]))
        inten = row.get("intensity", {})
        val = inten.get("actual")
        if val is None:
            val = inten.get("forecast")
        out[dt] = {
            "intensity_g_kwh": float(val) if val is not None else None,
            "forecast_g_kwh": float(inten["forecast"]) if inten.get("forecast") is not None else None,
            "index": str(inten.get("index") or "unknown"),
        }
    return out


def fetch_neso_regions() -> tuple[list[dict[str, Any]], float | None]:
    """Fetch all 14 GB DNO regions from NESO /regional + return London intensity."""
    payload = fetch_json("https://api.carbonintensity.org.uk/regional", timeout=20)
    block = payload.get("data", [{}])[0]
    ts_utc = fmt_tableau_dt(parse_iso_utc(block["from"])) if block.get("from") else fmt_tableau_dt(datetime.now(timezone.utc))
    rows: list[dict[str, Any]] = []
    london_intensity: float | None = None

    for reg in block.get("regions", []):
        rid = int(reg.get("regionid", 0))
        if rid not in REGION_COORDS:
            # Skip GB/England/Scotland/Wales aggregate pseudo-regions (15,16,17,18) for clean DNO map
            continue
        lat, lon = REGION_COORDS[rid]
        inten = reg.get("intensity", {})
        val = float(inten.get("forecast") or 0.0)
        if rid == 13:
            london_intensity = val
        mix = {m["fuel"]: float(m.get("perc") or 0.0) for m in reg.get("generationmix", [])}
        clean_pct = mix.get("wind", 0.0) + mix.get("solar", 0.0) + mix.get("nuclear", 0.0) + mix.get("hydro", 0.0) + mix.get("biomass", 0.0)
        rows.append(
            {
                "updated_utc": ts_utc,
                "region_id": rid,
                "region_name": reg.get("shortname", f"Region {rid}"),
                "dno_region": reg.get("dnoregion", ""),
                "intensity_g_kwh": round(val, 1),
                "intensity_index": str(inten.get("index") or "unknown").title(),
                "wind_pct": round(mix.get("wind", 0.0), 1),
                "solar_pct": round(mix.get("solar", 0.0), 1),
                "nuclear_pct": round(mix.get("nuclear", 0.0), 1),
                "gas_pct": round(mix.get("gas", 0.0), 1),
                "imports_pct": round(mix.get("imports", 0.0), 1),
                "biomass_pct": round(mix.get("biomass", 0.0), 1),
                "hydro_pct": round(mix.get("hydro", 0.0), 1),
                "clean_share_pct": round(min(100.0, clean_pct), 1),
                "latitude": lat,
                "longitude": lon,
            }
        )
    rows.sort(key=lambda r: r["intensity_g_kwh"])
    return rows, london_intensity


def fetch_system_prices(dates: list[str]) -> dict[datetime, dict[str, float]]:
    """Fetch Elexon System Sell/Buy prices (£/MWh) and NIV (MWh) across settlement dates."""
    prices: dict[datetime, dict[str, float]] = {}
    for d_str in dates:
        try:
            payload = fetch_json(
                f"https://data.elexon.co.uk/bmrs/api/v1/balancing/settlement/system-prices/{d_str}",
                timeout=25,
            )
            for r in payload.get("data", []):
                if not r.get("startTime"):
                    continue
                dt = floor_half_hour(parse_iso_utc(r["startTime"]))
                prices[dt] = {
                    "system_price_gbp_mwh": float(r.get("systemSellPrice") or 0.0),
                    "net_imbalance_mwh": float(r.get("netImbalanceVolume") or 0.0),
                }
        except Exception as exc:
            print(f"[warn] System prices fetch failed for {d_str}: {exc}", file=sys.stderr)
    return prices


def fetch_latest_frequency(now_utc: datetime) -> float | None:
    """Fetch latest Elexon UK Grid Frequency (Hz)."""
    from_iso = (now_utc - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        payload = fetch_json(
            f"https://data.elexon.co.uk/bmrs/api/v1/system/frequency?from={from_iso}&to={to_iso}",
            timeout=20,
        )
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        if rows:
            return round(float(rows[-1]["frequency"]), 3)
    except Exception as exc:
        print(f"[warn] System frequency fetch failed: {exc}", file=sys.stderr)
    return None


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    """Write UTF-8 CSV cleanly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def append_rolling_history(kpi_row: dict[str, Any]) -> int:
    """Append current hourly KPI snapshot to data/hourly_history.csv (deduped by hour; size-pruned by prune_data.py)."""
    history_path = DATA_DIR / "hourly_history.csv"
    fieldnames = list(kpi_row.keys())
    existing: dict[str, dict[str, Any]] = {}

    if history_path.exists():
        with history_path.open("r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                key = str(row.get("snapshot_hour_utc") or "")
                if key:
                    existing[key] = row

    existing[str(kpi_row["snapshot_hour_utc"])] = {k: str(v) for k, v in kpi_row.items()}
    ordered = [existing[k] for k in sorted(existing.keys())]
    write_csv(history_path, fieldnames, ordered)
    return len(ordered)


def run_pipeline() -> dict[str, Any]:
    """Execute full hourly UK grid, fuel mix, and wasted energy refresh."""
    now_utc = datetime.now(timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    yesterday_str = (now_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    dates = [yesterday_str, today_str]

    print(f"[info] Starting UK Grid Tableau refresh at {now_utc.isoformat()}")

    # 1. Elexon Generation Outturn Summary (last ~24h by 30-min period)
    gen_summary = fetch_json("https://data.elexon.co.uk/bmrs/api/v1/generation/outturn/summary", timeout=25)
    gen_by_dt: dict[datetime, dict[str, Any]] = {}
    for entry in gen_summary:
        dt = floor_half_hour(parse_iso_utc(entry["startTime"]))
        fuels = {str(item["fuelType"]).upper(): float(item.get("generation") or 0.0) for item in entry.get("data", [])}
        gen_by_dt[dt] = {
            "settlement_period": int(entry.get("settlementPeriod") or 0),
            "fuels": fuels,
        }

    if not gen_by_dt:
        raise RuntimeError("No generation outturn data returned by Elexon API")

    sorted_gen_dts = sorted(gen_by_dt.keys())
    latest_gen_dt = sorted_gen_dts[-1]
    window_start_dt = latest_gen_dt - timedelta(hours=24)

    # 2. Sheffield Solar PV Live (24h embedded solar MW)
    solar_by_dt = fetch_sheffield_solar(window_start_dt - timedelta(hours=1), now_utc + timedelta(minutes=30))

    # 3. NESO National 24h Intensity + All 14 GB Regions
    intensity_by_dt = fetch_neso_intensity_history(window_start_dt - timedelta(hours=1), now_utc + timedelta(minutes=30))
    regional_rows, london_intensity = fetch_neso_regions()

    # 4. Elexon BM Units + Exact Wind Curtailment (BOAV + Cashflows)
    bmu_lookup = fetch_bmu_lookup()
    curtail_by_dt, farm_rows, latest_boav_dt = fetch_elexon_curtailment(dates, bmu_lookup)

    # 5. Elexon System Prices + Live Frequency
    sys_prices = fetch_system_prices(dates)
    grid_freq_hz = fetch_latest_frequency(now_utc) or 50.0

    # Determine latest settled 1-hour curtailment window (2 consecutive 30-min settlement periods)
    if latest_boav_dt is not None:
        latest_hour_curtail_dts = {latest_boav_dt, latest_boav_dt - timedelta(minutes=30)}
        curtail_hour_label = (
            f"{(latest_boav_dt - timedelta(minutes=30)).strftime('%H:%M')}–"
            f"{(latest_boav_dt + timedelta(minutes=30)).strftime('%H:%M')} UTC"
        )
    else:
        latest_hour_curtail_dts = set()
        curtail_hour_label = "N/A"

    # Build 24h half-hourly combined time series (grid_timeseries_24h.csv)
    ts_rows: list[dict[str, Any]] = []
    rolling_24h_dts = [dt for dt in sorted_gen_dts if dt > window_start_dt]
    latest_two_gen_dts = set(rolling_24h_dts[-2:])

    for dt in rolling_24h_dts:
        entry = gen_by_dt[dt]
        fuels = dict(entry["fuels"])
        solar_mw = solar_by_dt.get(dt, 0.0)
        fuels["SOLAR"] = solar_mw

        # Positive generation sum (exports on interconnectors can be negative)
        pos_total_mw = sum(max(0.0, v) for v in fuels.values())
        net_total_mw = sum(fuels.values())
        wind_mw = max(0.0, fuels.get("WIND", 0.0))
        nuclear_mw = max(0.0, fuels.get("NUCLEAR", 0.0))
        gas_mw = max(0.0, fuels.get("CCGT", 0.0) + fuels.get("OCGT", 0.0))
        biomass_mw = max(0.0, fuels.get("BIOMASS", 0.0))
        hydro_mw = max(0.0, fuels.get("NPSHYD", 0.0))
        imports_mw = sum(v for k, v in fuels.items() if k.startswith("INT"))
        other_mw = max(0.0, fuels.get("OTHER", 0.0) + fuels.get("PS", 0.0) + fuels.get("OIL", 0.0) + fuels.get("COAL", 0.0))

        # Clean generation share (Wind + Solar + Nuclear + Hydro + Biomass + Nordic Clean Interconnectors)
        clean_mw = (
            wind_mw
            + solar_mw
            + nuclear_mw
            + hydro_mw
            + biomass_mw
            + max(0.0, fuels.get("INTNSL", 0.0))
            + max(0.0, fuels.get("INTVKL", 0.0))
        )
        clean_pct = (clean_mw / pos_total_mw * 100.0) if pos_total_mw > 0 else 0.0

        neso = intensity_by_dt.get(dt, {})
        curt = curtail_by_dt.get(dt, {})
        sp_price = sys_prices.get(dt, {})
        curt_settled = latest_boav_dt is not None and dt <= latest_boav_dt

        if curt_settled:
            wasted_wind_mwh = float(curt.get("wasted_wind_mwh", 0.0))
            wasted_other_mwh = float(curt.get("wasted_other_clean_mwh", 0.0))
            wasted_total_mwh = wasted_wind_mwh + wasted_other_mwh
            wasted_wind_gbp = float(curt.get("wasted_wind_gbp", 0.0))
            wasted_wind_paid_gbp = float(curt.get("wasted_wind_paid_gbp", 0.0))
            actual_wind_mwh = wind_mw * 0.5
            potential_wind_mwh = actual_wind_mwh + wasted_wind_mwh
            wind_curtail_rate_pct = (wasted_wind_mwh / potential_wind_mwh * 100.0) if potential_wind_mwh > 0 else 0.0
            farms_curt_cnt: Any = int(curt.get("wind_farms_curtailed", 0))
        else:
            wasted_wind_mwh = ""  # type: ignore[assignment]
            wasted_other_mwh = ""  # type: ignore[assignment]
            wasted_total_mwh = ""  # type: ignore[assignment]
            wasted_wind_gbp = ""  # type: ignore[assignment]
            wasted_wind_paid_gbp = ""  # type: ignore[assignment]
            wind_curtail_rate_pct = ""  # type: ignore[assignment]
            farms_curt_cnt = ""

        ts_rows.append(
            {
                "timestamp_utc": fmt_tableau_dt(dt),
                "settlement_date": dt.strftime("%Y-%m-%d"),
                "settlement_period": entry["settlement_period"],
                "is_current_hour": "TRUE" if dt in latest_two_gen_dts else "FALSE",
                "is_latest_curtail_hour": "TRUE" if dt in latest_hour_curtail_dts else "FALSE",
                "gb_intensity_g_kwh": round(neso["intensity_g_kwh"], 1) if neso.get("intensity_g_kwh") is not None else "",
                "gb_intensity_index": str(neso.get("index") or "unknown").title(),
                "total_generation_gw": round(net_total_mw / 1000.0, 3),
                "wind_gw": round(wind_mw / 1000.0, 3),
                "solar_gw": round(solar_mw / 1000.0, 3),
                "nuclear_gw": round(nuclear_mw / 1000.0, 3),
                "gas_gw": round(gas_mw / 1000.0, 3),
                "biomass_gw": round(biomass_mw / 1000.0, 3),
                "hydro_gw": round(hydro_mw / 1000.0, 3),
                "imports_net_gw": round(imports_mw / 1000.0, 3),
                "other_gw": round(other_mw / 1000.0, 3),
                "clean_share_pct": round(min(100.0, clean_pct), 1),
                "wasted_wind_mwh": round(wasted_wind_mwh, 2) if curt_settled else "",
                "wasted_other_clean_mwh": round(wasted_other_mwh, 2) if curt_settled else "",
                "wasted_clean_total_mwh": round(wasted_total_mwh, 2) if curt_settled else "",
                "wasted_wind_gbp": round(wasted_wind_gbp, 2) if curt_settled else "",
                "wasted_wind_paid_gbp": round(wasted_wind_paid_gbp, 2) if curt_settled else "",
                "wind_curtailment_rate_pct": round(wind_curtail_rate_pct, 2) if curt_settled else "",
                "wind_farms_curtailed": farms_curt_cnt,
                "system_price_gbp_mwh": round(sp_price["system_price_gbp_mwh"], 2) if "system_price_gbp_mwh" in sp_price else "",
            }
        )

    # Build Current Hour Fuel Mix (fuel_mix_current.csv) — average across latest 2 half-hours (1 full hour)
    latest_fuels_accum: dict[str, list[float]] = defaultdict(list)
    for dt in sorted(latest_two_gen_dts):
        f = dict(gen_by_dt[dt]["fuels"])
        f["SOLAR"] = solar_by_dt.get(dt, 0.0)
        for code, mw in f.items():
            latest_fuels_accum[code].append(mw)

    fuel_mix_rows: list[dict[str, Any]] = []
    avg_fuels_mw = {code: (sum(vals) / len(vals)) for code, vals in latest_fuels_accum.items()}
    pos_sum_mw = sum(max(0.0, v) for v in avg_fuels_mw.values())
    latest_hour_end = latest_gen_dt + timedelta(minutes=30)
    latest_hour_start = min(latest_two_gen_dts)
    current_hour_window = f"{latest_hour_start.strftime('%H:%M')}–{latest_hour_end.strftime('%H:%M')} UTC"

    for code, mw in sorted(avg_fuels_mw.items(), key=lambda kv: kv[1], reverse=True):
        if abs(mw) < 1.0 and code not in ("SOLAR", "WIND", "NUCLEAR", "CCGT"):
            continue
        display_name, category, is_clean = FUEL_META.get(code, (code, "Other", False))
        share = (max(0.0, mw) / pos_sum_mw * 100.0) if pos_sum_mw > 0 else 0.0
        fuel_mix_rows.append(
            {
                "updated_utc": fmt_tableau_dt(latest_gen_dt),
                "hour_window_utc": current_hour_window,
                "fuel_code": code,
                "fuel_name": display_name,
                "category": category,
                "is_clean": "Clean" if is_clean else "Fossil / Mixed",
                "generation_mw": round(mw, 1),
                "generation_gw": round(mw / 1000.0, 3),
                "share_pct": round(share, 2),
            }
        )

    # Filter farm_rows to rolling 24h and tag latest settled hour
    farm_rows_24h: list[dict[str, Any]] = []
    latest_hour_farms_set: set[str] = set()
    for row in farm_rows:
        st_dt = row.pop("_st_dt")
        if st_dt <= window_start_dt:
            continue
        is_latest = st_dt in latest_hour_curtail_dts
        if is_latest:
            latest_hour_farms_set.add(row["bm_unit"])
        row["is_latest_hour"] = "TRUE" if is_latest else "FALSE"
        farm_rows_24h.append(row)

    # Compute executive Current Hour KPIs (current_hour_kpis.csv)
    latest_ts = ts_rows[-1]
    wasted_curr_hr_mwh = sum(
        float(curtail_by_dt.get(dt, {}).get("wasted_wind_mwh", 0.0)) for dt in latest_hour_curtail_dts
    )
    wasted_curr_hr_other_mwh = sum(
        float(curtail_by_dt.get(dt, {}).get("wasted_other_clean_mwh", 0.0)) for dt in latest_hour_curtail_dts
    )
    wasted_curr_hr_gbp = sum(
        float(curtail_by_dt.get(dt, {}).get("wasted_wind_gbp", 0.0)) for dt in latest_hour_curtail_dts
    )
    wasted_curr_hr_paid_gbp = sum(
        float(curtail_by_dt.get(dt, {}).get("wasted_wind_paid_gbp", 0.0)) for dt in latest_hour_curtail_dts
    )
    wasted_24h_mwh = sum(float(r["wasted_wind_mwh"]) for r in ts_rows if r["wasted_wind_mwh"] != "")
    wasted_24h_gbp = sum(float(r["wasted_wind_gbp"]) for r in ts_rows if r["wasted_wind_gbp"] != "")
    wasted_24h_paid_gbp = sum(float(r["wasted_wind_paid_gbp"]) for r in ts_rows if r["wasted_wind_paid_gbp"] != "")
    homes_powered_24h = int(round((wasted_24h_mwh * 1000.0) / OFGEM_UK_HOME_KWH_PER_DAY))
    homes_powered_hr = int(round((wasted_curr_hr_mwh * 1000.0) / OFGEM_UK_HOME_KWH_PER_DAY))

    # Latest non-empty system price
    latest_price = ""
    for r in reversed(ts_rows):
        if r["system_price_gbp_mwh"] != "":
            latest_price = r["system_price_gbp_mwh"]
            break

    # Latest non-empty national carbon intensity
    latest_gb_inten = latest_ts["gb_intensity_g_kwh"]
    latest_gb_idx = latest_ts["gb_intensity_index"]
    if latest_gb_inten == "":
        for r in reversed(ts_rows):
            if r["gb_intensity_g_kwh"] != "":
                latest_gb_inten = r["gb_intensity_g_kwh"]
                latest_gb_idx = r["gb_intensity_index"]
                break

    kpi_row = {
        "updated_utc": fmt_tableau_dt(now_utc),
        "snapshot_hour_utc": now_utc.strftime("%Y-%m-%d %H:00:00"),
        "generation_hour_window_utc": current_hour_window,
        "curtailment_hour_window_utc": curtail_hour_label,
        "settlement_date": latest_ts["settlement_date"],
        "settlement_period": latest_ts["settlement_period"],
        "gb_carbon_intensity_g_kwh": latest_gb_inten,
        "gb_intensity_index": latest_gb_idx,
        "london_carbon_intensity_g_kwh": round(london_intensity, 1) if london_intensity is not None else "",
        "total_generation_gw": round(sum(avg_fuels_mw.values()) / 1000.0, 3),
        "wind_gw": round(max(0.0, avg_fuels_mw.get("WIND", 0.0)) / 1000.0, 3),
        "solar_gw": round(max(0.0, avg_fuels_mw.get("SOLAR", 0.0)) / 1000.0, 3),
        "nuclear_gw": round(max(0.0, avg_fuels_mw.get("NUCLEAR", 0.0)) / 1000.0, 3),
        "gas_gw": round(max(0.0, avg_fuels_mw.get("CCGT", 0.0) + avg_fuels_mw.get("OCGT", 0.0)) / 1000.0, 3),
        "imports_net_gw": round(sum(v for k, v in avg_fuels_mw.items() if k.startswith("INT")) / 1000.0, 3),
        "clean_share_pct": latest_ts["clean_share_pct"],
        "grid_frequency_hz": grid_freq_hz,
        "system_price_gbp_mwh": latest_price,
        "wasted_wind_current_hour_mwh": round(wasted_curr_hr_mwh, 2),
        "wasted_other_clean_current_hour_mwh": round(wasted_curr_hr_other_mwh, 2),
        "wasted_wind_current_hour_gbp": round(wasted_curr_hr_gbp, 2),
        "wasted_wind_current_hour_paid_gbp": round(wasted_curr_hr_paid_gbp, 2),
        "curtailed_wind_farms_current_hour": len(latest_hour_farms_set),
        "homes_could_power_current_hour": homes_powered_hr,
        "wasted_wind_24h_mwh": round(wasted_24h_mwh, 1),
        "wasted_wind_24h_gbp": round(wasted_24h_gbp, 2),
        "wasted_wind_24h_paid_gbp": round(wasted_24h_paid_gbp, 2),
        "homes_could_power_24h": homes_powered_24h,
    }

    # Write all 6 CSV files
    write_csv(DATA_DIR / "current_hour_kpis.csv", list(kpi_row.keys()), [kpi_row])
    write_csv(
        DATA_DIR / "fuel_mix_current.csv",
        [
            "updated_utc",
            "hour_window_utc",
            "fuel_code",
            "fuel_name",
            "category",
            "is_clean",
            "generation_mw",
            "generation_gw",
            "share_pct",
        ],
        fuel_mix_rows,
    )
    write_csv(DATA_DIR / "grid_timeseries_24h.csv", list(ts_rows[0].keys()), ts_rows)
    write_csv(
        DATA_DIR / "wasted_wind_farms.csv",
        [
            "timestamp_utc",
            "settlement_date",
            "settlement_period",
            "is_latest_hour",
            "bm_unit",
            "ng_bm_unit",
            "wind_farm_name",
            "capacity_mw",
            "curtailed_mwh",
            "constraint_cost_gbp",
            "avg_bid_price_gbp_mwh",
        ],
        farm_rows_24h,
    )
    write_csv(DATA_DIR / "regional_carbon_current.csv", list(regional_rows[0].keys()), regional_rows)
    history_count = append_rolling_history(kpi_row)

    print(
        f"[ok] Updated CSVs in {DATA_DIR}\n"
        f"     GB Grid: {kpi_row['gb_carbon_intensity_g_kwh']} g/kWh ({kpi_row['gb_intensity_index']}) | "
        f"London: {kpi_row['london_carbon_intensity_g_kwh']} g/kWh | Freq: {kpi_row['grid_frequency_hz']} Hz\n"
        f"     Fuel Mix ({current_hour_window}): {kpi_row['total_generation_gw']} GW total "
        f"(Wind {kpi_row['wind_gw']} GW, Nuclear {kpi_row['nuclear_gw']} GW, Gas {kpi_row['gas_gw']} GW, "
        f"Clean {kpi_row['clean_share_pct']}%)\n"
        f"     Wasted Wind ({curtail_hour_label}): {kpi_row['wasted_wind_current_hour_mwh']} MWh "
        f"(£{kpi_row['wasted_wind_current_hour_gbp']:,.2f}, {kpi_row['curtailed_wind_farms_current_hour']} farms) | "
        f"24h total: {kpi_row['wasted_wind_24h_mwh']:,.1f} MWh (£{kpi_row['wasted_wind_24h_gbp']:,.2f})\n"
        f"     Rows: ts={len(ts_rows)}, fuels={len(fuel_mix_rows)}, farms={len(farm_rows_24h)}, "
        f"regions={len(regional_rows)}, history={history_count}"
    )
    return kpi_row


if __name__ == "__main__":
    run_pipeline()
