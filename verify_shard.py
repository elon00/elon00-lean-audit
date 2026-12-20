#!/usr/bin/env python3
"""
Scientific, zero-clone Lean 4 shard verifier for GitHub Actions / cloud runners.

Fetches ONLY Lean proof and toolchain files via raw.githubusercontent.com,
dynamically inspects `import LeanVerify.*` lines in LeanVerify.lean,
caches identical standalone formal_proofs/*.lean files by SHA-256,
and compiles every repo-specific lean_verify/ module live with Lean.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

STANDARD_PATHS = [
    "formal_proofs/lean-toolchain",
    "formal_proofs/PqcInvariants.lean",
    "lean_verify/lean-toolchain",
    "lean_verify/LeanVerify.lean",
    "lean_verify/LeanVerify/Types.lean",
    "lean_verify/LeanVerify/State.lean",
    "lean_verify/LeanVerify/Transitions.lean",
    "lean_verify/LeanVerify/Invariants.lean",
    "lean_verify/LeanVerify/Security.lean",
    "lean_verify/LeanVerify/Correctness.lean",
    "lean_verify/LeanVerify/Refinement.lean",
    "lean_verify/LeanVerify/Theorems.lean",
]
STANDARD_SET = set(STANDARD_PATHS)

LV_COMPILE_ORDER = [
    "lean_verify/LeanVerify/Types.lean",
    "lean_verify/LeanVerify/State.lean",
    "lean_verify/LeanVerify/Transitions.lean",
    "lean_verify/LeanVerify/Invariants.lean",
    "lean_verify/LeanVerify/Security.lean",
    "lean_verify/LeanVerify/Correctness.lean",
    "lean_verify/LeanVerify/Refinement.lean",
    "lean_verify/LeanVerify/Theorems.lean",
    "lean_verify/LeanVerify.lean",
]

IMPORT_RE = re.compile(r"^\s*import\s+(LeanVerify\.[A-Za-z0-9_.]+)", re.MULTILINE)
SORRY_RE = re.compile(r"\bsorry\b")
AXIOM_RE = re.compile(r"^\s*axiom\s+", re.MULTILINE)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fetch_raw(owner: str, repo: str, branch: str, rel_path: str, timeout: int = 15) -> tuple[str | None, int]:
    url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{rel_path}"
    req = urllib.request.Request(url, headers={"User-Agent": "elon00-lean-cloud-verifier"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace"), 200
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None, 404
            if attempt == 0 and e.code in (429, 500, 502, 503, 504):
                time.sleep(1.0)
                continue
            return None, e.code
        except Exception:
            if attempt == 0:
                time.sleep(0.5)
                continue
            return None, -1
    return None, -1


def fetch_repo_files(owner: str, repo: str, branch: str) -> tuple[dict[str, str], int]:
    files: dict[str, str] = {}
    errors = 0
    for rel in STANDARD_PATHS:
        text, code = fetch_raw(owner, repo, branch, rel)
        if text is not None:
            files[rel] = text
        elif code != 404:
            errors += 1

    if "lean_verify/LeanVerify.lean" in files:
        for match in IMPORT_RE.finditer(files["lean_verify/LeanVerify.lean"]):
            mod = match.group(1)
            rel = f"lean_verify/{mod.replace('.', '/')}.lean"
            if rel not in STANDARD_SET and rel not in files:
                text, code = fetch_raw(owner, repo, branch, rel)
                if text is not None:
                    files[rel] = text
                elif code != 404:
                    errors += 1
    return files, errors


def verify_one_repo(
    owner: str,
    row: dict[str, str],
    lean_bin: str,
    fp_cache: dict[str, tuple[bool, str]],
    fp_lock: threading.Lock,
) -> dict[str, object]:
    repo = row["Repo"]
    lang = row.get("Lang", "")
    branch = row.get("Branch") or "main"

    files, net_errors = fetch_repo_files(owner, repo, branch)
    fp_tc = files.get("formal_proofs/lean-toolchain", "").strip()
    lv_tc = files.get("lean_verify/lean-toolchain", "").strip()

    lean_files = sorted(k for k in files if k.endswith(".lean"))
    fp_files = [k for k in lean_files if k.startswith("formal_proofs/")]
    lv_files = [k for k in lean_files if k.startswith("lean_verify/")]

    sorry_count = sum(len(SORRY_RE.findall(files[k])) for k in lean_files)
    axiom_count = sum(len(AXIOM_RE.findall(files[k])) for k in lean_files)

    if not lean_files:
        return {
            "Repo": repo,
            "Lang": lang,
            "Branch": branch,
            "Status": "FETCH_ERROR" if net_errors > 0 else "NO_LEAN_FILES",
            "FP_Toolchain": fp_tc,
            "LV_Toolchain": lv_tc,
            "LeanFiles": 0,
            "FP_Result": "0/0",
            "FP_Cached": 0,
            "LV_Result": "0/0",
            "Sorry": 0,
            "Axioms": 0,
            "FetchErrors": net_errors,
            "ErrorNote": "",
            "CheckedAtUTC": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    tmp_root = Path(tempfile.mkdtemp(prefix=f"lean_{repo[:16]}_"))
    fail_notes: list[str] = []
    fp_checked = 0
    fp_fail = 0
    fp_cached = 0
    lv_checked = 0
    lv_fail = 0

    try:
        for rel, content in files.items():
            dst = tmp_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")

        # 1) Standalone formal_proofs/*.lean with SHA-256 caching
        for rel in fp_files:
            fp_checked += 1
            digest = sha256_text(files[rel])
            cached = None
            with fp_lock:
                cached = fp_cache.get(digest)
            if cached is not None:
                ok, note = cached
                fp_cached += 1
            else:
                proc = subprocess.run(
                    [lean_bin, str(tmp_root / rel)],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                ok = proc.returncode == 0
                note = "" if ok else ((proc.stderr or proc.stdout).strip().replace("\n", " ")[:240])
                with fp_lock:
                    fp_cache[digest] = (ok, note)
            if not ok:
                fp_fail += 1
                fail_notes.append(f"{rel}: {note}")

        # 2) Repo-specific lean_verify/ modules in dependency order
        if lv_files:
            lv_dir = tmp_root / "lean_verify"
            olean_dir = tmp_root / "_oleans"
            (olean_dir / "LeanVerify").mkdir(parents=True, exist_ok=True)

            ordered: list[str] = []
            extras = sorted(p for p in lv_files if p not in LV_COMPILE_ORDER)
            for p in LV_COMPILE_ORDER:
                if p == "lean_verify/LeanVerify.lean":
                    ordered.extend(extras)
                if p in files:
                    ordered.append(p)

            env = os.environ.copy()
            env["LEAN_PATH"] = str(olean_dir)

            for lvp in ordered:
                rel_from_lv = lvp[len("lean_verify/") :]
                olean = olean_dir / Path(rel_from_lv).with_suffix(".olean")
                olean.parent.mkdir(parents=True, exist_ok=True)
                lv_checked += 1
                proc = subprocess.run(
                    [lean_bin, "-DautoImplicit=false", "-o", str(olean), rel_from_lv],
                    cwd=str(lv_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if proc.returncode != 0:
                    lv_fail += 1
                    err = (proc.stderr or proc.stdout).strip().replace("\n", " ")[:240]
                    fail_notes.append(f"{lvp}: {err}")
    except subprocess.TimeoutExpired as exc:
        lv_fail += 1
        fail_notes.append(f"TIMEOUT: {exc}")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    if fp_fail == 0 and lv_fail == 0 and sorry_count == 0:
        status = "PASS"
    elif fp_fail == 0 and lv_fail == 0 and sorry_count > 0:
        status = "PASS_WITH_SORRY"
    else:
        status = "FAIL"

    return {
        "Repo": repo,
        "Lang": lang,
        "Branch": branch,
        "Status": status,
        "FP_Toolchain": fp_tc,
        "LV_Toolchain": lv_tc,
        "LeanFiles": len(lean_files),
        "FP_Result": f"{fp_checked - fp_fail}/{fp_checked}",
        "FP_Cached": fp_cached,
        "LV_Result": f"{lv_checked - lv_fail}/{lv_checked}",
        "Sorry": sorry_count,
        "Axioms": axiom_count,
        "FetchErrors": net_errors,
        "ErrorNote": " | ".join(fail_notes),
        "CheckedAtUTC": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify one shard of elon00 repos on Lean 4.")
    parser.add_argument("--owner", default="elon00")
    parser.add_argument("--shard-file", required=True)
    parser.add_argument("--shard-id", required=True)
    parser.add_argument("--out-dir", default="out")
    parser.add_argument("--workers", type=int, default=max(2, os.cpu_count() or 2))
    parser.add_argument("--lean-bin", default=shutil.which("lean") or "lean")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with open(args.shard_file, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    ver_proc = subprocess.run([args.lean_bin, "--version"], capture_output=True, text=True, check=True)
    lean_version = ver_proc.stdout.strip().splitlines()[0]
    print(f"[shard {args.shard_id}] Repos={len(rows)} | Workers={args.workers} | {lean_version}", flush=True)

    t0 = time.time()
    fp_cache: dict[str, tuple[bool, str]] = {}
    fp_lock = threading.Lock()
    results: list[dict[str, object]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [
            pool.submit(verify_one_repo, args.owner, row, args.lean_bin, fp_cache, fp_lock)
            for row in rows
        ]
        done = 0
        for fut in concurrent.futures.as_completed(futures):
            results.append(fut.result())
            done += 1
            if done % 25 == 0 or done == len(rows):
                print(
                    f"[shard {args.shard_id}] Progress {done}/{len(rows)} | "
                    f"Unique FP hashes={len(fp_cache)} | Elapsed={time.time() - t0:.1f}s",
                    flush=True,
                )

    results.sort(key=lambda r: str(r["Repo"]).lower())
    fieldnames = [
        "Repo", "Lang", "Branch", "Status", "FP_Toolchain", "LV_Toolchain",
        "LeanFiles", "FP_Result", "FP_Cached", "LV_Result", "Sorry", "Axioms",
        "FetchErrors", "ErrorNote", "CheckedAtUTC",
    ]
    out_csv = out_dir / f"shard_{args.shard_id}.csv"
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    counts: dict[str, int] = {}
    for r in results:
        st = str(r["Status"])
        counts[st] = counts.get(st, 0) + 1

    summary = {
        "shard_id": args.shard_id,
        "lean_version": lean_version,
        "total": len(results),
        "counts": counts,
        "unique_fp_hashes": len(fp_cache),
        "elapsed_seconds": round(time.time() - t0, 1),
    }
    (out_dir / f"shard_{args.shard_id}_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(f"[shard {args.shard_id}] DONE: {json.dumps(summary)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
