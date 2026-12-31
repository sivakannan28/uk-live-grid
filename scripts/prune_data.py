#!/usr/bin/env python3
"""
Size-Triggered Retention & Deletion Script for UK Grid CSV Data.

Designed for long-running GitHub Actions pipelines on GitHub Free Tier:
  - GitHub warns on files > 50 MB and blocks pushes > 100 MB.
  - By default (--max-file-mb 25, --max-total-mb 40), this script does NOTHING
    while data/ stays safely below GitHub limits — keeping 100% of your history.
  - Once any CSV exceeds --max-file-mb (or data/ exceeds --max-total-mb), it
    automatically trims the oldest rows down to 80% of the cap (hysteresis buffer)
    so the repo stays safely pushable forever.

Also supports manual deletion modes:
  - --keep-days N          Delete rows older than N days
  - --before YYYY-MM-DD    Delete rows strictly before a UTC date
  - --reset                Wipe history/prunable CSVs back to headers only
  - --dry-run              Preview deletions without modifying files
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

# Prunable CSVs ordered by priority (oldest archive pruned first), with their timestamp column
PRUNABLE_FILES: list[tuple[str, str]] = [
    ("hourly_history.csv", "snapshot_hour_utc"),
    ("wasted_wind_farms.csv", "timestamp_utc"),
    ("grid_timeseries_24h.csv", "timestamp_utc"),
]


def _parse_ts(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    return fieldnames, rows


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _dir_csv_bytes(data_dir: Path) -> int:
    return sum(p.stat().st_size for p in data_dir.glob("*.csv") if p.is_file())


def _trim_rows_to_target_bytes(
    path: Path,
    ts_col: str,
    target_bytes: int,
    dry_run: bool = False,
) -> tuple[int, int, int]:
    """
    Drop oldest rows from a CSV until its serialized size is <= target_bytes.
    Returns (before_rows, after_rows, bytes_freed).
    """
    if not path.exists():
        return 0, 0, 0

    before_size = path.stat().st_size
    fieldnames, rows = _read_csv(path)
    before_count = len(rows)
    if before_size <= target_bytes or before_count <= 1:
        return before_count, before_count, 0

    # Sort ascending by timestamp so oldest rows are always dropped first
    rows.sort(key=lambda r: _parse_ts(r.get(ts_col, "")) or datetime.min.replace(tzinfo=timezone.utc))

    # Estimate bytes per row and keep newest slice fitting target_bytes
    header_bytes = len((",".join(fieldnames) + "\n").encode("utf-8"))
    usable_bytes = max(0, target_bytes - header_bytes)

    # Walk backwards from newest row accumulating exact serialized size
    kept_rev: list[dict[str, str]] = []
    acc_bytes = 0
    for row in reversed(rows):
        row_line = ",".join(str(row.get(k, "")) for k in fieldnames) + "\n"
        row_bytes = len(row_line.encode("utf-8"))
        if acc_bytes + row_bytes > usable_bytes and kept_rev:
            break
        kept_rev.append(row)
        acc_bytes += row_bytes

    kept = list(reversed(kept_rev))
    after_count = len(kept)
    after_size = header_bytes + acc_bytes

    if not dry_run and after_count < before_count:
        _write_csv(path, fieldnames, kept)
        after_size = path.stat().st_size

    return before_count, after_count, max(0, before_size - after_size)


def prune_by_cutoff(
    data_dir: Path,
    cutoff_utc: datetime,
    dry_run: bool = False,
    files: list[tuple[str, str]] | None = None,
) -> dict[str, tuple[int, int]]:
    """Delete rows with timestamp < cutoff_utc from prunable CSVs."""
    summary: dict[str, tuple[int, int]] = {}
    for fname, ts_col in (files or PRUNABLE_FILES):
        p = data_dir / fname
        if not p.exists():
            continue
        fieldnames, rows = _read_csv(p)
        kept = []
        for r in rows:
            dt = _parse_ts(r.get(ts_col, ""))
            if dt is None or dt >= cutoff_utc:
                kept.append(r)
        if not dry_run and len(kept) != len(rows):
            _write_csv(p, fieldnames, kept)
        summary[fname] = (len(rows), len(kept))
    return summary


def reset_prunable_files(
    data_dir: Path,
    dry_run: bool = False,
    files: list[tuple[str, str]] | None = None,
) -> dict[str, int]:
    """Reset prunable CSVs back to header-only (0 data rows)."""
    removed: dict[str, int] = {}
    for fname, _ts_col in (files or PRUNABLE_FILES):
        p = data_dir / fname
        if not p.exists():
            continue
        fieldnames, rows = _read_csv(p)
        removed[fname] = len(rows)
        if not dry_run and rows:
            _write_csv(p, fieldnames, [])
    return removed


def prune_if_over_limit(
    data_dir: Path = DATA_DIR,
    max_file_mb: float = 25.0,
    max_total_mb: float = 40.0,
    target_ratio: float = 0.80,
    dry_run: bool = False,
) -> dict[str, object]:
    """
    Automatic GitHub-safe size guard.
    Leaves all rows untouched when every file <= max_file_mb and total <= max_total_mb.
    When exceeded, trims oldest rows down to target_ratio (80%) of the cap.
    """
    max_file_bytes = int(max_file_mb * 1024 * 1024)
    max_total_bytes = int(max_total_mb * 1024 * 1024)
    total_before = _dir_csv_bytes(data_dir)
    actions: list[dict[str, object]] = []

    # 1. Per-file GitHub size guard (GitHub warns at 50 MB, rejects at 100 MB)
    for fname, ts_col in PRUNABLE_FILES:
        p = data_dir / fname
        if not p.exists():
            continue
        fsize = p.stat().st_size
        if fsize > max_file_bytes:
            target = int(max_file_bytes * target_ratio)
            before_n, after_n, freed = _trim_rows_to_target_bytes(p, ts_col, target, dry_run=dry_run)
            actions.append(
                {
                    "file": fname,
                    "reason": f"exceeded {max_file_mb:.2f} MB file limit",
                    "rows_before": before_n,
                    "rows_after": after_n,
                    "rows_deleted": before_n - after_n,
                    "bytes_freed": freed,
                }
            )

    # 2. Total data/ directory size guard
    current_total = total_before - sum(int(a["bytes_freed"]) for a in actions) if dry_run else _dir_csv_bytes(data_dir)
    if current_total > max_total_bytes:
        target_total = int(max_total_bytes * target_ratio)
        bytes_to_shed = current_total - target_total
        for fname, ts_col in PRUNABLE_FILES:
            if bytes_to_shed <= 0:
                break
            p = data_dir / fname
            if not p.exists():
                continue
            fsize = p.stat().st_size
            target_for_file = max(1024, fsize - bytes_to_shed)
            before_n, after_n, freed = _trim_rows_to_target_bytes(p, ts_col, target_for_file, dry_run=dry_run)
            if before_n > after_n:
                bytes_to_shed -= freed
                actions.append(
                    {
                        "file": fname,
                        "reason": f"data/ exceeded {max_total_mb:.2f} MB total limit",
                        "rows_before": before_n,
                        "rows_after": after_n,
                        "rows_deleted": before_n - after_n,
                        "bytes_freed": freed,
                    }
                )

    total_after = total_before - sum(int(a["bytes_freed"]) for a in actions) if dry_run else _dir_csv_bytes(data_dir)
    return {
        "pruned": len(actions) > 0,
        "dry_run": dry_run,
        "total_mb_before": round(total_before / (1024 * 1024), 4),
        "total_mb_after": round(total_after / (1024 * 1024), 4),
        "max_file_mb": max_file_mb,
        "max_total_mb": max_total_mb,
        "actions": actions,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GitHub-safe automatic size-triggered CSV pruner & manual deletion tool."
    )
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="Path to data directory (default: data/)")
    parser.add_argument("--max-file-mb", type=float, default=25.0, help="Max allowed size per CSV in MB (default: 25.0; GitHub warns at 50 MB)")
    parser.add_argument("--max-total-mb", type=float, default=40.0, help="Max total size of all CSVs in MB (default: 40.0)")
    parser.add_argument("--keep-days", type=int, default=None, help="Manual mode: delete rows older than N days")
    parser.add_argument("--before", type=str, default=None, help="Manual mode: delete rows before YYYY-MM-DD (UTC)")
    parser.add_argument("--reset", action="store_true", help="Manual mode: clear prunable CSVs back to headers")
    parser.add_argument("--dry-run", action="store_true", help="Preview deletions without changing files")
    args = parser.parse_args(argv)

    tag = "[dry-run] " if args.dry_run else ""

    if args.reset:
        removed = reset_prunable_files(args.data_dir, dry_run=args.dry_run)
        for fname, cnt in removed.items():
            print(f"{tag}[reset] {fname}: removed {cnt} rows")
        return 0

    if args.before:
        cutoff = _parse_ts(args.before)
        if cutoff is None:
            print(f"[err] Invalid --before date '{args.before}' (expected YYYY-MM-DD)", file=sys.stderr)
            return 2
        res = prune_by_cutoff(args.data_dir, cutoff, dry_run=args.dry_run)
        for fname, (b, a) in res.items():
            print(f"{tag}[before {args.before}] {fname}: {b} -> {a} rows (deleted {b - a})")
        return 0

    if args.keep_days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=args.keep_days)
        res = prune_by_cutoff(args.data_dir, cutoff, dry_run=args.dry_run)
        for fname, (b, a) in res.items():
            print(f"{tag}[keep {args.keep_days}d] {fname}: {b} -> {a} rows (deleted {b - a})")
        return 0

    # Default automatic mode: prune ONLY when CSV or data/ exceeds GitHub safety limits
    report = prune_if_over_limit(
        data_dir=args.data_dir,
        max_file_mb=args.max_file_mb,
        max_total_mb=args.max_total_mb,
        dry_run=args.dry_run,
    )
    if not report["pruned"]:
        print(
            f"{tag}[ok] data/ is {report['total_mb_before']:.4f} MB "
            f"(limits: {args.max_file_mb:.1f} MB/file, {args.max_total_mb:.1f} MB total) — no pruning needed."
        )
    else:
        for act in report["actions"]:
            print(
                f"{tag}[pruned] {act['file']} ({act['reason']}): "
                f"{act['rows_before']} -> {act['rows_after']} rows "
                f"(deleted {act['rows_deleted']}, freed {act['bytes_freed'] / 1024:.1f} KB)"
            )
        print(f"{tag}[done] data/ size: {report['total_mb_before']:.4f} MB -> {report['total_mb_after']:.4f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
