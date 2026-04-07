#!/usr/bin/env python3
"""
音频时间轴同步 + 混音合成 + 字幕烧录。

1. 计算每个镜头在最终视频中的精确起始时间
2. 按 bed.csv 的 primary_shots 映射，将每条 TTS 定位到正确的时间点
3. 原始视频音效 + TTS 配音混合（sidechaincompress: TTS 说话时原音自动压低）
4. 用 PIL 生成字幕 PNG + ffmpeg overlay 硬烧字幕
5. 输出最终含同步配音+字幕的成片

用法:
  python3 -u scripts/sync_audio.py
"""
from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SHOTS_CSV = ROOT / "storyboard" / "shots.csv"
BED_CSV = ROOT / "audio" / "bed.csv"
TTS_DIR = ROOT / "audio" / "tts"
SCENES_DIR = ROOT / "exports" / "scenes"
VIDEO_ONLY = ROOT / "exports" / "final" / "shortdrama_autogen_16x9.mp4"
FINAL_OUT = ROOT / "exports" / "final" / "shortdrama_final.mp4"
SRT_OUT = ROOT / "exports" / "final" / "shortdrama_final.srt"
SUBS_DIR = ROOT / "exports" / "subs"

BG_VOLUME_NORMAL = 0.25
BG_VOLUME_DUCKED = 0.05
TTS_VOLUME = 1.0
TTS_GAP = 0.12
VIDEO_W, VIDEO_H = 1280, 720
FONT_SIZE = 30
FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"


def probe_duration(path: Path) -> float:
    raw = subprocess.check_output(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        text=True,
    ).strip()
    return float(raw)


def build_shot_timeline() -> dict[str, dict]:
    """返回 {shot_id: {start, duration, file}} 按镜头顺序。"""
    rows = list(csv.DictReader(SHOTS_CSV.read_text(encoding="utf-8").splitlines()))
    timeline: dict[str, dict] = {}
    cumulative = 0.0
    for r in rows:
        sc = r["scene"].strip()
        sid = r["shot_id"].strip()
        fname = f"{sc}_{sid}.mp4"
        fpath = SCENES_DIR / fname
        if not fpath.is_file():
            print(f"  警告: 缺少 {fpath.name}，使用 CSV 预设时长", flush=True)
            dur = float(r["duration_sec"])
        else:
            dur = probe_duration(fpath)
        timeline[sid] = {"start": cumulative, "duration": dur, "file": fname}
        cumulative += dur
    return timeline


SPEAKER_LABELS = {
    "voiceover": "", "narration": "",
    "猪八戒": "八戒：", "ZhuBajie": "八戒：",
    "TangSeng": "唐僧：", "SunWukong": "悟空：",
    "Lingji": "灵吉：", "crowd_A": "", "crowd_B": "",
}


def build_tts_placement(timeline: dict[str, dict]) -> list[dict]:
    """返回 [{tts_file, start_sec, duration, order, speaker, text, full_text}]。"""
    rows = list(csv.DictReader(BED_CSV.read_text(encoding="utf-8").splitlines()))
    placements: list[dict] = []

    for r in rows:
        if r["type"].strip() == "action":
            continue
        order = int(r["order"])
        speaker = r["speaker"].strip()
        text = r["script_text"].strip()
        primary = r["primary_shots"].strip()
        shots_list = [s.strip() for s in primary.split(";") if s.strip()]

        tts_file = TTS_DIR / f"{order:03d}_{speaker}.mp3"
        if not tts_file.is_file():
            print(f"  警告: 缺少 TTS 文件 {tts_file.name}，跳过", flush=True)
            continue

        first_shot = shots_list[0] if shots_list else None
        if first_shot and first_shot in timeline:
            start_sec = timeline[first_shot]["start"]
        else:
            print(f"  警告: 台词 {order} 找不到对应镜头 {first_shot}，使用 CSV cumulative", flush=True)
            est_end = float(r.get("cumulative_end", "0"))
            est_sec = float(r.get("est_sec", "5"))
            start_sec = max(0, est_end - est_sec)

        tts_dur = probe_duration(tts_file)

        placements.append({
            "tts_file": tts_file,
            "start_sec": start_sec,
            "duration": tts_dur,
            "order": order,
            "speaker": speaker,
            "text": text[:30],
            "full_text": text,
        })

    placements.sort(key=lambda x: x["start_sec"])

    # 消除 TTS 重叠：后一条必须等前一条说完才开始
    for i in range(1, len(placements)):
        prev_end = placements[i - 1]["start_sec"] + placements[i - 1]["duration"]
        if placements[i]["start_sec"] < prev_end + TTS_GAP:
            placements[i]["start_sec"] = prev_end + TTS_GAP

    return placements


# ── SRT 字幕 ──────────────────────────────────────────────

def _fmt_srt_time(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int((sec - int(sec)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def generate_srt(placements: list[dict], tempo: float, output: Path) -> None:
    lines: list[str] = []
    for idx, p in enumerate(placements, 1):
        start = p["start_sec"] / tempo if tempo > 1.0 else p["start_sec"]
        dur = p["duration"] / tempo if tempo > 1.0 else p["duration"]
        end = start + dur
        # 截断到下一条开始前
        if idx < len(placements):
            nxt = placements[idx]
            nxt_start = nxt["start_sec"] / tempo if tempo > 1.0 else nxt["start_sec"]
            if end > nxt_start:
                end = nxt_start - 0.05
        label = SPEAKER_LABELS.get(p["speaker"], "")
        text = label + p["full_text"]
        lines.append(str(idx))
        lines.append(f"{_fmt_srt_time(start)} --> {_fmt_srt_time(end)}")
        lines.append(text)
        lines.append("")
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"  生成 SRT: {output.name} ({idx} 条)", flush=True)


# ── 字幕 PNG 生成 ────────────────────────────────────────

def _wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    """按像素宽度自动折行。"""
    lines: list[str] = []
    current = ""
    for ch in text:
        test = current + ch
        bbox = font.getbbox(test)
        w = bbox[2] - bbox[0]
        if w > max_width:
            lines.append(current)
            current = ch
        else:
            current = test
    if current:
        lines.append(current)
    return lines


def generate_subtitle_pngs(placements: list[dict], tempo: float) -> list[dict]:
    """为每条台词生成透明底字幕 PNG，返回 [{png_path, start, end}]。"""
    SUBS_DIR.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(FONT_PATH, FONT_SIZE)
    max_text_w = VIDEO_W - 120
    margin_bottom = 50

    subs_info: list[dict] = []
    for p in placements:
        label = SPEAKER_LABELS.get(p["speaker"], "")
        display = label + p["full_text"]
        wrapped = _wrap_text(display, font, max_text_w)

        line_height = FONT_SIZE + 6
        block_h = line_height * len(wrapped) + 20
        img = Image.new("RGBA", (VIDEO_W, VIDEO_H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        bg_y = VIDEO_H - margin_bottom - block_h
        draw.rounded_rectangle(
            [(60, bg_y - 5), (VIDEO_W - 60, VIDEO_H - margin_bottom + 5)],
            radius=8,
            fill=(0, 0, 0, 160),
        )

        for i, line in enumerate(wrapped):
            bbox = font.getbbox(line)
            tw = bbox[2] - bbox[0]
            x = (VIDEO_W - tw) // 2
            y = bg_y + 5 + i * line_height
            draw.text((x + 2, y + 2), line, fill=(0, 0, 0, 200), font=font)
            draw.text((x, y), line, fill=(255, 255, 255, 255), font=font)

        png_path = SUBS_DIR / f"sub_{p['order']:03d}.png"
        img.save(png_path)

        t_start = p["start_sec"] / tempo if tempo > 1.0 else p["start_sec"]
        t_dur = p["duration"] / tempo if tempo > 1.0 else p["duration"]

        subs_info.append({
            "png_path": png_path,
            "start": t_start,
            "end": t_start + t_dur,
        })

    # 字幕不重叠：后一条开始时前一条立即结束
    for i in range(len(subs_info) - 1):
        if subs_info[i]["end"] > subs_info[i + 1]["start"]:
            subs_info[i]["end"] = subs_info[i + 1]["start"] - 0.05

    print(f"  生成 {len(subs_info)} 张字幕 PNG", flush=True)
    return subs_info


# ── 合成配音轨 ────────────────────────────────────────────

def create_synced_narration(placements: list[dict], total_duration: float, output: Path) -> None:
    """用 ffmpeg 将所有 TTS 片段顺序定位，不重叠，合成为单条音轨。"""
    if not placements:
        print("没有可定位的 TTS 片段", flush=True)
        return

    last_end = placements[-1]["start_sec"] + placements[-1]["duration"]
    tempo = 1.0
    if last_end > total_duration:
        tempo = min(last_end / total_duration, 1.25)
        print(f"  TTS 总时长 {last_end:.1f}s > 视频 {total_duration:.1f}s，加速 {tempo:.2f}x", flush=True)

    inputs: list[str] = []
    filter_parts: list[str] = []
    mix_labels: list[str] = []

    for i, p in enumerate(placements):
        inputs += ["-i", str(p["tts_file"])]
        target_sec = p["start_sec"] / tempo if tempo > 1.0 else p["start_sec"]
        delay_ms = int(target_sec * 1000)
        label = f"d{i}"
        tempo_filter = f"atempo={tempo}," if tempo > 1.0 else ""
        filter_parts.append(
            f"[{i}:a]{tempo_filter}adelay={delay_ms}|{delay_ms},volume={TTS_VOLUME}[{label}]"
        )
        mix_labels.append(f"[{label}]")

    n = len(placements)
    mix_input = "".join(mix_labels)
    filter_parts.append(
        f"{mix_input}amix=inputs={n}:duration=longest:dropout_transition=2,dynaudnorm=p=0.9:s=5[narr]"
    )

    filter_complex = ";\n".join(filter_parts)

    cmd = [
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[narr]",
        "-c:a", "aac", "-b:a", "192k",
        "-t", str(total_duration),
        str(output),
    ]
    print(f"  生成定位配音轨 ({n} 条, {total_duration:.1f}s, tempo={tempo:.2f}x) ...", flush=True)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ffmpeg 错误:\n{result.stderr[-500:]}", flush=True)
        raise RuntimeError("synced narration failed")
    print(f"  完成: {output.name} ({output.stat().st_size} bytes)", flush=True)


# ── 混音 + 字幕烧录 ──────────────────────────────────────

def mix_and_burn(video: Path, synced_narration: Path,
                 subs_info: list[dict], output: Path) -> None:
    """sidechaincompress 混音 + overlay 字幕烧录，一步完成。"""

    # 输入: [0]=原视频 [1]=配音轨 [2..N]=字幕PNG
    inputs: list[str] = [
        "-i", str(video),
        "-i", str(synced_narration),
    ]
    for s in subs_info:
        inputs += ["-loop", "1", "-t", "1", "-i", str(s["png_path"])]

    # 音频 filter: sidechaincompress 实现 TTS 说话时原音压到 5%
    # ratio=50 极限压缩, threshold=0.005 极灵敏检测
    # attack=50ms 瞬间响应, release=400ms 平滑恢复
    audio_filter = (
        f"[0:a]volume={BG_VOLUME_NORMAL}[bg];"
        f"[1:a]asplit=2[tts_sc][tts_mix];"
        f"[bg][tts_sc]sidechaincompress="
        f"threshold=0.003:ratio=20:attack=30:release=300:"
        f"level_sc=1:level_in=1[ducked];"
        f"[ducked][tts_mix]amix=inputs=2:duration=first:"
        f"dropout_transition=2,dynaudnorm=p=0.9:s=5[aout]"
    )

    # 视频 filter: 逐个 overlay 字幕 PNG（带时间窗口）
    n = len(subs_info)
    video_parts: list[str] = []
    prev_label = "0:v"
    for i, s in enumerate(subs_info):
        inp_idx = i + 2
        out_label = f"v{i}"
        start = s["start"]
        end = s["end"]
        video_parts.append(
            f"[{prev_label}][{inp_idx}:v]overlay=0:0:"
            f"enable='between(t,{start:.3f},{end:.3f})'[{out_label}]"
        )
        prev_label = out_label

    filter_complex = audio_filter + ";" + ";".join(video_parts)

    cmd = [
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", f"[{prev_label}]",
        "-map", "[aout]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        str(output),
    ]
    print(f"  混音+字幕烧录 ({n} 条字幕) -> {output.name} ...", flush=True)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ffmpeg 错误:\n{result.stderr[-1000:]}", flush=True)
        raise RuntimeError("mix_and_burn failed")
    size_mb = output.stat().st_size / 1024 / 1024
    print(f"  完成: {output.name} ({size_mb:.1f} MB)", flush=True)


def main() -> int:
    print("=== 音频同步 + 混音 + 字幕烧录 ===", flush=True)

    if not VIDEO_ONLY.is_file():
        print(f"缺少纯视频文件: {VIDEO_ONLY}", file=sys.stderr)
        return 1

    print("\n[1/5] 构建镜头时间轴 ...", flush=True)
    timeline = build_shot_timeline()
    total_duration = sum(v["duration"] for v in timeline.values())
    print(f"  {len(timeline)} 个镜头, 总时长 {total_duration:.2f}s", flush=True)

    print("\n[2/5] 计算 TTS 对齐位置 ...", flush=True)
    placements = build_tts_placement(timeline)
    for p in placements:
        print(
            f"  [{p['order']:02d}] {p['start_sec']:7.2f}s +{p['duration']:.1f}s "
            f"| {p['speaker']:12s} | {p['text']}",
            flush=True,
        )

    # 检查重叠
    overlap_count = 0
    for i in range(1, len(placements)):
        prev_end = placements[i - 1]["start_sec"] + placements[i - 1]["duration"]
        if placements[i]["start_sec"] < prev_end:
            overlap_count += 1
    print(f"  重叠检查: {overlap_count} 处 {'(全部消除 ✓)' if overlap_count == 0 else '(仍有重叠!)'}", flush=True)

    # 计算 tempo
    last_end = placements[-1]["start_sec"] + placements[-1]["duration"]
    tempo = min(last_end / total_duration, 1.25) if last_end > total_duration else 1.0

    print(f"\n[3/5] 生成字幕 ...", flush=True)
    generate_srt(placements, tempo, SRT_OUT)
    subs_info = generate_subtitle_pngs(placements, tempo)

    synced_path = ROOT / "audio" / "synced_narration.m4a"
    print(f"\n[4/5] 生成定位配音轨 ...", flush=True)
    create_synced_narration(placements, total_duration, synced_path)

    print(f"\n[5/5] 混音 + 字幕烧录 ...", flush=True)
    mix_and_burn(VIDEO_ONLY, synced_path, subs_info, FINAL_OUT)

    print(f"\n=== 完成 ===", flush=True)
    print(f"  纯视频: {VIDEO_ONLY}", flush=True)
    print(f"  含配音+字幕: {FINAL_OUT}", flush=True)
    print(f"  SRT 字幕: {SRT_OUT}", flush=True)
    print(f"  原音正常: {BG_VOLUME_NORMAL:.0%} | 配音时压到: {BG_VOLUME_DUCKED:.0%}", flush=True)
    print(f"  TTS 播放速度: {tempo:.2f}x", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
