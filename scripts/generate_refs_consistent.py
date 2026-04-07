#!/usr/bin/env python3
"""
Generate character & location reference images with cross-angle consistency.

Three-phase pipeline:
  Phase 1: Anchor fronts (characters) + establishing wide (locations) via text2image
           Optional --review pause after Phase 1 for human approval.
  Phase 2: Derived character angles via image2image (front as reference)
  Phase 3: Derived location angles via image2image (establishing_wide as reference)

Within each phase, tasks run in parallel.
"""
from __future__ import annotations

import argparse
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
PARALLEL = 4


def run_json(cmd: list[str]) -> dict:
    for attempt in range(1, CMD_RETRIES + 1):
        try:
            out = subprocess.check_output(cmd, text=True, timeout=90)
            return json.loads(out)
        except (subprocess.CalledProcessError, json.JSONDecodeError, subprocess.TimeoutExpired) as e:
            if attempt == CMD_RETRIES:
                raise
            print(f"    retry {attempt}/{CMD_RETRIES}: {e}", flush=True)
            time.sleep(CMD_RETRY_DELAY)
    return {}


def submit_text2image(prompt: str, ratio: str) -> str:
    j = run_json([DREAMINA, "text2image", f"--prompt={prompt}",
                  f"--ratio={ratio}", "--resolution_type=2k", "--poll=0"])
    sid = j.get("submit_id")
    if not sid:
        raise RuntimeError(f"no submit_id: {j}")
    return sid


def submit_image2image(ref_path: Path, prompt: str, ratio: str) -> str:
    j = run_json([DREAMINA, "image2image",
                  f"--images={ref_path.resolve()}",
                  f"--prompt={prompt}",
                  f"--ratio={ratio}", "--resolution_type=2k", "--poll=0"])
    sid = j.get("submit_id")
    if not sid:
        raise RuntimeError(f"no submit_id: {j}")
    return sid


def poll_until_done(submit_id: str) -> dict:
    deadline = time.time() + MAX_WAIT
    while time.time() < deadline:
        try:
            j = run_json([DREAMINA, "query_result", f"--submit_id={submit_id}"])
        except Exception as e:
            print(f"    poll error: {e}", flush=True)
            time.sleep(POLL_INTERVAL)
            continue
        st = j.get("gen_status")
        if st == "success":
            return j
        if st == "fail":
            raise RuntimeError(f"generation failed: {j.get('fail_reason', j)}")
        time.sleep(POLL_INTERVAL)
    raise TimeoutError(f"timeout {submit_id}")


def download(url: str, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for dl_try in range(1, 4):
        try:
            subprocess.run(
                ["curl", "-fsSL", "--retry", "3", "--retry-delay", "5",
                 "--connect-timeout", "30", "-o", str(dest), url],
                check=True, timeout=120)
            if dest.is_file() and dest.stat().st_size > 5000:
                return True
        except Exception as e:
            print(f"    download retry {dl_try}/3: {e}", flush=True)
            time.sleep(5)
    return False


def generate_text2image(slug: str, prompt: str, ratio: str, dest: Path) -> bool:
    if dest.is_file() and dest.stat().st_size > 5000:
        print(f"  [{slug}] skip existing", flush=True)
        return True
    print(f"  [{slug}] text2image submit...", flush=True)
    try:
        sid = submit_text2image(prompt, ratio)
        print(f"  [{slug}] submitted {sid}", flush=True)
        j = poll_until_done(sid)
        imgs = (j.get("result_json") or {}).get("images") or []
        if not imgs:
            print(f"  [{slug}] no images returned", flush=True)
            return False
        if download(imgs[0]["image_url"], dest):
            print(f"  [{slug}] saved ({dest.stat().st_size} bytes)", flush=True)
            return True
        return False
    except Exception as e:
        print(f"  [{slug}] FAILED: {e}", flush=True)
        return False


def generate_image2image(slug: str, ref_path: Path, prompt: str, ratio: str, dest: Path) -> bool:
    if dest.is_file() and dest.stat().st_size > 5000:
        print(f"  [{slug}] skip existing", flush=True)
        return True
    print(f"  [{slug}] image2image (ref={ref_path.name}) submit...", flush=True)
    try:
        sid = submit_image2image(ref_path, prompt, ratio)
        print(f"  [{slug}] submitted {sid}", flush=True)
        j = poll_until_done(sid)
        imgs = (j.get("result_json") or {}).get("images") or []
        if not imgs:
            print(f"  [{slug}] no images returned", flush=True)
            return False
        if download(imgs[0]["image_url"], dest):
            print(f"  [{slug}] saved ({dest.stat().st_size} bytes)", flush=True)
            return True
        return False
    except Exception as e:
        print(f"  [{slug}] FAILED: {e}", flush=True)
        return False


def run_parallel(tasks, label: str) -> tuple[int, list[str]]:
    """Run tasks in parallel. Each task is (callable, slug). Returns (success_count, failed_slugs)."""
    ok = 0
    failed = []
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        futures = {pool.submit(fn): slug for fn, slug in tasks}
        for f in as_completed(futures):
            slug = futures[f]
            try:
                if f.result():
                    ok += 1
                else:
                    failed.append(slug)
            except Exception as e:
                print(f"  [{slug}] exception: {e}", flush=True)
                failed.append(slug)
    return ok, failed


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate consistent reference images")
    parser.add_argument("--review", action="store_true",
                        help="Pause after Phase 1 anchors for human review before deriving angles")
    args = parser.parse_args()

    if not CSV_PATH.is_file():
        print(f"missing {CSV_PATH}", file=sys.stderr)
        return 1

    rows = list(csv.DictReader(CSV_PATH.read_text(encoding="utf-8").splitlines()))

    CHAR_PREFIXES = ["tangseng", "wukong", "bajie", "lingji"]
    LOC_ANCHOR = "gaolaozhuang_wide"

    char_fronts = []
    char_derived = []
    loc_anchor = []
    loc_derived = []

    for r in rows:
        slug = r["slug"].strip()
        is_char = any(slug.startswith(p) for p in CHAR_PREFIXES)
        if is_char and slug.endswith("_front"):
            char_fronts.append(r)
        elif is_char:
            char_derived.append(r)
        elif slug == LOC_ANCHOR:
            loc_anchor.append(r)
        else:
            loc_derived.append(r)

    total = len(rows)
    all_ok = 0
    all_failed: list[str] = []

    # ═══════════════════════════════════════════════════════════════
    # Phase 1: Anchor images (character fronts + location establishing)
    # ═══════════════════════════════════════════════════════════════
    phase1 = char_fronts + loc_anchor
    print(f"\n{'='*60}", flush=True)
    print(f"Phase 1: ANCHORS — {len(phase1)} images (text2image, parallel={PARALLEL})", flush=True)
    print(f"  Character fronts: {[r['slug'].strip() for r in char_fronts]}", flush=True)
    print(f"  Location anchor:  {[r['slug'].strip() for r in loc_anchor]}", flush=True)
    print(f"{'='*60}", flush=True)

    tasks_p1 = []
    for r in phase1:
        slug = r["slug"].strip()
        dest = ROOT / r["out_rel"].strip()
        tasks_p1.append((lambda s=slug, p=r["prompt"].strip(), rt=r["ratio"].strip(), d=dest:
                         generate_text2image(s, p, rt, d), slug))
    ok, fail = run_parallel(tasks_p1, "Phase 1")
    all_ok += ok
    all_failed += fail

    if fail:
        print(f"\n  WARNING: {len(fail)} anchors failed: {fail}", flush=True)
        print(f"  Derived images will fall back to text2image for missing anchors.", flush=True)

    # Optional review pause
    if args.review:
        print(f"\n{'='*60}", flush=True)
        print("REVIEW PAUSE: Phase 1 anchor images are ready.", flush=True)
        print("Check the following files:", flush=True)
        for r in phase1:
            dest = ROOT / r["out_rel"].strip()
            exists = "OK" if dest.is_file() and dest.stat().st_size > 5000 else "MISSING"
            print(f"  [{exists}] {dest}", flush=True)
        print("\nIf any anchor looks wrong, delete it and re-run.", flush=True)
        print("Press Enter to continue to Phase 2 (derived angles)...", flush=True)
        try:
            input()
        except EOFError:
            pass
        print(f"{'='*60}", flush=True)

    # ═══════════════════════════════════════════════════════════════
    # Phase 2: Derived character angles (image2image from front)
    # ═══════════════════════════════════════════════════════════════
    front_map: dict[str, Path] = {}
    for r in char_fronts:
        slug = r["slug"].strip()
        prefix = slug.replace("_front", "")
        front_map[prefix] = ROOT / r["out_rel"].strip()

    print(f"\n{'='*60}", flush=True)
    print(f"Phase 2: DERIVED ANGLES — {len(char_derived)} character images (image2image, parallel={PARALLEL})", flush=True)
    print(f"{'='*60}", flush=True)

    tasks_p2 = []
    for r in char_derived:
        slug = r["slug"].strip()
        dest = ROOT / r["out_rel"].strip()
        prefix = next((p for p in CHAR_PREFIXES if slug.startswith(p)), None)
        ref_path = front_map.get(prefix) if prefix else None

        if ref_path and ref_path.is_file() and ref_path.stat().st_size > 5000:
            tasks_p2.append((lambda s=slug, rp=ref_path, p=r["prompt"].strip(), rt=r["ratio"].strip(), d=dest:
                             generate_image2image(s, rp, p, rt, d), slug))
        else:
            print(f"  [{slug}] WARN: front ref missing for {prefix}, falling back to text2image", flush=True)
            tasks_p2.append((lambda s=slug, p=r["prompt"].strip(), rt=r["ratio"].strip(), d=dest:
                             generate_text2image(s, p, rt, d), slug))

    ok, fail = run_parallel(tasks_p2, "Phase 2")
    all_ok += ok
    all_failed += fail

    # ═══════════════════════════════════════════════════════════════
    # Phase 3: Derived location angles (image2image from establishing_wide)
    # ═══════════════════════════════════════════════════════════════
    loc_anchor_path = ROOT / loc_anchor[0]["out_rel"].strip() if loc_anchor else None

    print(f"\n{'='*60}", flush=True)
    print(f"Phase 3: DERIVED LOCATIONS — {len(loc_derived)} images (image2image, parallel={PARALLEL})", flush=True)
    print(f"{'='*60}", flush=True)

    tasks_p3 = []
    for r in loc_derived:
        slug = r["slug"].strip()
        dest = ROOT / r["out_rel"].strip()

        if loc_anchor_path and loc_anchor_path.is_file() and loc_anchor_path.stat().st_size > 5000:
            tasks_p3.append((lambda s=slug, rp=loc_anchor_path, p=r["prompt"].strip(), rt=r["ratio"].strip(), d=dest:
                             generate_image2image(s, rp, p, rt, d), slug))
        else:
            print(f"  [{slug}] WARN: location anchor missing, falling back to text2image", flush=True)
            tasks_p3.append((lambda s=slug, p=r["prompt"].strip(), rt=r["ratio"].strip(), d=dest:
                             generate_text2image(s, p, rt, d), slug))

    ok, fail = run_parallel(tasks_p3, "Phase 3")
    all_ok += ok
    all_failed += fail

    # ═══════════════════════════════════════════════════════════════
    # Summary
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'='*60}", flush=True)
    print(f"DONE | Total: {total} | Succeeded: {all_ok} | Failed: {len(all_failed)}", flush=True)
    if all_failed:
        print(f"Failed: {', '.join(all_failed)}", flush=True)
    print(f"{'='*60}", flush=True)
    return 0 if not all_failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
