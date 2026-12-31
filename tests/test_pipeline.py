import csv
import json
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
TABLEAU_DIR = ROOT_DIR / "tableau"

import sys

sys.path.insert(0, str(ROOT_DIR / "scripts"))
import build_tableau_workbook as btw
import fetch_uk_grid as fug
import prune_data as pdt


class TestUKGridTableauPipeline(unittest.TestCase):
    def test_required_csv_files_exist_and_nonempty(self):
        required = [
            "current_hour_kpis.csv",
            "fuel_mix_current.csv",
            "grid_timeseries_24h.csv",
            "wasted_wind_farms.csv",
            "regional_carbon_current.csv",
            "hourly_history.csv",
        ]
        for fname in required:
            p = DATA_DIR / fname
            self.assertTrue(p.exists(), f"Missing {fname}")
            with p.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertGreater(len(rows), 0, f"{fname} should have at least 1 data row")

    def test_kpi_and_fuel_mix_sanity(self):
        with (DATA_DIR / "current_hour_kpis.csv").open("r", encoding="utf-8", newline="") as fh:
            kpis = list(csv.DictReader(fh))
        self.assertEqual(len(kpis), 1)
        row = kpis[0]
        self.assertGreater(float(row["total_generation_gw"]), 5.0)
        self.assertGreaterEqual(float(row["gb_carbon_intensity_g_kwh"]), 0.0)
        self.assertGreaterEqual(float(row["clean_share_pct"]), 0.0)
        self.assertLessEqual(float(row["clean_share_pct"]), 100.0)
        self.assertGreaterEqual(float(row["wasted_wind_current_hour_mwh"]), 0.0)
        self.assertGreaterEqual(float(row["wasted_wind_current_hour_paid_gbp"]), 0.0)
        self.assertGreaterEqual(float(row["wasted_wind_24h_paid_gbp"]), 0.0)

        with (DATA_DIR / "fuel_mix_current.csv").open("r", encoding="utf-8", newline="") as fh:
            fuels = list(csv.DictReader(fh))
        share_sum = sum(float(r["share_pct"]) for r in fuels)
        self.assertAlmostEqual(share_sum, 100.0, delta=1.5)

    def test_regional_has_14_gb_dno_regions_with_coords(self):
        with (DATA_DIR / "regional_carbon_current.csv").open("r", encoding="utf-8", newline="") as fh:
            regs = list(csv.DictReader(fh))
        self.assertEqual(len(regs), 14)
        names = {r["region_name"] for r in regs}
        self.assertIn("London", names)
        self.assertIn("North Scotland", names)
        for r in regs:
            lat = float(r["latitude"])
            lon = float(r["longitude"])
            self.assertTrue(49.5 <= lat <= 60.0, f"Invalid GB latitude {lat}")
            self.assertTrue(-7.5 <= lon <= 2.0, f"Invalid GB longitude {lon}")

    def test_twb_xml_schema_and_column_references(self):
        twb_path = TABLEAU_DIR / "UK_Live_Grid_Dashboard.twb"
        self.assertTrue(twb_path.exists())
        tree = ET.parse(twb_path)
        root = tree.getroot()
        self.assertEqual(root.tag, "workbook")

        # Every declared datasource must match actual CSV header columns 1-to-1
        ds_cols = {}
        for ds in root.findall("./datasources/datasource"):
            ds_id = ds.attrib["name"]
            rel = ds.find("./connection/relation")
            self.assertIsNotNone(rel)
            fname = rel.attrib["name"]
            with (DATA_DIR / fname).open("r", encoding="utf-8", newline="") as fh:
                csv_headers = next(csv.reader(fh))
            xml_cols = [c.attrib["name"] for c in rel.findall("./columns/column")]
            self.assertEqual(xml_cols, csv_headers, f"Column mismatch between {fname} and {ds_id}")
            ds_cols[ds_id] = set(xml_cols)

        # Every worksheet dependency & column-instance must reference a real column in its datasource
        worksheets = root.findall("./worksheets/worksheet")
        ws_names = {ws.attrib["name"] for ws in worksheets}
        self.assertEqual(
            ws_names,
            {
                "Current Hour KPIs",
                "Current Hour Fuel Mix",
                "24h Grid vs Wasted Wind",
                "Wasted Wind by Farm",
                "UK Regional Carbon",
                "UK Regional Map",
            },
        )
        for ws in worksheets:
            for dep in ws.findall(".//datasource-dependencies"):
                ds_id = dep.attrib["datasource"]
                self.assertIn(ds_id, ds_cols)
                for col in dep.findall("./column"):
                    cname = col.attrib["name"].strip("[]")
                    self.assertIn(cname, ds_cols[ds_id], f"Unknown column {cname} in {ws.attrib['name']}")
                for inst in dep.findall("./column-instance"):
                    cname = inst.attrib["column"].strip("[]")
                    self.assertIn(cname, ds_cols[ds_id], f"Unknown column-instance {cname} in {ws.attrib['name']}")

        # Enforce Tableau 18.1 DTD layout, sort, table, and dashboard window invariants
        self.assertEqual(len(root.findall(".//computed-sort")), 0, "Legacy <computed-sort> is invalid in Tableau 18.1 DTD")
        for ds in root.findall("./datasources/datasource"):
            layout = ds.find("./layout")
            self.assertIsNotNone(layout)
            self.assertIn("dim-percentage", layout.attrib)
            self.assertIn("measure-percentage", layout.attrib)

        for ws in worksheets:
            tbl = ws.find("./table")
            self.assertIsNotNone(tbl)
            child_tags = [c.tag for c in list(tbl)]
            self.assertEqual(child_tags[:3], ["view", "style", "panes"], f"Bad <table> order in {ws.attrib['name']}: {child_tags}")
            view = tbl.find("./view")
            view_tags = [c.tag for c in list(view)]
            if "sort" in view_tags and "slices" in view_tags:
                self.assertLess(view_tags.index("sort"), view_tags.index("slices"))
            for sort_el in view.findall("./sort"):
                self.assertEqual(sort_el.attrib.get("class"), "computed")

        dwin = root.find("./windows/window[@class='dashboard']")
        self.assertIsNotNone(dwin)
        self.assertEqual([c.tag for c in list(dwin)], ["viewpoints", "active", "device-preview"])

        # Dashboard zones reference real worksheets
        dash = root.find("./dashboards/dashboard")
        self.assertIsNotNone(dash)
        for zone in dash.findall(".//zone"):
            zname = zone.attrib.get("name")
            if zname:
                self.assertIn(zname, ws_names)

    def test_twbx_package_contains_workbook_and_all_csvs(self):
        twbx_path = TABLEAU_DIR / "UK_Live_Grid_Dashboard.twbx"
        self.assertTrue(twbx_path.exists())
        with zipfile.ZipFile(twbx_path, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("UK_Live_Grid_Dashboard.twb", names)
            for spec in btw.DATASOURCES_SPEC:
                self.assertIn(f"Data/{spec['filename']}", names)
            # Packaged .twb must also parse as valid XML
            ET.fromstring(zf.read("UK_Live_Grid_Dashboard.twb"))

    def test_parse_iso_and_floor_half_hour(self):
        dt = fug.parse_iso_utc("2026-12-31T20:47:12Z")
        self.assertEqual(fug.fmt_tableau_dt(fug.floor_half_hour(dt)), "2026-12-31 20:30:00")

    def test_prune_noop_when_under_limit(self):
        report = pdt.prune_if_over_limit(data_dir=DATA_DIR, max_file_mb=25.0, max_total_mb=40.0, dry_run=True)
        self.assertFalse(report["pruned"])
        self.assertEqual(report["actions"], [])

    def test_prune_trims_oldest_when_over_github_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            hist = tdir / "hourly_history.csv"
            # Write 400 rows (~28 KB) so a 0.01 MB (10 KB) cap triggers pruning down to ~8 KB
            with hist.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["snapshot_hour_utc", "gb_carbon_intensity_g_kwh", "payload"])
                for i in range(400):
                    day = 1 + (i // 24)
                    hr = i % 24
                    w.writerow([f"2026-01-{day:02d} {hr:02d}:00:00", "55.0", "x" * 40])

            size_before = hist.stat().st_size
            self.assertGreater(size_before, 15000)

            report = pdt.prune_if_over_limit(data_dir=tdir, max_file_mb=0.01, max_total_mb=0.02, dry_run=False)
            self.assertTrue(report["pruned"])
            self.assertLessEqual(hist.stat().st_size, int(0.01 * 1024 * 1024))

            with hist.open("r", encoding="utf-8", newline="") as fh:
                kept = list(csv.DictReader(fh))
            # Newest row must be preserved; oldest row must be deleted
            self.assertGreater(len(kept), 50)
            self.assertLess(len(kept), 400)
            self.assertEqual(kept[-1]["snapshot_hour_utc"], "2026-01-17 15:00:00")
            self.assertNotEqual(kept[0]["snapshot_hour_utc"], "2026-01-01 00:00:00")

    def test_prune_by_cutoff_and_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            hist = tdir / "hourly_history.csv"
            with hist.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["snapshot_hour_utc", "val"])
                w.writerow(["2026-01-01 00:00:00", "1"])
                w.writerow(["2026-06-01 00:00:00", "2"])
                w.writerow(["2026-12-01 00:00:00", "3"])

            cutoff = datetime(2026, 6, 1, tzinfo=timezone.utc)
            dry = pdt.prune_by_cutoff(tdir, cutoff, dry_run=True)
            self.assertEqual(dry["hourly_history.csv"], (3, 2))
            # Dry run must not mutate the file
            with hist.open("r", encoding="utf-8", newline="") as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 3)

            real = pdt.prune_by_cutoff(tdir, cutoff, dry_run=False)
            self.assertEqual(real["hourly_history.csv"], (3, 2))
            with hist.open("r", encoding="utf-8", newline="") as fh:
                kept = list(csv.DictReader(fh))
            self.assertEqual([r["val"] for r in kept], ["2", "3"])

    def test_dashboard_json_accuracy_and_pages_assets(self):
        dash_path = DATA_DIR / "dashboard.json"
        self.assertTrue(dash_path.exists(), "Missing data/dashboard.json for GitHub Pages")
        payload = json.loads(dash_path.read_text(encoding="utf-8"))

        # Top KPIs & embedded wind accuracy
        k = payload["kpis"]
        self.assertGreater(k["total_gw"], 5.0)
        self.assertGreaterEqual(k["wind_embedded_gw"], 0.0)
        self.assertAlmostEqual(k["wind_gw"], round(k["wind_transmission_gw"] + k["wind_embedded_gw"], 2), delta=0.05)

        # Grouped fuel mix has 8 clean rows summing to ~100%
        self.assertEqual(len(payload["fuel_mix"]), 8)
        self.assertAlmostEqual(sum(f["share_pct"] for f in payload["fuel_mix"]), 100.0, delta=1.5)

        # Accuracy report verified
        acc = payload["accuracy"]
        self.assertEqual(acc["status"], "Verified")
        self.assertGreaterEqual(len(payload["regions"]), 14)
        self.assertGreater(len(payload["timeseries_24h"]), 20)
        self.assertIn("24h", payload["wasted_farms"])
        self.assertIn("latest_hour", payload["wasted_farms"])

        # GitHub Pages assets exist and contain core UI containers
        for rel in ("index.html", "assets/styles.css", "assets/app.js"):
            p = ROOT_DIR / rel
            self.assertTrue(p.exists(), f"Missing GitHub Pages asset {rel}")
            self.assertGreater(p.stat().st_size, 500)
        html_txt = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("assets/app.js", html_txt)
        self.assertIn("liveChart", html_txt)


if __name__ == "__main__":
    unittest.main()
