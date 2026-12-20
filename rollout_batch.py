#!/usr/bin/env python3
"""
Safe, opt-in batch Lean 4.37.1 PR rollout script for GitHub Actions.

Defaults to DRY_RUN=true. When DRY_RUN=false and GH_TOKEN (with repo write access)
is provided, creates branch `chore/lean-4.37.1` and opens a PR ONLY after every
Lean file in the repo passes compilation with Lean target_version and zero `sorry`s.
Never pushes directly to `main` and never force-pushes.
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import tempfile
from pathlib import Path

from verify_shard import verify_one_repo

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "rollout_out"
OUT_DIR.mkdir(exist_ok=True)


def load_all_repos() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for p in sorted((ROOT / "shards").glob("shard_*.csv")):
        with open(p, "r", encoding="utf-8-sig", newline="") as f:
            rows.extend(csv.DictReader(f))
    rows.sort(key=lambda r: r["Repo"].lower())
    return rows


def main() -> int:
    owner = os.environ.get("OWNER", "elon00")
    start_index = int(os.environ.get("START_INDEX", "0"))
    batch_size = min(25, max(1, int(os.environ.get("BATCH_SIZE", "10"))))
    target_tag = os.environ.get("TARGET_VERSION", "v4.37.1")
    target_tc = f"leanprover/lean4:{target_tag}"
    dry_run = os.environ.get("DRY_RUN", "true").lower() != "false"
    gh_token = os.environ.get("GH_TOKEN", "")
    branch_name = f"chore/lean-{target_tag.lstrip('v')}"

    if not dry_run and not gh_token:
        raise SystemExit("DRY_RUN=false requires secret PORTFOLIO_PR_TOKEN with repo scope.")

    all_repos = load_all_repos()
    batch = all_repos[start_index : start_index + batch_size]
    print(f"Rollout batch: offset={start_index} count={len(batch)} target={target_tc} dry_run={dry_run}")

    import threading
    fp_cache: dict[str, tuple[bool, str]] = {}
    fp_lock = threading.Lock()
    results = []

    for row in batch:
        repo = row["Repo"]
        res = verify_one_repo(owner, row, "lean", fp_cache, fp_lock)
        status = res["Status"]
        action = "skip"
        if status != "PASS":
            action = f"blocked_{status}"
        elif res["FP_Toolchain"] in ("", target_tc) and res["LV_Toolchain"] in ("", target_tc):
            action = "already_current"
        elif dry_run:
            action = "would_open_pr"
        else:
            with tempfile.TemporaryDirectory(prefix=f"bump_{repo}_") as td:
                clone_url = f"https://x-access-token:{gh_token}@github.com/{owner}/{repo}.git"
                repo_dir = Path(td) / repo
                subprocess.run(["git", "clone", "--depth", "1", clone_url, str(repo_dir)], check=True)
                subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", owner], check=True)
                subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", f"{owner}@users.noreply.github.com"], check=True)
                subprocess.run(["git", "-C", str(repo_dir), "checkout", "-B", branch_name], check=True)
                changed = 0
                for tc_path in repo_dir.rglob("lean-toolchain"):
                    if ".git" in tc_path.parts:
                        continue
                    cur = tc_path.read_text(encoding="utf-8").strip()
                    if cur != target_tc:
                        tc_path.write_text(f"{target_tc}\n", encoding="utf-8")
                        changed += 1
                if changed == 0:
                    action = "already_current"
                else:
                    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True)
                    subprocess.run(
                        ["git", "-C", str(repo_dir), "commit", "-m", f"chore(lean): upgrade toolchain to {target_tc}"],
                        check=True,
                    )
                    subprocess.run(["git", "-C", str(repo_dir), "push", "-u", "origin", branch_name], check=True)
                    pr = subprocess.run(
                        [
                            "gh", "pr", "create", "--repo", f"{owner}/{repo}",
                            "--base", row.get("Branch") or "main",
                            "--head", branch_name,
                            "--title", f"chore(lean): upgrade to {target_tc}",
                            "--body", f"Automated Lean upgrade verified with `{target_tc}` (`PASS`, `0` sorry, `0` errors).",
                        ],
                        capture_output=True, text=True,
                        env={**os.environ, "GH_TOKEN": gh_token},
                    )
                    action = pr.stdout.strip() if pr.returncode == 0 else f"pr_error: {pr.stderr.strip()[:120]}"
        results.append({"Repo": repo, "VerifyStatus": status, "OldFP": res["FP_Toolchain"], "OldLV": res["LV_Toolchain"], "Action": action})
        print(f"  {repo}: verify={status} action={action}")

    out_json = OUT_DIR / f"rollout_{start_index}_{len(batch)}.json"
    out_json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
