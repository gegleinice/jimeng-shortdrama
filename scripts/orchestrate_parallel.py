#!/usr/bin/env python3
"""
并行调度器 v2：串行提交（避免上传并发超时）→ 并行轮询下载 → ffmpeg 拼接。
失败的镜头自动重试一次。

环境变量：
  SHORTDRAMA_MAX_WAIT   单任务最长等待秒数，默认 3600
  SHORTDRAMA_POLL       轮询间隔秒数，默认 15
  SHORTDRAMA_MODEL      seedance2.0fast（默认）或 seedance2.0
  SHORTDRAMA_BATCH      每批并行数量，默认 5
  DREAMINA              CLI 路径
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = Path(__file__).resolve().parents[1]
SHOTS_CSV = ROOT / "storyboard" / "shots.csv"
SCENES_DIR = ROOT / "exports" / "scenes"
FINAL_OUT = ROOT / "exports" / "final" / "shortdrama_autogen_16x9.mp4"
STATE_PATH = SCENES_DIR / ".render_state.json"
DREAMINA = os.environ.get("DREAMINA", os.path.expanduser("~/.local/bin/dreamina"))

MAX_WAIT = int(os.environ.get("SHORTDRAMA_MAX_WAIT", "3600"))
POLL_INTERVAL = int(os.environ.get("SHORTDRAMA_POLL", "15"))
BATCH_SIZE = int(os.environ.get("SHORTDRAMA_BATCH", "5"))
MODEL = os.environ.get("SHORTDRAMA_MODEL", "seedance2.0fast")
MIN_DURATION = 4
MAX_DURATION = 15
MIN_SKIP_BYTES = 256 * 1024


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_state() -> dict:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"shots": {}}


def save_state(st: dict) -> None:
    SCENES_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def run_json(cmd: list[str], timeout: int = 120) -> dict:
    out = subprocess.check_output(cmd, text=True, timeout=timeout)
    return json.loads(out)


PROMPT_MAP: dict[str, str] = {}
_prompt_file = ROOT / "storyboard" / "prompt_en.json"
if _prompt_file.is_file():
    try:
        PROMPT_MAP = json.loads(_prompt_file.read_text(encoding="utf-8"))
    except Exception:
        pass


def clamp_duration(sec: float) -> int:
    return max(MIN_DURATION, min(MAX_DURATION, int(round(float(sec)))))


def build_prompt(row: dict, retry: bool = False) -> str:
    scene = row["scene"].strip()
    shot_id = row["shot_id"].strip()
    key = f"{scene}/{shot_id}"
    if key in PROMPT_MAP:
        base = PROMPT_MAP[key]
    else:
        action = row["action_summary"].strip()
        lens = row["lens"].strip()
        base = (
            "Cinematic Chinese myth epic drama, film grain, consistent with reference character designs, "
            f"camera {lens}, no subtitles, no Chinese text, no watermark. "
            f"Action: {action}"
        )
    if retry:
        base += ", alternative composition, slightly wider framing"
    return base


def submit_video(images: list[Path], prompt: str, duration: int) -> str:
    cmd: list[str] = [DREAMINA, "multimodal2video"]
    for p in images:
        cmd += ["--image", str(p.resolve())]
    cmd += [
        "--prompt", prompt,
        "--duration", str(duration),
        "--ratio", "16:9",
        "--video_resolution", "720p",
        "--model_version", MODEL,
        "--poll", "0",
    ]
    j = run_json(cmd, timeout=120)
    sid = j.get("submit_id")
    if not sid:
        raise RuntimeError(f"submit failed: {j}")
    return sid


def poll_until_done(submit_id: str) -> dict:
    deadline = time.time() + MAX_WAIT
    while time.time() < deadline:
        try:
            j = run_json([DREAMINA, "query_result", f"--submit_id={submit_id}"], timeout=30)
        except Exception:
            time.sleep(POLL_INTERVAL)
            continue
        st = j.get("gen_status")
        if st == "success":
            return j
        if st == "fail":
            raise RuntimeError(j.get("fail_reason", "unknown"))
        time.sleep(POLL_INTERVAL)
    raise TimeoutError(f"timeout {submit_id}")


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["curl", "-fsSL", "-o", str(dest), url], check=True, timeout=120)


def poll_and_download(key: str, sid: str, out_mp4: Path) -> tuple[str, bool, str]:
    """Poll one submit_id until done, download. Thread-safe."""
    try:
        j = poll_until_done(sid)
    except Exception as e:
        return key, False, f"poll: {e}"
    vids = (j.get("result_json") or {}).get("videos") or []
    if not vids:
        return key, False, "no video"
    try:
        download(vids[0]["video_url"], out_mp4)
    except Exception as e:
        return key, False, f"dl: {e}"
    return key, True, f"{out_mp4.stat().st_size} bytes"


def main() -> int:
    if not SHOTS_CSV.is_file():
        log(f"missing {SHOTS_CSV}")
        return 1

    rows = list(csv.DictReader(SHOTS_CSV.read_text(encoding="utf-8").splitlines()))
    state = load_state()

    todo: list[dict] = []
    order: list[tuple[str, Path]] = []

    for row in rows:
        scene = row["scene"].strip()
        shot_id = row["shot_id"].strip()
        name = f"{scene}_{shot_id}.mp4"
        out_mp4 = SCENES_DIR / name
        order.append((name, out_mp4))
        if out_mp4.is_file() and out_mp4.stat().st_size >= MIN_SKIP_BYTES:
            log(f"skip {scene}/{shot_id}")
            continue
        todo.append(row)

    log(f"total={len(rows)} done={len(rows)-len(todo)} todo={len(todo)} batch={BATCH_SIZE}")

    for batch_start in range(0, len(todo), BATCH_SIZE):
        batch = todo[batch_start : batch_start + BATCH_SIZE]
        batch_num = batch_start // BATCH_SIZE + 1
        log(f"=== BATCH {batch_num}: {len(batch)} shots ===")

        # Phase 1: submit sequentially (upload is slow, can't parallel)
        submissions: list[tuple[str, str, Path]] = []
        for row in batch:
            scene = row["scene"].strip()
            shot_id = row["shot_id"].strip()
            key = f"{scene}/{shot_id}"
            out_mp4 = SCENES_DIR / f"{scene}_{shot_id}.mp4"

            bundle = row["ref_bundle"].strip()
            images = [ROOT / r.strip() for r in bundle.split(";") if r.strip()]
            images = [p for p in images if p.is_file()][:9]
            if not images:
                log(f"  skip {key}: no refs")
                continue

            dur = clamp_duration(row["duration_sec"])
            prompt = build_prompt(row)

            try:
                sid = submit_video(images, prompt, dur)
                log(f"  submitted {key} sid={sid[:12]} dur={dur}")
                submissions.append((key, sid, out_mp4))
                state.setdefault("shots", {})[key] = {
                    "submit_id": sid,
                    "out": str(out_mp4),
                    "started_at": int(time.time()),
                }
                save_state(state)
            except Exception as e:
                log(f"  submit FAIL {key}: {e}")

        if not submissions:
            continue

        # Phase 2: poll all in parallel
        log(f"  polling {len(submissions)} tasks in parallel...")
        with ThreadPoolExecutor(max_workers=len(submissions)) as pool:
            futures = {
                pool.submit(poll_and_download, key, sid, out): (key, sid, out)
                for key, sid, out in submissions
            }
            for fut in as_completed(futures):
                key, ok, msg = fut.result()
                if ok:
                    log(f"  done {key}: {msg}")
                    state.setdefault("shots", {})[key]["done_at"] = int(time.time())
                    state["shots"][key]["bytes"] = int(msg.split()[0]) if msg[0].isdigit() else 0
                else:
                    log(f"  FAIL {key}: {msg}")
                    state.setdefault("shots", {})[key]["error"] = msg
                save_state(state)

        # Phase 3: retry failures in this batch once
        failed = [
            (key, sid, out) for key, sid, out in submissions
            if not out.is_file() or out.stat().st_size < MIN_SKIP_BYTES
        ]
        if failed:
            log(f"  retrying {len(failed)} failed shots...")
            retry_subs: list[tuple[str, str, Path]] = []
            for key, old_sid, out in failed:
                row_match = next(
                    (r for r in batch if f"{r['scene'].strip()}/{r['shot_id'].strip()}" == key),
                    None,
                )
                if not row_match:
                    continue
                images = [ROOT / r.strip() for r in row_match["ref_bundle"].strip().split(";") if r.strip()]
                images = [p for p in images if p.is_file()][:9]
                dur = clamp_duration(row_match["duration_sec"])
                prompt = build_prompt(row_match, retry=True)
                try:
                    sid = submit_video(images, prompt, dur)
                    log(f"  retry submitted {key} sid={sid[:12]}")
                    retry_subs.append((key, sid, out))
                except Exception as e:
                    log(f"  retry submit FAIL {key}: {e}")

            if retry_subs:
                with ThreadPoolExecutor(max_workers=len(retry_subs)) as pool:
                    futures = {
                        pool.submit(poll_and_download, k, s, o): k
                        for k, s, o in retry_subs
                    }
                    for fut in as_completed(futures):
                        key, ok, msg = fut.result()
                        log(f"  retry {'done' if ok else 'FAIL'} {key}: {msg}")
                        if ok:
                            state.setdefault("shots", {})[key]["done_at"] = int(time.time())
                        save_state(state)

    # concat
    missing = [p for _, p in order if not p.is_file() or p.stat().st_size < MIN_SKIP_BYTES]
    if missing:
        log(f"cannot concat, {len(missing)} missing")
        for m in missing[:10]:
            log(f"  {m}")
        return 2

    FINAL_OUT.parent.mkdir(parents=True, exist_ok=True)
    list_path = SCENES_DIR / "concat_shortdrama.txt"
    list_path.write_text(
        "\n".join(f"file '{p.name}'" for _, p in order) + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
         "-i", str(list_path), "-c", "copy", str(FINAL_OUT)],
        cwd=str(SCENES_DIR),
        check=True,
    )
    log(f"FINAL: {FINAL_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
