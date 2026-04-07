#!/usr/bin/env python3
"""Parallel: submit ALL dreamina text2image tasks first, then poll all concurrently."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "refs" / "PROMPTS.csv"
DREAMINA = os.environ.get("DREAMINA", os.path.expanduser("~/.local/bin/dreamina"))
POLL_INTERVAL = 6
MAX_WAIT = 420
CMD_RETRIES = 3
CMD_RETRY_DELAY = 8
PARALLEL_SUBMIT = 4
PARALLEL_POLL = 6


def run_json(cmd: list[str]) -> dict:
    for attempt in range(1, CMD_RETRIES + 1):
        try:
            out = subprocess.check_output(cmd, text=True, timeout=60)
            return json.loads(out)
        except (subprocess.CalledProcessError, json.JSONDecodeError, subprocess.TimeoutExpired) as e:
            if attempt == CMD_RETRIES:
                raise
            print(f"    run_json retry {attempt}/{CMD_RETRIES}: {e}", flush=True)
            time.sleep(CMD_RETRY_DELAY)
    return {}


def submit_one(prompt: str, ratio: str) -> str:
    cmd = [DREAMINA, "text2image", f"--prompt={prompt}", f"--ratio={ratio}",
           "--resolution_type=2k", "--poll=0"]
    j = run_json(cmd)
    sid = j.get("submit_id")
    if not sid:
        raise RuntimeError(f"no submit_id: {j}")
    return sid


def poll_and_download(slug: str, sid: str, dest: Path) -> bool:
    deadline = time.time() + MAX_WAIT
    while time.time() < deadline:
        try:
            j = run_json([DREAMINA, "query_result", f"--submit_id={sid}"])
        except Exception as e:
            print(f"  [{slug}] poll error: {e}, retrying...", flush=True)
            time.sleep(POLL_INTERVAL)
            continue
        st = j.get("gen_status")
        if st == "success":
            imgs = (j.get("result_json") or {}).get("images") or []
            if not imgs:
                print(f"  [{slug}] WARN: success but no images", flush=True)
                return False
            url = imgs[0]["image_url"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            for dl_try in range(1, 4):
                try:
                    subprocess.run(
                        ["curl", "-fsSL", "--retry", "3", "--retry-delay", "5",
                         "--connect-timeout", "30", "-o", str(dest), url],
                        check=True, timeout=120,
                    )
                    if dest.is_file() and dest.stat().st_size > 5000:
                        break
                except Exception as dl_err:
                    print(f"  [{slug}] download retry {dl_try}/3: {dl_err}", flush=True)
                    time.sleep(5)
            if not dest.is_file() or dest.stat().st_size < 5000:
                print(f"  [{slug}] download FAILED after retries", flush=True)
                return False
            sz = dest.stat().st_size
            print(f"  [{slug}] saved ({sz} bytes)", flush=True)
            return True
        if st == "fail":
            print(f"  [{slug}] FAILED: {j.get('fail_msg', j)}", flush=True)
            return False
        time.sleep(POLL_INTERVAL)
    print(f"  [{slug}] TIMEOUT after {MAX_WAIT}s", flush=True)
    return False


def main() -> int:
    if not CSV_PATH.is_file():
        print("missing", CSV_PATH, file=sys.stderr)
        return 1
    rows = list(csv.DictReader(CSV_PATH.read_text(encoding="utf-8").splitlines()))
    total = len(rows)

    # filter already-done
    pending = []
    for row in rows:
        dest = ROOT / row["out_rel"].strip()
        if dest.is_file() and dest.stat().st_size > 5000:
            print(f"  skip existing {row['slug'].strip()}", flush=True)
            continue
        pending.append(row)

    if not pending:
        print(f"All {total} refs already exist. Nothing to do.", flush=True)
        return 0

    print(f"\n=== Phase 1: parallel submit {len(pending)} tasks (workers={PARALLEL_SUBMIT}) ===", flush=True)
    submitted: list[tuple[str, str, Path]] = []  # (slug, sid, dest)
    failed_submit: list[str] = []

    def do_submit(row):
        slug = row["slug"].strip()
        prompt = row["prompt"].strip()
        ratio = row["ratio"].strip()
        dest = ROOT / row["out_rel"].strip()
        try:
            sid = submit_one(prompt, ratio)
            print(f"  [{slug}] submitted -> {sid}", flush=True)
            return (slug, sid, dest, None)
        except Exception as e:
            print(f"  [{slug}] submit FAILED: {e}", flush=True)
            return (slug, None, dest, str(e))

    with ThreadPoolExecutor(max_workers=PARALLEL_SUBMIT) as pool:
        futures = {pool.submit(do_submit, r): r for r in pending}
        for f in as_completed(futures):
            slug, sid, dest, err = f.result()
            if sid:
                submitted.append((slug, sid, dest))
            else:
                failed_submit.append(slug)

    print(f"\n=== Phase 2: parallel poll {len(submitted)} tasks (workers={PARALLEL_POLL}) ===", flush=True)
    succeeded = 0
    failed_poll: list[str] = []

    with ThreadPoolExecutor(max_workers=PARALLEL_POLL) as pool:
        futures = {pool.submit(poll_and_download, slug, sid, dest): slug
                   for slug, sid, dest in submitted}
        for f in as_completed(futures):
            slug = futures[f]
            if f.result():
                succeeded += 1
            else:
                failed_poll.append(slug)

    all_failed = failed_submit + failed_poll
    print(f"\n{'='*50}", flush=True)
    print(f"Total: {total} | Existed: {total - len(pending)} | "
          f"Generated: {succeeded} | Failed: {len(all_failed)}", flush=True)
    if all_failed:
        print(f"Failed: {', '.join(all_failed)}", flush=True)
    return 0 if not all_failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
