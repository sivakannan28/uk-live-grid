#!/usr/bin/env python3
"""
Optional zero-cost bridge: sync data/*.csv into a Google Sheet so Tableau Public Web
can auto-refresh automatically every 24 hours ($0.00).

Requires two environment variables (or GitHub Actions Secrets):
  - GOOGLE_SHEET_ID: Target Google Sheet ID (from its URL)
  - GOOGLE_SHEETS_CREDENTIALS: Service Account JSON string (with Editor access to the Sheet)

If either variable is absent, exits cleanly with code 0.
"""

from __future__ import annotations

import csv
import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

SHEETS_TO_SYNC = [
    ("current_hour_kpis", "current_hour_kpis.csv"),
    ("fuel_mix_current", "fuel_mix_current.csv"),
    ("grid_timeseries_24h", "grid_timeseries_24h.csv"),
    ("wasted_wind_farms", "wasted_wind_farms.csv"),
    ("regional_carbon_current", "regional_carbon_current.csv"),
    ("hourly_history", "hourly_history.csv"),
]


def _coerce_cell(val: str):
    """Preserve numbers as numeric cells in Google Sheets so Tableau detects measures automatically."""
    if val == "":
        return ""
    if val in ("TRUE", "FALSE"):
        return val
    try:
        if "." in val:
            return float(val)
        return int(val)
    except ValueError:
        return val


def main() -> int:
    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "").strip()
    creds_raw = os.environ.get("GOOGLE_SHEETS_CREDENTIALS", "").strip()
    if not sheet_id or not creds_raw:
        print("[skip] GOOGLE_SHEET_ID / GOOGLE_SHEETS_CREDENTIALS not configured — skipping Google Sheets sync.")
        return 0

    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError as exc:
        print(f"[err] Missing optional dependencies (pip install gspread google-auth): {exc}", file=sys.stderr)
        return 1

    creds_info = json.loads(creds_raw)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(creds_info, scopes=scopes)
    client = gspread.authorize(creds)
    spreadsheet = client.open_by_key(sheet_id)
    existing_titles = {ws.title: ws for ws in spreadsheet.worksheets()}

    for tab_name, filename in SHEETS_TO_SYNC:
        csv_path = DATA_DIR / filename
        if not csv_path.exists():
            continue
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        if not rows:
            continue

        typed_rows = [rows[0]] + [[_coerce_cell(c) for c in r] for r in rows[1:]]
        nrows = max(len(typed_rows) + 5, 20)
        ncols = max(len(rows[0]) + 2, 10)

        if tab_name in existing_titles:
            ws = existing_titles[tab_name]
            ws.clear()
            ws.resize(rows=nrows, cols=ncols)
        else:
            ws = spreadsheet.add_worksheet(title=tab_name, rows=nrows, cols=ncols)

        ws.update(values=typed_rows, range_name="A1", value_input_option="RAW")
        print(f"[ok] Synced tab '{tab_name}' ({len(typed_rows) - 1} data rows)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
