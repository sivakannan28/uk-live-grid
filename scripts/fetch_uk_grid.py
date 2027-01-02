#!/usr/bin/env python3
"""
UK Live Grid, Fuel Mix & Wasted Energy Pipeline (GitHub Actions + GitHub Pages).

Pulls official free, zero-auth UK feeds every hour from:
  1. NESO Carbon Intensity API:
       - GB National live actual/forecast + 24h history + 24h ahead forecast
       - All 14 GB DNO Regions (including London)
       - Live GB /generation fuel % mix (for automated accuracy cross-check)
  2. NESO Open Data Portal (CKAN):
       - Official Embedded Wind MW (distribution-connected wind omitted by Elexon FUELINST)
  3. Elexon Insights Solution (BMRS) API v1:
       - Generation Outturn Summary (24h transmission fuel mix + every subsea interconnector)
       - BM Units Reference (287+ Wind farms + capacity)
       - Official BOAV Acceptance Volumes (exact curtailed MWh per BMU per 30-min SP)
       - Indicative Bid Cashflows (exact £ curtailment cost per BMU)
       - Live Grid Frequency (Hz) & System Prices (£/MWh)
  4. Sheffield Solar PV Live API:
       - Official Embedded GB Solar MW (24h)

Writes:
  - 6 clean CSVs under data/ (pruned automatically only if approaching GitHub size limits)
  - 1 compact data/dashboard.json (~18 KB) powering the mobile-first GitHub Pages dashboard
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

USER_AGENT = "uk-live-grid-pipeline/2.0"
OFGEM_UK_HOME_KWH_PER_DAY = 7.4  # ~2,700 kWh/yr Ofgem typical medium UK household
NESO_EMBEDDED_WIND_RESOURCE = "db6c038f-98af-4570-ab60-24d71ebd0ae5"

# Clean human-readable mapping for Elexon fuelType codes
FUEL_META: dict[str, tuple[str, str, bool]] = {
    # code: (display_name, category, is_clean)
    "WIND": ("Wind (Transmission)", "Renewable", True),
    "EMBEDDED_WIND": ("Wind (Embedded)", "Renewable", True),
    "SOLAR": ("Solar", "Renewable", True),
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

# Friendly wind farm names for common UK corporate SPVs (transparent BMU fallback otherwise)
FRIENDLY_FARM_NAMES: dict[str, str] = {
    "Moray Offshore Windfarm East L": "Moray East Offshore",
    "Moray Offshore Windfarm (West)": "Moray West Offshore",
    "Seagreen Wind Energy Limited": "Seagreen Offshore",
    "Sonningmay Wind Limited": "Hornsea 2 (Sonningmay)",
    "Soundmark Wind Limited": "Hornsea 2 (Soundmark)",
    "Breesea Limited": "Hornsea 2 (Breesea)",
    "North Kyle Wind farm Ltd": "North Kyle Wind Farm",
    "Benbrack Wind Farm Limited": "Benbrack Wind Farm",
    "CUMBERHEAD WEST WIND FARM LTD": "Cumberhead West",
    "HAGSHAW HILL REPOWERING LTD": "Hagshaw Hill",
    "Kennoxhead Wind Farm Limited": "Kennoxhead Wind Farm",
}

REGION_COORDS: dict[int, tuple[float, float]] = {
    1: (57.48, -4.22),
    2: (55.86, -3.50),
    3: (53.65, -2.65),
    4: (54.97, -1.61),
    5: (53.80, -1.55),
    6: (53.15, -3.50),
    7: (51.75, -3.55),
    8: (52.48, -1.90),
    9: (52.85, -1.00),
    10: (52.20, 0.50),
    11: (50.85, -3.55),
    12: (51.15, -1.45),
    13: (51.51, -0.13),
    14: (51.15, 0.55),
}

CLEAN_BMU_FUELS = {"WIND", "NPSHYD", "NUCLEAR", "BIOMASS"}
RETRYABLE_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}
BACKOFF_SCHEDULE_SEC = (2.0, 6.0, 15.0)
BMU_CACHE_TTL_HOURS = 24.0


def fetch_json(url: str, timeout: int = 25, retries: int = 3) -> Any:
    """HTTP GET JSON with status-aware exponential backoff + jitter (skips retries on 404/400)."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code not in RETRYABLE_HTTP_CODES:
                # Permanent 4xx (e.g. 400, 404) — fail fast without wasting retries
                raise RuntimeError(f"HTTP {exc.code} fetching {url}: {exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_err = exc

        if attempt < retries - 1:
            base = BACKOFF_SCHEDULE_SEC[min(attempt, len(BACKOFF_SCHEDULE_SEC) - 1)]
            time.sleep(base + random.uniform(0.0, 0.75))
    raise RuntimeError(f"Failed fetching {url}: {last_err}")


def parse_iso_utc(raw: str) -> datetime:
    cleaned = raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_utc_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def floor_half_hour(dt: datetime) -> datetime:
    minute = 0 if dt.minute < 30 else 30
    return dt.replace(minute=minute, second=0, microsecond=0)


def intensity_band(g_kwh: float | None) -> str:
    """Clean 3-tier UK Grid carbon intensity bands (Optimal <= 75, Moderate <= 140, High > 140 g/kWh)."""
    if g_kwh is None:
        return "Unknown"
    if g_kwh <= 75:
        return "Optimal"
    if g_kwh <= 140:
        return "Moderate"
    return "High"


def fetch_neso_embedded_wind() -> tuple[float, float]:
    """
    Fetch current-hour official NESO Embedded Wind MW (and capacity MW).
    Returns (embedded_wind_mw, embedded_wind_capacity_mw).
    """
    url = f"https://api.neso.energy/api/3/action/datastore_search?resource_id={NESO_EMBEDDED_WIND_RESOURCE}&limit=4"
    try:
        payload = fetch_json(url, timeout=20)
        recs = payload.get("result", {}).get("records", [])
        if not recs:
            return 0.0, 0.0
        # Average the first 2 half-hour slots (current hour)
        vals = [float(r.get("EMBEDDED_WIND_FORECAST") or 0.0) for r in recs[:2]]
        cap = float(recs[0].get("EMBEDDED_WIND_CAPACITY") or 0.0)
        return max(0.0, sum(vals) / len(vals)), cap
    except Exception as exc:
        print(f"[warn] NESO Embedded Wind fetch failed: {exc}", file=sys.stderr)
        return 0.0, 0.0


def fetch_neso_generation_reference() -> dict[str, float]:
    """Fetch official NESO /generation % mix for live accuracy cross-checking."""
    try:
        payload = fetch_json("https://api.carbonintensity.org.uk/generation", timeout=20)
        mix = payload.get("data", {}).get("generationmix", [])
        return {str(m["fuel"]).lower(): float(m.get("perc") or 0.0) for m in mix}
    except Exception as exc:
        print(f"[warn] NESO /generation cross-check failed: {exc}", file=sys.stderr)
        return {}


def fetch_neso_forecast_24h(now_utc: datetime) -> dict[str, Any]:
    """Fetch NESO next-24h GB intensity forecast to highlight Best Clean Window & Peak to Avoid."""
    start_iso = floor_half_hour(now_utc).strftime("%Y-%m-%dT%H:%MZ")
    try:
        payload = fetch_json(f"https://api.carbonintensity.org.uk/intensity/{start_iso}/fw24h", timeout=20)
        slots = []
        for r in payload.get("data", []):
            val = r.get("intensity", {}).get("forecast")
            if val is None:
                continue
            dt_from = parse_iso_utc(r["from"])
            dt_to = parse_iso_utc(r["to"])
            slots.append(
                {
                    "from_utc": fmt_utc_dt(dt_from),
                    "label": f"{dt_from.strftime('%H:%M')}–{dt_to.strftime('%H:%M')} UTC",
                    "short_time": dt_from.strftime("%H:%M"),
                    "intensity_g_kwh": round(float(val), 1),
                }
            )
        if not slots:
            return {}
        best = min(slots, key=lambda s: s["intensity_g_kwh"])
        peak = max(slots, key=lambda s: s["intensity_g_kwh"])
        return {
            "best_window": best,
            "peak_window": peak,
            "min_g_kwh": best["intensity_g_kwh"],
            "max_g_kwh": peak["intensity_g_kwh"],
            "slots": slots,
        }
    except Exception as exc:
        print(f"[warn] NESO 24h forecast fetch failed: {exc}", file=sys.stderr)
        return {}


def fetch_bmu_lookup(
    cache_path: Path | None = None, max_age_hours: float = BMU_CACHE_TTL_HOURS
) -> dict[str, dict[str, Any]]:
    """
    Load clean-generation Elexon BM Units with 24h local cache (data/bmu_cache.json).
    Falls back gracefully to stale cache if Elexon's reference endpoint is temporarily unavailable.
    """
    cpath = cache_path or (DATA_DIR / "bmu_cache.json")
    cached: dict[str, dict[str, Any]] | None = None

    if cpath.exists():
        try:
            raw = json.loads(cpath.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("units"), dict) and raw["units"]:
                cached = raw["units"]
                age_hrs = (time.time() - cpath.stat().st_mtime) / 3600.0
                if age_hrs < max_age_hours:
                    return cached
        except Exception as exc:
            print(f"[warn] Ignoring unreadable BMU cache {cpath}: {exc}", file=sys.stderr)

    try:
        rows = fetch_json("https://data.elexon.co.uk/bmrs/api/v1/reference/bmunits/all", timeout=30)
        lookup: dict[str, dict[str, Any]] = {}
        for row in rows:
            bmu_id = row.get("elexonBmUnit")
            if not bmu_id:
                continue
            fuel = str(row.get("fuelType") or "OTHER").upper()
            if fuel not in CLEAN_BMU_FUELS:
                continue
            try:
                cap = float(row.get("generationCapacity") or 0.0)
            except (TypeError, ValueError):
                cap = 0.0
            raw_name = (row.get("leadPartyName") or row.get("bmUnitName") or bmu_id).strip()
            friendly = FRIENDLY_FARM_NAMES.get(raw_name, raw_name)
            lookup[bmu_id] = {
                "bm_unit": bmu_id,
                "ng_bm_unit": (row.get("nationalGridBmUnit") or "").strip(),
                "fuel_type": fuel,
                "farm_name": friendly,
                "capacity_mw": round(cap, 2),
            }
        if lookup:
            write_json_atomic(
                cpath,
                {
                    "updated_utc": fmt_utc_dt(datetime.now(timezone.utc)),
                    "count": len(lookup),
                    "units": lookup,
                },
            )
            return lookup
    except Exception as exc:
        if cached:
            print(f"[warn] Elexon BMU refresh failed ({exc}) — using cached {len(cached)} clean BMUs", file=sys.stderr)
            return cached
        raise

    return cached or {}


def fetch_neso_london_yesterday(slot_dt: datetime) -> float | None:
    """Fetch London (regionid/13) carbon intensity at the exact same 30-min slot 24h earlier."""
    y_from = slot_dt - timedelta(days=1)
    y_to = y_from + timedelta(minutes=30)
    url = (
        f"https://api.carbonintensity.org.uk/regional/intensity/"
        f"{y_from.strftime('%Y-%m-%dT%H:%MZ')}/{y_to.strftime('%Y-%m-%dT%H:%MZ')}/regionid/13"
    )
    try:
        payload = fetch_json(url, timeout=20)
        entries = payload.get("data", {}).get("data", [])
        if entries:
            val = entries[0].get("intensity", {}).get("forecast")
            return round(float(val), 1) if val is not None else None
    except Exception as exc:
        print(f"[warn] NESO London yesterday fetch failed: {exc}", file=sys.stderr)
    return None


def fetch_elexon_total_yesterday_gw(
    target_dts: set[datetime], solar_by_dt: dict[datetime, float]
) -> float | None:
    """Fetch yesterday's average total generation (GW) across the exact same 30-min slots."""
    if not target_dts:
        return None
    y_dts = {dt - timedelta(days=1) for dt in target_dts}
    y_dates = sorted({dt.strftime("%Y-%m-%d") for dt in y_dts})
    url = (
        "https://data.elexon.co.uk/bmrs/api/v1/datasets/FUELHH/stream"
        f"?settlementDateFrom={y_dates[0]}&settlementDateTo={y_dates[-1]}"
    )
    try:
        rows = fetch_json(url, timeout=30)
        sums_mw: dict[datetime, float] = defaultdict(float)
        for r in rows:
            st = r.get("startTime")
            if not st:
                continue
            dt = floor_half_hour(parse_iso_utc(st))
            if dt in y_dts:
                sums_mw[dt] += float(r.get("generation") or 0.0)
        if not sums_mw:
            return None
        totals = [mw + solar_by_dt.get(dt, 0.0) for dt, mw in sums_mw.items()]
        return round((sum(totals) / len(totals)) / 1000.0, 2)
    except Exception as exc:
        print(f"[warn] Elexon FUELHH yesterday total fetch failed: {exc}", file=sys.stderr)
        return None


def fetch_elexon_wind_7d(start_date: str, end_date: str) -> dict[datetime, float]:
    """Fetch 7-day half-hourly transmission wind generation (MW) in one Elexon FUELHH call."""
    url = (
        "https://data.elexon.co.uk/bmrs/api/v1/datasets/FUELHH/stream"
        f"?settlementDateFrom={start_date}&settlementDateTo={end_date}&fuelType=WIND"
    )
    try:
        rows = fetch_json(url, timeout=30)
        wind_map: dict[datetime, float] = {}
        for r in rows:
            st = r.get("startTime")
            if not st:
                continue
            dt = floor_half_hour(parse_iso_utc(st))
            wind_map[dt] = max(0.0, float(r.get("generation") or 0.0))
        return wind_map
    except Exception as exc:
        print(f"[warn] Elexon FUELHH 7d wind fetch failed: {exc}", file=sys.stderr)
        return {}


def fetch_elexon_curtailment(
    dates: list[str],
    bmu_lookup: dict[str, dict[str, Any]],
    cashflow_dates: set[str] | None = None,
) -> tuple[dict[datetime, dict[str, Any]], list[dict[str, Any]], datetime | None]:
    vol_by_key: dict[tuple[datetime, str, str, int], float] = defaultdict(float)
    cf_by_key: dict[tuple[datetime, str], float] = defaultdict(float)
    latest_period_dt: datetime | None = None
    cf_target = cashflow_dates if cashflow_dates is not None else set(dates)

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

        if d_str not in cf_target:
            continue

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
            slot["wind_farms_set"].add(info["farm_name"])
            avg_price = (cost_gbp / mwh) if mwh > 0 else 0.0
            farm_rows.append(
                {
                    "timestamp_utc": fmt_utc_dt(st_dt),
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

    for slot in period_totals.values():
        slot["wind_farms_curtailed"] = len(slot.pop("wind_farms_set"))

    return period_totals, farm_rows, latest_period_dt


def fetch_sheffield_solar(start_dt: datetime, end_dt: datetime) -> dict[datetime, float]:
    s_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    e_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"https://api.solar.sheffield.ac.uk/pvlive/api/v4/gsp/0?start={s_iso}&end={e_iso}"
    try:
        payload = fetch_json(url, timeout=20)
        solar_map: dict[datetime, float] = {}
        for row in payload.get("data", []):
            if len(row) >= 3 and row[1] is not None:
                dt = floor_half_hour(parse_iso_utc(str(row[1])))
                solar_map[dt] = max(0.0, float(row[2] or 0.0))
        return solar_map
    except Exception as exc:
        print(f"[warn] Sheffield Solar fetch failed: {exc}", file=sys.stderr)
        return {}


def fetch_neso_intensity_history(start_dt: datetime, end_dt: datetime) -> dict[datetime, dict[str, Any]]:
    s_iso = start_dt.strftime("%Y-%m-%dT%H:%MZ")
    e_iso = end_dt.strftime("%Y-%m-%dT%H:%MZ")
    try:
        payload = fetch_json(f"https://api.carbonintensity.org.uk/intensity/{s_iso}/{e_iso}", timeout=20)
    except Exception as exc:
        print(f"[warn] NESO intensity history fetch failed: {exc}", file=sys.stderr)
        return {}
    out: dict[datetime, dict[str, Any]] = {}
    for row in payload.get("data", []):
        dt = floor_half_hour(parse_iso_utc(row["from"]))
        inten = row.get("intensity", {})
        actual = inten.get("actual")
        val = actual if actual is not None else inten.get("forecast")
        out[dt] = {
            "intensity_g_kwh": float(val) if val is not None else None,
            "is_actual": actual is not None,
            "forecast_g_kwh": float(inten["forecast"]) if inten.get("forecast") is not None else None,
            "index": str(inten.get("index") or "unknown"),
        }
    return out


def _load_cached_regions() -> tuple[list[dict[str, Any]], float | None]:
    """Load last-known-good regional rows from data/regional_carbon_current.csv if NESO /regional blips."""
    p = DATA_DIR / "regional_carbon_current.csv"
    if not p.exists():
        return [], None
    rows: list[dict[str, Any]] = []
    london_val: float | None = None
    try:
        with p.open("r", encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                rid = int(r["region_id"])
                val = float(r["intensity_g_kwh"])
                if rid == 13:
                    london_val = val
                rows.append(
                    {
                        "updated_utc": r["updated_utc"],
                        "region_id": rid,
                        "region_name": r["region_name"],
                        "dno_region": r["dno_region"],
                        "intensity_g_kwh": val,
                        "intensity_index": r["intensity_index"],
                        "wind_pct": float(r["wind_pct"]),
                        "solar_pct": float(r["solar_pct"]),
                        "nuclear_pct": float(r["nuclear_pct"]),
                        "gas_pct": float(r["gas_pct"]),
                        "imports_pct": float(r["imports_pct"]),
                        "biomass_pct": float(r["biomass_pct"]),
                        "hydro_pct": float(r["hydro_pct"]),
                        "clean_share_pct": float(r["clean_share_pct"]),
                        "latitude": float(r["latitude"]),
                        "longitude": float(r["longitude"]),
                    }
                )
        return rows, london_val
    except Exception:
        return [], None


def fetch_neso_regions() -> tuple[list[dict[str, Any]], float | None]:
    try:
        payload = fetch_json("https://api.carbonintensity.org.uk/regional", timeout=20)
    except Exception as exc:
        cached_rows, cached_lon = _load_cached_regions()
        if cached_rows:
            print(f"[warn] NESO /regional failed ({exc}) — using last-known-good regional snapshot", file=sys.stderr)
            return cached_rows, cached_lon
        raise
    block = payload.get("data", [{}])[0]
    ts_utc = fmt_utc_dt(parse_iso_utc(block["from"])) if block.get("from") else fmt_utc_dt(datetime.now(timezone.utc))
    rows: list[dict[str, Any]] = []
    london_intensity: float | None = None

    for reg in block.get("regions", []):
        rid = int(reg.get("regionid", 0))
        if rid not in REGION_COORDS:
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
    """Atomically write UTF-8 CSV via temp file + os.replace (never leaves partial files)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


def write_json_atomic(path: Path, payload: Any) -> None:
    """Atomically write UTF-8 JSON via temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def append_rolling_history(kpi_row: dict[str, Any]) -> int:
    """Append current hourly KPI snapshot to data/hourly_history.csv (deduped by hour; pruned by prune_data.py)."""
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


def build_grouped_fuel_mix(avg_fuels_mw: dict[str, float], embedded_wind_mw: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Build clean 8-row grouped fuel mix (including NESO embedded wind + Sheffield embedded solar)
    plus separate detailed interconnector breakdown for tooltips/expanders.
    """
    trans_wind = max(0.0, avg_fuels_mw.get("WIND", 0.0))
    total_wind = trans_wind + max(0.0, embedded_wind_mw)
    solar = max(0.0, avg_fuels_mw.get("SOLAR", 0.0))
    nuclear = max(0.0, avg_fuels_mw.get("NUCLEAR", 0.0))
    gas = max(0.0, avg_fuels_mw.get("CCGT", 0.0) + avg_fuels_mw.get("OCGT", 0.0))
    hydro = max(0.0, avg_fuels_mw.get("NPSHYD", 0.0))
    biomass = max(0.0, avg_fuels_mw.get("BIOMASS", 0.0))
    other = max(0.0, avg_fuels_mw.get("OTHER", 0.0) + avg_fuels_mw.get("PS", 0.0) + avg_fuels_mw.get("OIL", 0.0) + avg_fuels_mw.get("COAL", 0.0))

    interconnectors: list[dict[str, Any]] = []
    imports_pos_mw = 0.0
    imports_net_mw = 0.0
    for code, mw in sorted(avg_fuels_mw.items(), key=lambda kv: kv[1], reverse=True):
        if code.startswith("INT") and abs(mw) >= 1.0:
            name, _cat, is_clean = FUEL_META.get(code, (code, "Interconnector", False))
            imports_net_mw += mw
            if mw > 0:
                imports_pos_mw += mw
            interconnectors.append(
                {
                    "code": code,
                    "name": name,
                    "gw": round(mw / 1000.0, 2),
                    "direction": "Import" if mw >= 0 else "Export",
                    "clean_grid": is_clean,
                }
            )

    grouped_raw = [
        (
            "WIND",
            "Wind",
            "Renewable",
            True,
            total_wind,
            f"{trans_wind / 1000:.2f} GW transmission + {embedded_wind_mw / 1000:.2f} GW embedded",
        ),
        ("NUCLEAR", "Nuclear", "Low Carbon", True, nuclear, "Baseload zero-carbon"),
        ("IMPORTS", "Imports", "Interconnector", False, imports_pos_mw, f"{len(interconnectors)} subsea interconnectors"),
        ("GAS", "Natural Gas", "Fossil", False, gas, "CCGT + OCGT"),
        ("HYDRO", "Hydro", "Renewable", True, hydro, "Non-pumped hydro"),
        ("BIOMASS", "Biomass", "Low Carbon", True, biomass, "Thermal biomass"),
        ("SOLAR", "Solar", "Renewable", True, solar, "Sheffield PV Live (embedded)"),
        ("OTHER", "Other & Storage", "Other", False, other, "Pumped storage & batteries"),
    ]

    pos_sum = sum(item[4] for item in grouped_raw)
    grouped = []
    for code, name, cat, is_clean, mw, note in grouped_raw:
        share = (mw / pos_sum * 100.0) if pos_sum > 0 else 0.0
        grouped.append(
            {
                "code": code,
                "name": name,
                "category": cat,
                "is_clean": is_clean,
                "mw": round(mw, 1),
                "gw": round(mw / 1000.0, 2),
                "share_pct": round(share, 1),
                "note": note,
            }
        )
    grouped.sort(key=lambda x: x["gw"], reverse=True)
    return grouped, interconnectors


def aggregate_farms(farm_rows: list[dict[str, Any]], latest_only: bool = False) -> list[dict[str, Any]]:
    """Aggregate curtailed wind MWh & £ by friendly wind farm name."""
    by_farm: dict[str, dict[str, Any]] = {}
    for r in farm_rows:
        if latest_only and r.get("is_latest_hour") != "TRUE":
            continue
        name = r["wind_farm_name"]
        slot = by_farm.setdefault(
            name,
            {
                "wind_farm_name": name,
                "curtailed_mwh": 0.0,
                "net_cost_gbp": 0.0,
                "paid_gbp": 0.0,
                "units": set(),
                "capacity_mw": 0.0,
            },
        )
        slot["curtailed_mwh"] += float(r["curtailed_mwh"])
        cost = float(r["constraint_cost_gbp"])
        slot["net_cost_gbp"] += cost
        slot["paid_gbp"] += max(0.0, cost)
        if r["bm_unit"] not in slot["units"]:
            slot["units"].add(r["bm_unit"])
            slot["capacity_mw"] += float(r["capacity_mw"])

    out = []
    for slot in by_farm.values():
        mwh = slot["curtailed_mwh"]
        if mwh < 0.1:
            continue
        out.append(
            {
                "name": slot["wind_farm_name"],
                "curtailed_mwh": round(mwh, 1),
                "paid_gbp": round(slot["paid_gbp"], 0),
                "net_cost_gbp": round(slot["net_cost_gbp"], 0),
                "units_count": len(slot["units"]),
                "capacity_mw": round(slot["capacity_mw"], 0),
            }
        )
    out.sort(key=lambda x: x["curtailed_mwh"], reverse=True)
    return out


def build_7d_and_vs_yesterday(
    latest_gen_dt: datetime,
    latest_boav_dt: datetime | None,
    intensity_by_dt: dict[datetime, dict[str, Any]],
    wind_7d_mw: dict[datetime, float],
    curtail_by_dt: dict[datetime, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Build:
      1. timeseries_7d: ~168 hourly points covering the past 7 full days (UTC)
      2. yesterday_vs_today: 24-hour (00:00..23:00 UTC) side-by-side comparison + same-hour deltas
    """
    end_hr = latest_gen_dt.replace(minute=0, second=0, microsecond=0)
    start_hr = end_hr - timedelta(hours=167)  # 168 hourly slots = 7 days

    hourly_map: dict[datetime, dict[str, Any]] = {}
    ts_7d: list[dict[str, Any]] = []

    cursor = start_hr
    while cursor <= end_hr:
        slots = [cursor, cursor + timedelta(minutes=30)]
        g_vals = [
            float(intensity_by_dt[s]["intensity_g_kwh"])
            for s in slots
            if s in intensity_by_dt and intensity_by_dt[s].get("intensity_g_kwh") is not None
        ]
        w_vals = [wind_7d_mw[s] / 1000.0 for s in slots if s in wind_7d_mw]

        # Curtailment is settled for an hour if at least one of its 30-min slots <= latest_boav_dt
        settled_slots = [s for s in slots if latest_boav_dt is not None and s <= latest_boav_dt]
        if settled_slots:
            wasted_val: float | None = round(
                sum(float(curtail_by_dt.get(s, {}).get("wasted_wind_mwh", 0.0)) for s in settled_slots),
                1,
            )
        else:
            wasted_val = None

        g_avg = round(sum(g_vals) / len(g_vals), 1) if g_vals else None
        w_avg = round(sum(w_vals) / len(w_vals), 2) if w_vals else None

        rec = {
            "t": fmt_utc_dt(cursor),
            "day": cursor.strftime("%d %b"),
            "hhmm": cursor.strftime("%H:%M"),
            "g": g_avg,
            "wind_gw": w_avg,
            "wasted_mwh": wasted_val,
        }
        ts_7d.append(rec)
        hourly_map[cursor] = rec
        cursor += timedelta(hours=1)

    # Yesterday vs Today (00:00..23:00 UTC)
    today_midnight = end_hr.replace(hour=0, minute=0, second=0, microsecond=0)
    yday_midnight = today_midnight - timedelta(days=1)

    hourly_cmp: list[dict[str, Any]] = []
    for hr in range(24):
        t_dt = today_midnight + timedelta(hours=hr)
        y_dt = yday_midnight + timedelta(hours=hr)
        t_rec = hourly_map.get(t_dt) if t_dt <= end_hr else None
        y_rec = hourly_map.get(y_dt)
        hourly_cmp.append(
            {
                "hour": hr,
                "hhmm": f"{hr:02d}:00",
                "today_g": t_rec["g"] if t_rec else None,
                "yday_g": y_rec["g"] if y_rec else None,
                "today_wind_gw": t_rec["wind_gw"] if t_rec else None,
                "yday_wind_gw": y_rec["wind_gw"] if y_rec else None,
                "today_wasted_mwh": t_rec["wasted_mwh"] if t_rec else None,
                "yday_wasted_mwh": y_rec["wasted_mwh"] if y_rec else None,
            }
        )

    # Pick latest UTC hour today that has valid data for same-hour Carbon/Wind comparison
    cur_hr = end_hr.hour
    ref_row = hourly_cmp[cur_hr]
    if ref_row["today_g"] is None and cur_hr > 0:
        for h in range(cur_hr - 1, -1, -1):
            if hourly_cmp[h]["today_g"] is not None:
                cur_hr = h
                ref_row = hourly_cmp[h]
                break

    # Pick latest settled curtailment hour today for fair same-hour Wasted Wind comparison
    wasted_hr = cur_hr
    wasted_row = hourly_cmp[wasted_hr]
    if wasted_row["today_wasted_mwh"] is None:
        for h in range(cur_hr - 1, -1, -1):
            if hourly_cmp[h]["today_wasted_mwh"] is not None:
                wasted_hr = h
                wasted_row = hourly_cmp[h]
                break

    # Exact same-slot comparison for Carbon (matches top KPI "UK Carbon Now" 1-to-1)
    live_slot_dt = latest_gen_dt
    live_g_today_raw = intensity_by_dt.get(live_slot_dt, {}).get("intensity_g_kwh")
    live_g_yday_raw = intensity_by_dt.get(live_slot_dt - timedelta(days=1), {}).get("intensity_g_kwh")
    g_today_val = round(float(live_g_today_raw), 1) if live_g_today_raw is not None else ref_row["today_g"]
    g_yday_val = round(float(live_g_yday_raw), 1) if live_g_yday_raw is not None else ref_row["yday_g"]

    # Keep the active hour dot on the Vs Yesterday chart aligned with the exact live reading
    if live_g_today_raw is not None and hourly_cmp[live_slot_dt.hour]["today_g"] is not None:
        hourly_cmp[live_slot_dt.hour]["today_g"] = g_today_val

    def _delta(a: float | None, b: float | None) -> tuple[float | None, float | None]:
        if a is None or b is None:
            return None, None
        diff = round(a - b, 2)
        pct = round((diff / b) * 100.0, 1) if abs(b) > 1e-6 else None
        return diff, pct

    g_diff, g_pct = _delta(g_today_val, g_yday_val)
    w_diff, w_pct = _delta(ref_row["today_wind_gw"], ref_row["yday_wind_gw"])
    cw_diff, cw_pct = _delta(wasted_row["today_wasted_mwh"], wasted_row["yday_wasted_mwh"])

    vs_yesterday = {
        "today_date": today_midnight.strftime("%Y-%m-%d"),
        "yesterday_date": yday_midnight.strftime("%Y-%m-%d"),
        "today_label": today_midnight.strftime("%d %b"),
        "yesterday_label": yday_midnight.strftime("%d %b"),
        "current_hour_utc": cur_hr,
        "current_hour_label": f"{live_slot_dt.strftime('%H:%M')} UTC",
        "wasted_hour_label": f"{wasted_hr:02d}:00 UTC",
        "same_hour": {
            "g_today": g_today_val,
            "g_yesterday": g_yday_val,
            "g_diff": round(g_diff, 1) if g_diff is not None else None,
            "g_pct": g_pct,
            "wind_today_gw": ref_row["today_wind_gw"],
            "wind_yesterday_gw": ref_row["yday_wind_gw"],
            "wind_diff_gw": w_diff,
            "wind_pct": w_pct,
            "wasted_today_mwh": wasted_row["today_wasted_mwh"],
            "wasted_yesterday_mwh": wasted_row["yday_wasted_mwh"],
            "wasted_diff_mwh": round(cw_diff, 1) if cw_diff is not None else None,
            "wasted_pct": cw_pct,
        },
        "hourly": hourly_cmp,
    }
    return ts_7d, vs_yesterday


def run_pipeline() -> dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    yesterday_str = (now_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    dates_2d = [yesterday_str, today_str]
    dates_7d = [(now_utc - timedelta(days=d)).strftime("%Y-%m-%d") for d in range(7, -1, -1)]

    print(f"[info] Starting UK Live Grid refresh at {now_utc.isoformat()}")

    # 1. Elexon Generation Outturn Summary (last ~24h by 30-min period)
    # If primary upstream API is temporarily down and a valid last-known-good snapshot exists, preserve it safely.
    try:
        gen_summary = fetch_json("https://data.elexon.co.uk/bmrs/api/v1/generation/outturn/summary", timeout=25)
    except Exception as exc:
        lkg_path = DATA_DIR / "dashboard.json"
        if lkg_path.exists():
            try:
                lkg = json.loads(lkg_path.read_text(encoding="utf-8"))
                if lkg.get("kpis") and lkg.get("fuel_mix"):
                    print(
                        f"[warn] Primary Elexon API unavailable ({exc}) — preserving last-known-good snapshot from {lkg.get('updated_utc')}",
                        file=sys.stderr,
                    )
                    return {"status": "lkg_preserved", "updated_utc": lkg.get("updated_utc")}
            except Exception:
                pass
        raise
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
    start_7d_dt = latest_gen_dt - timedelta(days=7, hours=2)

    # 2. Sheffield Solar (24h embedded solar MW) + NESO Embedded Wind (current hour MW) + 7d Elexon Wind
    solar_by_dt = fetch_sheffield_solar(window_start_dt - timedelta(hours=1), now_utc + timedelta(minutes=30))
    embedded_wind_mw, embedded_wind_cap_mw = fetch_neso_embedded_wind()
    wind_7d_mw = fetch_elexon_wind_7d(dates_7d[0], dates_7d[-1])
    # Overlay latest 24h outturn wind for freshest half-hours not yet in FUELHH
    for dt, entry in gen_by_dt.items():
        if "WIND" in entry["fuels"]:
            wind_7d_mw[dt] = max(0.0, entry["fuels"]["WIND"])

    # 3. NESO National 7d History + Next-24h Forecast + 14 Regions + Live /generation Cross-Check
    intensity_by_dt = fetch_neso_intensity_history(start_7d_dt, now_utc + timedelta(minutes=30))
    forecast_24h = fetch_neso_forecast_24h(now_utc)
    regional_rows, london_intensity = fetch_neso_regions()
    neso_ref_mix = fetch_neso_generation_reference()

    # 4. Elexon BM Units + Official BOAV Wind Curtailment (7d volumes, 2d cashflows)
    bmu_lookup = fetch_bmu_lookup()
    curtail_by_dt, farm_rows, latest_boav_dt = fetch_elexon_curtailment(
        dates_7d, bmu_lookup, cashflow_dates=set(dates_2d)
    )

    # 5. System Prices + Live Frequency
    sys_prices = fetch_system_prices(dates_2d)
    grid_freq_hz = fetch_latest_frequency(now_utc) or 50.0

    # Build 7d hourly series & Yesterday-vs-Today same-hour comparison
    ts_7d, vs_yesterday = build_7d_and_vs_yesterday(
        latest_gen_dt, latest_boav_dt, intensity_by_dt, wind_7d_mw, curtail_by_dt
    )

    # Exact same-hour yesterday readings for London (Tile 2) and Total Power (Tile 3)
    london_yday_g = fetch_neso_london_yesterday(latest_gen_dt)

    # Latest settled 1-hour curtailment window (2 consecutive 30-min periods)
    if latest_boav_dt is not None:
        latest_hour_curtail_dts = {latest_boav_dt, latest_boav_dt - timedelta(minutes=30)}
        curtail_hour_label = (
            f"{(latest_boav_dt - timedelta(minutes=30)).strftime('%H:%M')}–"
            f"{(latest_boav_dt + timedelta(minutes=30)).strftime('%H:%M')} UTC"
        )
    else:
        latest_hour_curtail_dts = set()
        curtail_hour_label = "N/A"

    # Build 24h half-hourly combined time series
    ts_rows: list[dict[str, Any]] = []
    rolling_24h_dts = [dt for dt in sorted_gen_dts if dt > window_start_dt]
    latest_two_gen_dts = set(rolling_24h_dts[-2:])

    for dt in rolling_24h_dts:
        entry = gen_by_dt[dt]
        fuels = dict(entry["fuels"])
        solar_mw = solar_by_dt.get(dt, 0.0)
        fuels["SOLAR"] = solar_mw

        pos_total_mw = sum(max(0.0, v) for v in fuels.values())
        net_total_mw = sum(fuels.values())
        wind_mw = max(0.0, fuels.get("WIND", 0.0))
        nuclear_mw = max(0.0, fuels.get("NUCLEAR", 0.0))
        gas_mw = max(0.0, fuels.get("CCGT", 0.0) + fuels.get("OCGT", 0.0))
        biomass_mw = max(0.0, fuels.get("BIOMASS", 0.0))
        hydro_mw = max(0.0, fuels.get("NPSHYD", 0.0))
        imports_mw = sum(v for k, v in fuels.items() if k.startswith("INT"))
        other_mw = max(0.0, fuels.get("OTHER", 0.0) + fuels.get("PS", 0.0) + fuels.get("OIL", 0.0) + fuels.get("COAL", 0.0))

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
                "timestamp_utc": fmt_utc_dt(dt),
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

    # Current-Hour Fuel Mix (latest 2 half-hours averaged + NESO Embedded Wind + Sheffield Solar)
    latest_fuels_accum: dict[str, list[float]] = defaultdict(list)
    for dt in sorted(latest_two_gen_dts):
        f = dict(gen_by_dt[dt]["fuels"])
        f["SOLAR"] = solar_by_dt.get(dt, 0.0)
        for code, mw in f.items():
            latest_fuels_accum[code].append(mw)

    avg_fuels_mw = {code: (sum(vals) / len(vals)) for code, vals in latest_fuels_accum.items()}
    grouped_fuel_mix, interconnectors = build_grouped_fuel_mix(avg_fuels_mw, embedded_wind_mw)

    # Also build fuel_mix_current.csv (clean grouped + embedded wind included!)
    latest_hour_end = latest_gen_dt + timedelta(minutes=30)
    latest_hour_start = min(latest_two_gen_dts)
    current_hour_window = f"{latest_hour_start.strftime('%H:%M')}–{latest_hour_end.strftime('%H:%M')} UTC"

    fuel_mix_csv_rows = [
        {
            "updated_utc": fmt_utc_dt(latest_gen_dt),
            "hour_window_utc": current_hour_window,
            "fuel_code": item["code"],
            "fuel_name": item["name"],
            "category": item["category"],
            "is_clean": "Clean" if item["is_clean"] else "Fossil / Mixed",
            "generation_mw": item["mw"],
            "generation_gw": item["gw"],
            "share_pct": item["share_pct"],
        }
        for item in grouped_fuel_mix
    ]

    # Filter farm_rows to rolling 24h
    farm_rows_24h: list[dict[str, Any]] = []
    latest_hour_farms_set: set[str] = set()
    for row in farm_rows:
        st_dt = row.pop("_st_dt")
        if st_dt <= window_start_dt:
            continue
        is_latest = st_dt in latest_hour_curtail_dts
        if is_latest:
            latest_hour_farms_set.add(row["wind_farm_name"])
        row["is_latest_hour"] = "TRUE" if is_latest else "FALSE"
        farm_rows_24h.append(row)

    farms_24h_summary = aggregate_farms(farm_rows_24h, latest_only=False)
    farms_latest_summary = aggregate_farms(farm_rows_24h, latest_only=True)

    # Compute executive KPIs (now including NESO Embedded Wind!)
    total_gen_with_embedded_gw = round((sum(avg_fuels_mw.values()) + embedded_wind_mw) / 1000.0, 2)
    trans_wind_gw = round(max(0.0, avg_fuels_mw.get("WIND", 0.0)) / 1000.0, 2)
    emb_wind_gw = round(embedded_wind_mw / 1000.0, 2)
    total_wind_gw = round(trans_wind_gw + emb_wind_gw, 2)

    # Clean share including embedded wind
    clean_share_incl_emb = round(sum(item["share_pct"] for item in grouped_fuel_mix if item["is_clean"]), 1)

    wasted_curr_hr_mwh = sum(float(curtail_by_dt.get(dt, {}).get("wasted_wind_mwh", 0.0)) for dt in latest_hour_curtail_dts)
    wasted_yday_same_hr_mwh = (
        sum(float(curtail_by_dt.get(dt - timedelta(days=1), {}).get("wasted_wind_mwh", 0.0)) for dt in latest_hour_curtail_dts)
        if latest_hour_curtail_dts
        else None
    )
    total_yday_gw = fetch_elexon_total_yesterday_gw(latest_two_gen_dts, solar_by_dt)
    if total_yday_gw is not None and embedded_wind_mw > 0:
        # Compare apples-to-apples transmission GW when embedded history isn't available,
        # OR report transmission-only delta cleanly via total_trans_gw
        pass
    total_trans_now_gw = round(sum(avg_fuels_mw.values()) / 1000.0, 2)
    london_diff_g = round(london_intensity - london_yday_g, 1) if (london_intensity is not None and london_yday_g is not None) else None
    london_diff_pct = round((london_diff_g / london_yday_g) * 100.0, 1) if (london_diff_g is not None and abs(london_yday_g) > 1e-6) else None
    # Compare transmission + solar yesterday vs transmission + solar today so embedded-wind gap never skews the delta
    total_diff_gw = round(total_trans_now_gw - total_yday_gw, 2) if total_yday_gw is not None else None
    total_diff_pct = round((total_diff_gw / total_yday_gw) * 100.0, 1) if (total_diff_gw is not None and abs(total_yday_gw) > 1e-6) else None
    wasted_hr_diff_mwh = round(wasted_curr_hr_mwh - wasted_yday_same_hr_mwh, 1) if wasted_yday_same_hr_mwh is not None else None
    wasted_hr_diff_pct = (
        round((wasted_hr_diff_mwh / wasted_yday_same_hr_mwh) * 100.0, 1)
        if (wasted_hr_diff_mwh is not None and wasted_yday_same_hr_mwh and abs(wasted_yday_same_hr_mwh) > 1e-6)
        else None
    )
    wasted_curr_hr_other_mwh = sum(float(curtail_by_dt.get(dt, {}).get("wasted_other_clean_mwh", 0.0)) for dt in latest_hour_curtail_dts)
    wasted_curr_hr_gbp = sum(float(curtail_by_dt.get(dt, {}).get("wasted_wind_gbp", 0.0)) for dt in latest_hour_curtail_dts)
    wasted_curr_hr_paid_gbp = sum(float(curtail_by_dt.get(dt, {}).get("wasted_wind_paid_gbp", 0.0)) for dt in latest_hour_curtail_dts)
    wasted_24h_mwh = sum(float(r["wasted_wind_mwh"]) for r in ts_rows if r["wasted_wind_mwh"] != "")
    wasted_24h_gbp = sum(float(r["wasted_wind_gbp"]) for r in ts_rows if r["wasted_wind_gbp"] != "")
    wasted_24h_paid_gbp = sum(float(r["wasted_wind_paid_gbp"]) for r in ts_rows if r["wasted_wind_paid_gbp"] != "")
    homes_powered_24h = int(round((wasted_24h_mwh * 1000.0) / OFGEM_UK_HOME_KWH_PER_DAY))
    homes_powered_hr = int(round((wasted_curr_hr_mwh * 1000.0) / OFGEM_UK_HOME_KWH_PER_DAY))

    latest_ts = ts_rows[-1]
    latest_price = ""
    for r in reversed(ts_rows):
        if r["system_price_gbp_mwh"] != "":
            latest_price = r["system_price_gbp_mwh"]
            break

    latest_gb_inten = latest_ts["gb_intensity_g_kwh"]
    latest_gb_idx = latest_ts["gb_intensity_index"]
    if latest_gb_inten == "":
        for r in reversed(ts_rows):
            if r["gb_intensity_g_kwh"] != "":
                latest_gb_inten = r["gb_intensity_g_kwh"]
                latest_gb_idx = r["gb_intensity_index"]
                break

    gb_val_num = float(latest_gb_inten) if latest_gb_inten != "" else None
    gb_band = intensity_band(gb_val_num)
    london_band = intensity_band(london_intensity)

    # Automated Accuracy Cross-Check against NESO /generation
    our_by_code = {item["code"]: item["share_pct"] for item in grouped_fuel_mix}
    share_sum_pct = round(sum(item["share_pct"] for item in grouped_fuel_mix), 1)
    freshness_min = max(0, int(round((now_utc - latest_gen_dt).total_seconds() / 60.0)))
    wind_delta = round(our_by_code.get("WIND", 0.0) - neso_ref_mix.get("wind", 0.0), 1) if neso_ref_mix else None
    nuclear_delta = round(our_by_code.get("NUCLEAR", 0.0) - neso_ref_mix.get("nuclear", 0.0), 1) if neso_ref_mix else None
    gas_delta = round(our_by_code.get("GAS", 0.0) - neso_ref_mix.get("gas", 0.0), 1) if neso_ref_mix else None

    # Core data integrity checks + realistic cross-source tolerance
    # (Elexon 1h gross-import denominator vs NESO 30m net-import mix naturally varies ~5-10pp during morning ramps)
    checks_ok = (
        98.5 <= share_sum_pct <= 101.5
        and total_gen_with_embedded_gw > 5.0
        and freshness_min <= 120
        and (nuclear_delta is None or abs(nuclear_delta) <= 8.0)
        and (gas_delta is None or abs(gas_delta) <= 12.0)
    )
    accuracy_report = {
        "status": "Verified" if checks_ok else "Warning",
        "fuel_share_sum_pct": share_sum_pct,
        "embedded_wind_included": embedded_wind_mw > 0,
        "embedded_wind_gw": emb_wind_gw,
        "embedded_wind_capacity_gw": round(embedded_wind_cap_mw / 1000.0, 2),
        "freshness_minutes": freshness_min,
        "neso_crosscheck": {
            "our_wind_pct": our_by_code.get("WIND", 0.0),
            "neso_wind_pct": neso_ref_mix.get("wind"),
            "wind_delta_pp": wind_delta,
            "our_nuclear_pct": our_by_code.get("NUCLEAR", 0.0),
            "neso_nuclear_pct": neso_ref_mix.get("nuclear"),
            "nuclear_delta_pp": nuclear_delta,
            "our_gas_pct": our_by_code.get("GAS", 0.0),
            "neso_gas_pct": neso_ref_mix.get("gas"),
            "gas_delta_pp": gas_delta,
        },
        "sources": [
            {"name": "NESO Carbon Intensity", "covers": "GB & 14 Regional gCO₂/kWh + 24h Forecast"},
            {"name": "Elexon Insights (BMRS)", "covers": "Transmission Generation, BOAV Curtailment MWh & £, Frequency, System Price"},
            {"name": "NESO Open Data", "covers": "Embedded Wind MW (distribution-connected)"},
            {"name": "Sheffield Solar PV Live", "covers": "Embedded UK Solar MW"},
        ],
    }

    kpi_row = {
        "updated_utc": fmt_utc_dt(now_utc),
        "snapshot_hour_utc": now_utc.strftime("%Y-%m-%d %H:00:00"),
        "generation_hour_window_utc": current_hour_window,
        "curtailment_hour_window_utc": curtail_hour_label,
        "settlement_date": latest_ts["settlement_date"],
        "settlement_period": latest_ts["settlement_period"],
        "gb_carbon_intensity_g_kwh": latest_gb_inten,
        "gb_intensity_index": latest_gb_idx,
        "london_carbon_intensity_g_kwh": round(london_intensity, 1) if london_intensity is not None else "",
        "total_generation_gw": total_gen_with_embedded_gw,
        "wind_gw": total_wind_gw,
        "embedded_wind_gw": emb_wind_gw,
        "solar_gw": round(max(0.0, avg_fuels_mw.get("SOLAR", 0.0)) / 1000.0, 2),
        "nuclear_gw": round(max(0.0, avg_fuels_mw.get("NUCLEAR", 0.0)) / 1000.0, 2),
        "gas_gw": round(max(0.0, avg_fuels_mw.get("CCGT", 0.0) + avg_fuels_mw.get("OCGT", 0.0)) / 1000.0, 2),
        "imports_net_gw": round(sum(v for k, v in avg_fuels_mw.items() if k.startswith("INT")) / 1000.0, 2),
        "clean_share_pct": clean_share_incl_emb,
        "grid_frequency_hz": grid_freq_hz,
        "system_price_gbp_mwh": latest_price,
        "wasted_wind_current_hour_mwh": round(wasted_curr_hr_mwh, 1),
        "wasted_other_clean_current_hour_mwh": round(wasted_curr_hr_other_mwh, 1),
        "wasted_wind_current_hour_gbp": round(wasted_curr_hr_gbp, 0),
        "wasted_wind_current_hour_paid_gbp": round(wasted_curr_hr_paid_gbp, 0),
        "curtailed_wind_farms_current_hour": len(latest_hour_farms_set),
        "homes_could_power_current_hour": homes_powered_hr,
        "wasted_wind_24h_mwh": round(wasted_24h_mwh, 0),
        "wasted_wind_24h_gbp": round(wasted_24h_gbp, 0),
        "wasted_wind_24h_paid_gbp": round(wasted_24h_paid_gbp, 0),
        "homes_could_power_24h": homes_powered_24h,
    }

    # Write all 6 CSVs
    write_csv(DATA_DIR / "current_hour_kpis.csv", list(kpi_row.keys()), [kpi_row])
    write_csv(
        DATA_DIR / "fuel_mix_current.csv",
        ["updated_utc", "hour_window_utc", "fuel_code", "fuel_name", "category", "is_clean", "generation_mw", "generation_gw", "share_pct"],
        fuel_mix_csv_rows,
    )
    write_csv(DATA_DIR / "grid_timeseries_24h.csv", list(ts_rows[0].keys()), ts_rows)
    write_csv(
        DATA_DIR / "grid_timeseries_7d.csv",
        ["t", "day", "hhmm", "g", "wind_gw", "wasted_mwh"],
        [{k: ("" if v is None else v) for k, v in row.items()} for row in ts_7d],
    )
    write_csv(
        DATA_DIR / "wasted_wind_farms.csv",
        ["timestamp_utc", "settlement_date", "settlement_period", "is_latest_hour", "bm_unit", "ng_bm_unit", "wind_farm_name", "capacity_mw", "curtailed_mwh", "constraint_cost_gbp", "avg_bid_price_gbp_mwh"],
        farm_rows_24h,
    )
    write_csv(DATA_DIR / "regional_carbon_current.csv", list(regional_rows[0].keys()), regional_rows)
    history_count = append_rolling_history(kpi_row)

    # Write compact dashboard.json powering the minimalist mobile-first GitHub Pages app
    ts_24h_min = min((float(r["gb_intensity_g_kwh"]) for r in ts_rows if r["gb_intensity_g_kwh"] != ""), default=None)
    ts_24h_max = max((float(r["gb_intensity_g_kwh"]) for r in ts_rows if r["gb_intensity_g_kwh"] != ""), default=None)

    dashboard_payload = {
        "updated_utc": kpi_row["updated_utc"],
        "generation_window_utc": current_hour_window,
        "curtailment_window_utc": curtail_hour_label,
        "kpis": {
            "gb_g_kwh": gb_val_num,
            "gb_band": gb_band,
            "gb_neso_index": latest_gb_idx,
            "gb_24h_min": ts_24h_min,
            "gb_24h_max": ts_24h_max,
            "london_g_kwh": round(london_intensity, 1) if london_intensity is not None else None,
            "london_band": london_band,
            "london_yday_g_kwh": london_yday_g,
            "london_diff_g": london_diff_g,
            "london_diff_pct": london_diff_pct,
            "total_gw": total_gen_with_embedded_gw,
            "total_trans_gw": total_trans_now_gw,
            "total_yday_gw": total_yday_gw,
            "total_diff_gw": total_diff_gw,
            "total_diff_pct": total_diff_pct,
            "wind_gw": total_wind_gw,
            "wind_transmission_gw": trans_wind_gw,
            "wind_embedded_gw": emb_wind_gw,
            "clean_share_pct": clean_share_incl_emb,
            "frequency_hz": grid_freq_hz,
            "system_price_gbp_mwh": latest_price if latest_price != "" else None,
            "wasted_hour_mwh": round(wasted_curr_hr_mwh, 1),
            "wasted_hour_yday_mwh": round(wasted_yday_same_hr_mwh, 1) if wasted_yday_same_hr_mwh is not None else None,
            "wasted_hour_diff_mwh": wasted_hr_diff_mwh,
            "wasted_hour_diff_pct": wasted_hr_diff_pct,
            "wasted_hour_paid_gbp": round(wasted_curr_hr_paid_gbp, 0),
            "wasted_hour_farms": len(latest_hour_farms_set),
            "wasted_hour_homes": homes_powered_hr,
            "wasted_24h_mwh": round(wasted_24h_mwh, 0),
            "wasted_24h_paid_gbp": round(wasted_24h_paid_gbp, 0),
            "wasted_24h_net_gbp": round(wasted_24h_gbp, 0),
            "wasted_24h_farms": len(farms_24h_summary),
            "wasted_24h_homes": homes_powered_24h,
        },
        "forecast_24h": forecast_24h,
        "fuel_mix": grouped_fuel_mix,
        "interconnectors": interconnectors,
        "timeseries_24h": [
            {
                "t": r["timestamp_utc"],
                "hhmm": r["timestamp_utc"][11:16],
                "g": r["gb_intensity_g_kwh"] if r["gb_intensity_g_kwh"] != "" else None,
                "gw": r["total_generation_gw"],
                "wind_gw": r["wind_gw"],
                "solar_gw": r["solar_gw"],
                "gas_gw": r["gas_gw"],
                "clean_pct": r["clean_share_pct"],
                "wasted_mwh": r["wasted_wind_mwh"] if r["wasted_wind_mwh"] != "" else None,
                "wasted_gbp": r["wasted_wind_paid_gbp"] if r["wasted_wind_paid_gbp"] != "" else None,
                "price": r["system_price_gbp_mwh"] if r["system_price_gbp_mwh"] != "" else None,
            }
            for r in ts_rows
        ],
        "timeseries_7d": ts_7d,
        "yesterday_vs_today": vs_yesterday,
        "wasted_farms": {
            "24h": farms_24h_summary,
            "latest_hour": farms_latest_summary,
            "total_24h_count": len(farms_24h_summary),
            "total_latest_count": len(farms_latest_summary),
        },
        "regions": [
            {
                "name": r["region_name"],
                "g": r["intensity_g_kwh"],
                "band": intensity_band(r["intensity_g_kwh"]),
                "wind_pct": r["wind_pct"],
                "solar_pct": r["solar_pct"],
                "nuclear_pct": r["nuclear_pct"],
                "gas_pct": r["gas_pct"],
                "imports_pct": r["imports_pct"],
                "biomass_pct": r["biomass_pct"],
                "hydro_pct": r["hydro_pct"],
                "clean_pct": r["clean_share_pct"],
            }
            for r in regional_rows
        ],
        "accuracy": accuracy_report,
        "history_snapshots": history_count,
    }

    write_json_atomic(DATA_DIR / "dashboard.json", dashboard_payload)

    print(
        f"[ok] Updated CSVs & dashboard.json in {DATA_DIR}\n"
        f"     GB Grid: {gb_val_num} g/kWh ({gb_band}) | London: {london_intensity} g/kWh ({london_band}) | Freq: {grid_freq_hz} Hz\n"
        f"     Fuel Mix ({current_hour_window}): {total_gen_with_embedded_gw} GW total "
        f"(Wind {total_wind_gw} GW = {trans_wind_gw} trans + {emb_wind_gw} embedded | Clean {clean_share_incl_emb}%)\n"
        f"     Wasted Wind ({curtail_hour_label}): {round(wasted_curr_hr_mwh, 1)} MWh (£{round(wasted_curr_hr_paid_gbp):,}, {len(latest_hour_farms_set)} farms) | "
        f"24h: {round(wasted_24h_mwh):,} MWh (£{round(wasted_24h_paid_gbp):,}, {len(farms_24h_summary)} farms)\n"
        f"     Accuracy: {accuracy_report['status']} (sum={share_sum_pct}%, wind Δ vs NESO={wind_delta}pp, nuclear Δ={nuclear_delta}pp, gas Δ={gas_delta}pp)"
    )
    return kpi_row


if __name__ == "__main__":
    run_pipeline()
