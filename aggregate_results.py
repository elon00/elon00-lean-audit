#!/usr/bin/env python3
"""Merge all shard_*.csv files into a single verified portfolio report."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
from collections import Counter
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--in-dir", default="artifacts")
    parser.add_argument("--out-dir", default="merged")
    args = parser.parse_args()

    in_dir = Path(args.in_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    shard_csvs = sorted(in_dir.rglob("shard_*.csv"))
    if not shard_csvs:
        raise SystemExit(f"No shard_*.csv files found under {in_dir}")

    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    fieldnames: list[str] = []

    for csv_path in shard_csvs:
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if not fieldnames and reader.fieldnames:
                fieldnames = list(reader.fieldnames)
            for row in reader:
                repo = row["Repo"]
                if repo not in seen:
                    seen.add(repo)
                    rows.append(row)

    rows.sort(key=lambda r: r["Repo"].lower())
    merged_csv = out_dir / "all_3264_lean4371_verified.csv"
    with open(merged_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    status_counts = Counter(r["Status"] for r in rows)
    fp_tc_counts = Counter(r["FP_Toolchain"] or "(missing)" for r in rows)
    lv_tc_counts = Counter(r["LV_Toolchain"] or "(missing)" for r in rows)
    failures = [r for r in rows if r["Status"] not in ("PASS",)]

    summary_lines = [
        "# Full Scientific Verification Report — `elon00` Non-Fork Repos",
        "",
        f"- **Generated (UTC):** {dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"- **Shards Merged:** {len(shard_csvs)}",
        f"- **Total Unique Repos Verified:** **{len(rows)}**",
        "",
        "## Verification Outcomes",
        "| Status | Count |",
        "| --- | ---: |",
    ]
    for st, cnt in status_counts.most_common():
        summary_lines.append(f"| **{st}** | {cnt} |")

    summary_lines += [
        "",
        "## `lean_verify/lean-toolchain` Distribution",
        "| Toolchain | Count |",
        "| --- | ---: |",
    ]
    for tc, cnt in lv_tc_counts.most_common():
        summary_lines.append(f"| `{tc}` | {cnt} |")

    summary_lines += [
        "",
        "## `formal_proofs/lean-toolchain` Distribution",
        "| Toolchain | Count |",
        "| --- | ---: |",
    ]
    for tc, cnt in fp_tc_counts.most_common():
        summary_lines.append(f"| `{tc}` | {cnt} |")

    if failures:
        summary_lines += [
            "",
            f"## Non-PASS Repos ({len(failures)} shown up to 100)",
            "| Repo | Status | FP | LV | Sorry | Axioms | ErrorNote |",
            "| --- | --- | --- | --- | ---: | ---: | --- |",
        ]
        for r in failures[:100]:
            note = (r.get("ErrorNote") or "").replace("|", "/")[:140]
            summary_lines.append(
                f"| `{r['Repo']}` | **{r['Status']}** | {r['FP_Result']} | {r['LV_Result']} | "
                f"{r['Sorry']} | {r['Axioms']} | {note} |"
            )
    else:
        summary_lines += ["", "All repositories returned **PASS** with zero errors and zero `sorry`s."]

    summary_md = out_dir / "all_3264_summary.md"
    summary_md.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    stats_json = out_dir / "all_3264_stats.json"
    stats_json.write_text(
        json.dumps(
            {
                "shards_merged": len(shard_csvs),
                "total_repos": len(rows),
                "status_counts": dict(status_counts),
                "lv_toolchain_counts": dict(lv_tc_counts),
                "fp_toolchain_counts": dict(fp_tc_counts),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Merged {len(rows)} unique repos from {len(shard_csvs)} shards into {merged_csv}")
    print(json.dumps(dict(status_counts), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
