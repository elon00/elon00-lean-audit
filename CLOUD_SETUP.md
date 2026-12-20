# One-Click Cloud Verification Setup (GitHub Actions Matrix)

Runs **all 3,264 non-fork `elon00` repositories** simultaneously across **16 parallel Ubuntu runners** (`204` repos per shard, **0 MB RAM** used on your laptop), caches `elan` + Lean `v4.37.1`, deduplicates identical `formal_proofs/*.lean` files by SHA-256, and publishes a single merged CSV + Markdown report.

## Folder Contents
- `.github/workflows/verify-all-3264-lean.yml` — 16-shard parallel matrix + `aggregate` job
- `verify_shard.py` — zero-clone Lean verifier (dynamic `import` discovery + SHA-256 caching + `sorry`/`axiom` checks)
- `aggregate_results.py` — merges all 16 shards into `all_3264_lean4371_verified.csv`, `all_3264_summary.md`, and `all_3264_stats.json`
- `shards/shard_00.csv` … `shards/shard_15.csv` — 16 balanced shards (`204 × 16 = 3,264` repos)

## One-Time Push (3 Commands)
1. Create a new **public** repo on GitHub named **`elon00-lean-audit`** (public repos get 20 concurrent free Ubuntu runners with unlimited minutes).
2. In PowerShell inside this `cloud_runner` directory:
   ```powershell
   git init -b main
   git add .
   git commit -m "chore: add 16-shard Lean 4.37.1 cloud verifier for all 3,264 repos"
   git remote add origin https://github.com/elon00/elon00-lean-audit.git
   git push -u origin main
   ```
3. On GitHub, open **Actions → Verify All 3,264 elon00 Repos (Lean 4) → Run workflow** (`lean_version` defaults to `v4.37.1`, `workers` defaults to `4`).

## Outputs
When the workflow finishes:
- View the live summary directly on the workflow run page (**Summary** tab).
- Download artifact **`all-3264-lean-audit-report`**:
  - `all_3264_lean4371_verified.csv` — every single one of the 3,264 repos
  - `all_3264_summary.md` — full status & toolchain distribution report
  - `all_3264_stats.json` — machine-readable totals
