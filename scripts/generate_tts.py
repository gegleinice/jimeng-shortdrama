#!/usr/bin/env python3
"""
从 audio/bed.csv 读取台词，按角色映射 Fish Audio 音色，并发生成 TTS，
最后 ffmpeg 拼接为完整配音音轨。

用法：
  python3 -u scripts/generate_tts.py           # 正常运行
  python3 -u scripts/generate_tts.py --serial   # 串行模式（调试用）
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BED_CSV = ROOT / "audio" / "bed.csv"
TTS_DIR = ROOT / "audio" / "tts"
FINAL_MP3 = ROOT / "audio" / "full_narration.mp3"

# ─── Fish Audio API ───────────────────────────────────────────────
API_URL = "https://api.fish.audio/v1/tts"
API_KEY = "df4d46e889944156ad41fa41879f1909"
MAX_RETRIES = 5
RETRY_DELAY = 2
PARALLEL = 3

# ─── 角色音色映射（reference_id）──────────────────────────────────
# 默认全部使用同一音色，用户可按需替换为不同角色的专属音色 ID
DEFAULT_VOICE = "3fe7405509e34680a4dd7117cbe3484d"

VOICE_MAP: dict[str, str] = {
    "narration":  DEFAULT_VOICE,
    "猪八戒":     DEFAULT_VOICE,
    "ZhuBajie":   DEFAULT_VOICE,
    "TangSeng":   DEFAULT_VOICE,
    "SunWukong":  DEFAULT_VOICE,
    "Lingji":     DEFAULT_VOICE,
    "crowd_A":    DEFAULT_VOICE,
    "crowd_B":    DEFAULT_VOICE,
}

TTS_PARAMS = {
    "temperature": 0.7,
    "top_p": 0.7,
    "prosody": {"speed": 1.2, "volume": 0, "normalize_loudness": True},
    "chunk_length": 300,
    "normalize": True,
    "format": "mp3",
    "sample_rate": 44100,
    "mp3_bitrate": 128,
    "latency": "normal",
    "max_new_tokens": 1024,
    "repetition_penalty": 1.2,
    "min_chunk_length": 50,
    "condition_on_previous_chunks": True,
    "early_stop_threshold": 1,
}


def tts_line(text: str, reference_id: str, output_path: str) -> bool:
    payload = {
        "text": text,
        "reference_id": reference_id,
        **TTS_PARAMS,
    }
    data = json.dumps(payload).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(
                API_URL,
                data=data,
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "Content-Type": "application/json",
                    "model": "s2-pro",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                if resp.status == 200:
                    with open(output_path, "wb") as f:
                        f.write(resp.read())
                    size = os.path.getsize(output_path)
                    if size > 0:
                        return True
                    else:
                        print(f"    空文件，重试 {attempt}/{MAX_RETRIES}", flush=True)
                else:
                    print(f"    HTTP {resp.status}，重试 {attempt}/{MAX_RETRIES}", flush=True)
        except Exception as e:
            print(f"    错误: {e}，重试 {attempt}/{MAX_RETRIES}", flush=True)
        time.sleep(RETRY_DELAY * attempt)

    print(f"    失败: {output_path}", flush=True)
    return False


def generate_one(order: int, speaker: str, text: str, dest: Path) -> tuple[int, bool]:
    if dest.is_file() and dest.stat().st_size > 0:
        print(f"  [{order:02d}] 跳过已存在 ({speaker})", flush=True)
        return order, True

    ref_id = VOICE_MAP.get(speaker, DEFAULT_VOICE)
    print(f"  [{order:02d}] {speaker}: {text[:30]}...", flush=True)
    ok = tts_line(text, ref_id, str(dest))
    if ok:
        print(f"  [{order:02d}] 完成 ({dest.stat().st_size} bytes)", flush=True)
    else:
        print(f"  [{order:02d}] 失败!", flush=True)
    return order, ok


def concat_mp3(parts: list[Path], output: Path) -> None:
    list_file = output.with_suffix(".txt")
    list_file.write_text(
        "\n".join(f"file '{p}'" for p in parts) + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
         "-i", str(list_file), "-c", "copy", str(output)],
        check=True, capture_output=True,
    )
    list_file.unlink(missing_ok=True)


def main() -> int:
    serial = "--serial" in sys.argv

    if not BED_CSV.is_file():
        print(f"缺少台词文件: {BED_CSV}", file=sys.stderr)
        return 1

    rows = list(csv.DictReader(BED_CSV.read_text(encoding="utf-8").splitlines()))
    TTS_DIR.mkdir(parents=True, exist_ok=True)

    # 过滤掉 stage（动作描述）类型
    voice_rows = [(r, int(r["order"])) for r in rows if r["type"].strip() != "action"]
    total = len(voice_rows)
    print(f"=== TTS 配音生成 | {total} 条台词 | 并发={PARALLEL if not serial else 1} ===", flush=True)

    # 准备任务
    tasks: list[tuple[int, str, str, Path]] = []
    for r, order in voice_rows:
        speaker = r["speaker"].strip()
        text = r["script_text"].strip()
        dest = TTS_DIR / f"{order:03d}_{speaker}.mp3"
        tasks.append((order, speaker, text, dest))

    succeeded = 0
    failed_orders: list[int] = []

    if serial:
        for order, speaker, text, dest in tasks:
            _, ok = generate_one(order, speaker, text, dest)
            if ok:
                succeeded += 1
            else:
                failed_orders.append(order)
    else:
        with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
            futures = {
                pool.submit(generate_one, order, speaker, text, dest): order
                for order, speaker, text, dest in tasks
            }
            for f in as_completed(futures):
                order = futures[f]
                try:
                    _, ok = f.result()
                    if ok:
                        succeeded += 1
                    else:
                        failed_orders.append(order)
                except Exception as e:
                    print(f"  [{order:02d}] 异常: {e}", flush=True)
                    failed_orders.append(order)

    print(f"\n生成完成: {succeeded}/{total} 成功，{len(failed_orders)} 失败", flush=True)
    if failed_orders:
        print(f"失败序号: {sorted(failed_orders)}", flush=True)

    # 按顺序拼接所有成功的 mp3
    parts: list[Path] = []
    for order, speaker, text, dest in sorted(tasks, key=lambda x: x[0]):
        if dest.is_file() and dest.stat().st_size > 0:
            parts.append(dest)

    if parts:
        print(f"\n拼接 {len(parts)} 条音频 -> {FINAL_MP3.name} ...", flush=True)
        concat_mp3(parts, FINAL_MP3)
        print(f"完成: {FINAL_MP3} ({FINAL_MP3.stat().st_size} bytes)", flush=True)
    else:
        print("没有可拼接的音频", flush=True)
        return 1

    return 0 if not failed_orders else 2


if __name__ == "__main__":
    raise SystemExit(main())
