import csv
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

sys.path.insert(0, str(ROOT_DIR / "scripts"))
import fetch_uk_grid as fug
import prune_data as pdt


class TestUKLiveGridPipeline(unittest.TestCase):
    def test_required_csv_files_exist_and_nonempty(self):
        required = [
            "current_hour_kpis.csv",
            "fuel_mix_current.csv",
            "grid_timeseries_24h.csv",
            "grid_timeseries_7d.csv",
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

    def test_parse_iso_and_floor_half_hour(self):
        dt = fug.parse_iso_utc("2026-12-31T20:47:12Z")
        self.assertEqual(fug.fmt_utc_dt(fug.floor_half_hour(dt)), "2026-12-31 20:30:00")

    def test_prune_noop_when_under_limit(self):
        report = pdt.prune_if_over_limit(data_dir=DATA_DIR, max_file_mb=25.0, max_total_mb=40.0, dry_run=True)
        self.assertFalse(report["pruned"])
        self.assertEqual(report["actions"], [])

    def test_prune_trims_oldest_when_over_github_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            hist = tdir / "hourly_history.csv"
            with hist.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["snapshot_hour_utc", "gb_carbon_intensity_g_kwh", "payload"])
                for i in range(400):
                    day = 1 + (i // 24)
                    hr = i % 24
                    w.writerow([f"2026-01-{day:02d} {hr:02d}:00:00", "55.0", "x" * 40])

            self.assertGreater(hist.stat().st_size, 15000)
            report = pdt.prune_if_over_limit(data_dir=tdir, max_file_mb=0.01, max_total_mb=0.02, dry_run=False)
            self.assertTrue(report["pruned"])
            self.assertLessEqual(hist.stat().st_size, int(0.01 * 1024 * 1024))

            with hist.open("r", encoding="utf-8", newline="") as fh:
                kept = list(csv.DictReader(fh))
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

        k = payload["kpis"]
        self.assertGreater(k["total_gw"], 5.0)
        self.assertGreaterEqual(k["wind_embedded_gw"], 0.0)
        self.assertAlmostEqual(k["wind_gw"], round(k["wind_transmission_gw"] + k["wind_embedded_gw"], 2), delta=0.05)

        self.assertEqual(len(payload["fuel_mix"]), 8)
        self.assertAlmostEqual(sum(f["share_pct"] for f in payload["fuel_mix"]), 100.0, delta=1.5)

        acc = payload["accuracy"]
        self.assertIn(acc["status"], ("Verified", "Warning"))
        self.assertAlmostEqual(acc["fuel_share_sum_pct"], 100.0, delta=1.5)
        self.assertGreaterEqual(len(payload["regions"]), 14)
        self.assertGreater(len(payload["timeseries_24h"]), 20)
        self.assertGreaterEqual(len(payload["timeseries_7d"]), 140)
        cmp = payload["yesterday_vs_today"]
        self.assertEqual(len(cmp["hourly"]), 24)
        self.assertIn("same_hour", cmp)
        if k["gb_g_kwh"] is not None and cmp["same_hour"]["g_today"] is not None:
            self.assertAlmostEqual(k["gb_g_kwh"], cmp["same_hour"]["g_today"], delta=0.1)
        self.assertIn("24h", payload["wasted_farms"])
        self.assertIn("latest_hour", payload["wasted_farms"])

        for rel in ("index.html", "assets/styles.css", "assets/app.js", ".nojekyll"):
            self.assertTrue((ROOT_DIR / rel).exists(), f"Missing GitHub Pages asset {rel}")
        html_txt = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("assets/app.js", html_txt)
        self.assertIn("liveChart", html_txt)
        self.assertIn("metrics-strip", html_txt)
        self.assertIn("metricsGuide", html_txt)
        self.assertIn("postcodeForm", html_txt)
        self.assertIn("farmSearchInput", html_txt)
        self.assertIn("refreshBtn", html_txt)
        self.assertIn('data-range="7d"', html_txt)
        self.assertIn('data-range="vs_yday"', html_txt)
        self.assertIn("chartLegend", html_txt)
        self.assertNotIn("ydayStrip", html_txt)
        for tid in ("gbYday", "lonYday", "powerYday", "wastedYday"):
            self.assertIn(tid, html_txt)
        self.assertNotIn("Plain-English", html_txt)
        js_txt = (ROOT_DIR / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("uk_live_grid_postcode", js_txt)

        # Ensure unused Tableau artifacts remain removed
        self.assertFalse((ROOT_DIR / "tableau").exists())
        self.assertFalse((ROOT_DIR / "scripts" / "build_tableau_workbook.py").exists())
        self.assertFalse((ROOT_DIR / "scripts" / "sync_to_gsheets.py").exists())

    def test_dst_46_and_50_period_transitions(self):
        """Pipeline stays exact in UTC across UK Spring Forward (Mar) and Autumn Back (Oct) clock changes."""
        for latest_dt in (
            datetime(2027, 3, 28, 10, 30, tzinfo=timezone.utc),  # UK BST starts (46-SP day)
            datetime(2027, 10, 31, 10, 30, tzinfo=timezone.utc),  # UK GMT resumes (50-SP day)
        ):
            inten = {}
            wind = {}
            curt = {}
            cur = latest_dt - timedelta(days=7, hours=2)
            while cur <= latest_dt:
                inten[cur] = {"intensity_g_kwh": 80.0 + (cur.hour % 12)}
                wind[cur] = 10000.0
                curt[cur] = {"wasted_wind_mwh": 25.0}
                cur += timedelta(minutes=30)

            ts_7d, vs_yday = fug.build_7d_and_vs_yesterday(latest_dt, latest_dt, inten, wind, curt)
            self.assertEqual(len(ts_7d), 168)
            self.assertEqual(len(vs_yday["hourly"]), 24)
            self.assertIsNotNone(vs_yday["same_hour"]["g_today"])
            self.assertIsNotNone(vs_yday["same_hour"]["g_yesterday"])

    def test_bmu_cache_hit_and_stale_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "bmu_cache.json"
            sample_units = {"T_TEST-1": {"bm_unit": "T_TEST-1", "ng_bm_unit": "TEST-1", "fuel_type": "WIND", "farm_name": "Test Wind", "capacity_mw": 100.0}}
            fug.write_json_atomic(cache_file, {"updated_utc": "2027-01-02 00:00:00", "count": 1, "units": sample_units})

            # Fresh cache (< 24h) should not call network at all
            with mock.patch.object(fug, "fetch_json", side_effect=AssertionError("Should not hit network")):
                res = fug.fetch_bmu_lookup(cache_path=cache_file, max_age_hours=24.0)
            self.assertEqual(res, sample_units)

            # Stale cache (max_age_hours=0) falls back cleanly to cached units when Elexon is down
            with mock.patch.object(fug, "fetch_json", side_effect=RuntimeError("503 Service Unavailable")):
                res_fb = fug.fetch_bmu_lookup(cache_path=cache_file, max_age_hours=0.0)
            self.assertEqual(res_fb, sample_units)

    def test_lkg_preserves_snapshot_when_primary_api_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            dash = tdir / "dashboard.json"
            lkg_payload = {"updated_utc": "2027-01-02 10:00:00", "kpis": {"gb_g_kwh": 95}, "fuel_mix": [{"code": "WIND"}]}
            fug.write_json_atomic(dash, lkg_payload)

            with mock.patch.object(fug, "DATA_DIR", tdir), mock.patch.object(
                fug, "fetch_json", side_effect=RuntimeError("503 outage")
            ):
                res = fug.run_pipeline()
            self.assertEqual(res["status"], "lkg_preserved")
            self.assertEqual(json.loads(dash.read_text(encoding="utf-8")), lkg_payload)

    def test_fetch_json_fails_fast_on_404_and_retries_503(self):
        err_404 = urllib.error.HTTPError("https://example.test", 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err_404) as m_open, mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError):
                fug.fetch_json("https://example.test", retries=3)
            self.assertEqual(m_open.call_count, 1)

        err_503 = urllib.error.HTTPError("https://example.test", 503, "Service Unavailable", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err_503) as m_open, mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError):
                fug.fetch_json("https://example.test", retries=3)
            self.assertEqual(m_open.call_count, 3)


if __name__ == "__main__":
    unittest.main()
