#!/usr/bin/env python3
"""
按 storyboard/shots.csv 自动调度 dreamina multimodal2video，下载到 exports/scenes/，最后 ffmpeg 拼接。

健壮性特性：
  - 断点续跑：已有且大于 256KB 的 mp4 跳过；state JSON 记录未完成的 submit_id 可恢复
  - 生成失败自动重试 4 级（侧面角度 → 前景遮挡 → 拉远景 → 去参考图 text2video），不改画风
  - 单镜彻底失败后标记 skipped 继续下一镜，拼接时用 2s 黑帧占位
  - run_json 捕获网络超时/非 JSON 输出，自动重试 3 次
  - curl 下载加 --retry + 校验文件大小
  - 提交前检查积分余额，不足时暂停等待
  - ffmpeg 拼接用 libx264 重编码消除 DTS 警告
  - 进度百分比 + 预估剩余 + 结束汇总

环境变量：
  SHORTDRAMA_MAX_WAIT    单任务最长等待秒数（默认 3600）
  SHORTDRAMA_POLL        轮询间隔秒数（默认 12）
  SHORTDRAMA_MODEL       seedance2.0fast（默认）或 seedance2.0
  SHORTDRAMA_MAX_RETRY   单镜最大重试次数（默认 3）
  SHORTDRAMA_MIN_CREDIT  最低积分阈值（默认 8）
  DREAMINA               CLI 路径（默认 ~/.local/bin/dreamina）
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOTS_CSV = ROOT / "storyboard" / "shots.csv"
SCENES_DIR = ROOT / "exports" / "scenes"
FINAL_OUT = ROOT / "exports" / "final" / "shortdrama_autogen_16x9.mp4"
STATE_PATH = SCENES_DIR / ".render_state.json"
DREAMINA = os.environ.get("DREAMINA", os.path.expanduser("~/.local/bin/dreamina"))

MAX_WAIT = int(os.environ.get("SHORTDRAMA_MAX_WAIT", "3600"))
POLL_INTERVAL = int(os.environ.get("SHORTDRAMA_POLL", "12"))
MIN_CREDIT = int(os.environ.get("SHORTDRAMA_MIN_CREDIT", "8"))
PARALLEL_SHOTS = int(os.environ.get("SHORTDRAMA_PARALLEL", "4"))
API_CONCURRENCY = int(os.environ.get("SHORTDRAMA_API_CONCURRENCY", "2"))
MIN_DURATION = 4
MAX_DURATION = 15
MIN_SKIP_BYTES = 256 * 1024
BLACK_PLACEHOLDER_SEC = 2

RETRY_STRATEGIES = [
    {
        "tag": "original",
        "prompt_suffix": "",
        "prefer_side_refs": False,
        "use_text2video": False,
    },
    {
        "tag": "side_angle",
        "prompt_suffix": ", shot from side angle, three-quarter rear view",
        "prefer_side_refs": True,
        "use_text2video": False,
    },
    {
        "tag": "pull_back",
        "prompt_suffix": ", camera pulled back slightly, characters occupy less than 50 percent of frame",
        "prefer_side_refs": False,
        "use_text2video": False,
    },
    {
        "tag": "text2video_same_style",
        "prompt_suffix": "",
        "prefer_side_refs": False,
        "use_text2video": True,
    },
]
MAX_RETRY = int(os.environ.get("SHORTDRAMA_MAX_RETRY", str(len(RETRY_STRATEGIES))))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(msg: str) -> None:
    print(msg, flush=True)


def load_state() -> dict:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"shots": {}}


_state_lock = threading.Lock()
_api_semaphore = threading.Semaphore(API_CONCURRENCY)


def save_state(st: dict) -> None:
    with _state_lock:
        SCENES_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def run_json(cmd: list[str], retries: int = 3, timeout: int = 120) -> dict:
    """Run a CLI command and parse JSON output, with retries and subprocess timeout."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            raw = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=timeout)
            return json.loads(raw)
        except subprocess.TimeoutExpired:
            last_err = RuntimeError(f"CLI timeout ({timeout}s): {' '.join(cmd[:3])}")
        except subprocess.CalledProcessError as e:
            last_err = RuntimeError(f"CLI exit {e.returncode}: {(e.output or '')[:500]}")
        except json.JSONDecodeError as e:
            last_err = RuntimeError(f"JSON parse error: {e}")
        if attempt < retries - 1:
            wait = 5 * (attempt + 1)
            log(f"  run_json retry {attempt+1}/{retries-1} in {wait}s ...")
            time.sleep(wait)
    raise last_err  # type: ignore[misc]


def clamp_duration(sec: float) -> int:
    return max(MIN_DURATION, min(MAX_DURATION, int(round(float(sec)))))


STYLE_RECIPE = (
    "thick black ink outlines 3px weight, "
    "flat cel-shaded coloring with 3 tone levels per surface: deep shadow, mid-tone, specular highlight, "
    "muted earth-tone palette limited to: ochre #C4955A, indigo #2C3E6B, vermillion #B33A2A, "
    "ink-black #1A1A1A, parchment-cream #F2E8D5, dusty teal #5B8A8A, "
    "subtle paper grain texture overlay on all surfaces, "
    "volumetric dusk lighting with warm amber key light from upper-left 45 degrees "
    "and cool blue-gray fill from lower-right, "
    "characters have angular jaw lines, narrow almond-shaped eyes, exaggerated brow ridges, "
    "stylized non-realistic proportions, non-photorealistic animated faces, "
    "no real human skin texture, "
)


SCENE_CONTEXT = {
    "A": (
        "ancient Chinese manor courtyard at dusk, south gate interior, "
        "partially set banquet tables, six dark-red wooden pillars along north corridor, "
        "weathered blue-gray #6B7B8D brick floor, vermillion #B33A2A lanterns upper-left, "
        "thin ground haze, "
    ),
    "B": (
        "ancient Chinese manor south gate entrance at dusk, "
        "six dark-red wooden pillars, vermillion #B33A2A lanterns warm amber glow, "
        "weathered blue-gray #6B7B8D brick floor, same courtyard as establishing shot, "
    ),
    "C": (
        "ancient Chinese manor courtyard full banquet, dozens of ochre #C4955A wooden tables, "
        "steaming dishes wine jars, vermillion #B33A2A lanterns warm amber key light upper-left, "
        "six dark-red pillars, cooking steam haze, blue-gray #6B7B8D brick floor, "
    ),
    "D": (
        "ancient Chinese manor north corridor main table area, "
        "six dark-red wooden pillars visible, ochre #C4955A banquet tables behind, "
        "vermillion #B33A2A lanterns, blue-gray #6B7B8D brick floor, "
        "cool blue tone gradually creeping in as scene darkens, "
    ),
}

CHARACTER_ANCHORS = {
    "tangseng": (
        "Tang Sanzang, slender Buddhist monk, ochre #C4955A weathered kasaya robes, "
        "parchment #F2E8D5 inner lining, wooden prayer beads, exhausted gentle eyes, "
        "angular jaw, narrow almond eyes, exaggerated brow ridges, "
    ),
    "wukong": (
        "Sun Wukong, monkey king, dusty-gold #B8963E golden fillet on head, "
        "ink-black #1A1A1A weathered warrior monk robes, "
        "right eye covered by dark fabric cloth band, faded mark around right eye, "
        "left eye dim gray-gold calm gaze, lean athletic build, "
        "angular jaw, narrow almond eyes, "
    ),
    "bajie": (
        "Zhu Bajie, pig-human hybrid, large pig ears and snout, burly body, "
        "vermillion #B33A2A worn half-open kasaya robes, ochre #C4955A sash, "
        "nine-tooth farming rake tool, stylized animated facial features, "
        "angular jaw, narrow almond eyes, "
    ),
    "lingji": (
        "Lingji Bodhisattva, serene androgynous face, ornate bodhisattva crown, "
        "indigo #2C3E6B layered sacred robes, dusty teal #5B8A8A ornamental necklace, "
        "holding a crystal wind-calming orb, subtle rim light, restrained holy aura, "
        "angular jaw, narrow almond eyes, "
    ),
}

SHOT_CHARACTERS: dict[str, list[str]] = {
    "A01": [],
    "A02": ["bajie", "wukong"],
    "A03": ["bajie"],
    "A04": ["wukong"],
    "A05": ["bajie", "tangseng"],
    "A06": ["tangseng"],
    "B01": ["lingji", "bajie"],
    "B02": ["lingji", "bajie"],
    "C01": [],
    "C02": [],
    "C03": [],
    "C04": [],
    "C05": ["tangseng"],
    "D01": ["tangseng", "lingji"],
    "D02": ["lingji"],
    "D03": ["lingji"],
    "D04": ["tangseng"],
    "D05": ["tangseng"],
    "D06": ["bajie", "tangseng"],
    "D07": ["wukong", "bajie"],
    "D08": ["wukong"],
    "D09": ["bajie", "wukong"],
    "D10": ["bajie"],
    "D10b": [],
}

# ---------------------------------------------------------------------------
# 180-degree rule: axis-of-action continuity constraints
# ---------------------------------------------------------------------------
# For each shot with 2+ characters or single-character reaction shots,
# define screen position (left/right), gaze direction (facing-left/right),
# and camera side to enforce consistent spatial continuity.
#
# Convention: camera always stays on the SOUTH side of the action line.
# Scene A axis: Bajie (screen-left, facing right) vs Wukong (screen-right, facing left)
# Scene A sub-axis A05-A06: Bajie (screen-left) vs Tang Sanzang (screen-right)
# Scene B axis: Bajie (screen-left) vs Lingji (screen-right, entering from right)
# Scene D axis: Tang Sanzang (screen-left) vs Lingji (screen-right)
# Scene D sub-axis D06-D10: Bajie (screen-left) vs others (screen-right)

AXIS_CONTINUITY: dict[str, str] = {
    "A02": "Bajie positioned screen-left facing right, Wukong screen-right facing left, camera on south side of action line, consistent left-right spatial relationship",
    "A03": "Bajie positioned screen-left facing right toward camera, consistent eyeline direction with previous shots",
    "A04": "Wukong positioned screen-right facing left, looking up toward screen-left where Bajie was, reverse angle matching A03 eyeline",
    "A05": "Bajie positioned screen-left facing right, Tang Sanzang blurred screen-right, camera stays on same south side, Bajie gestures toward screen-right",
    "A06": "Tang Sanzang positioned screen-right facing left toward where Bajie stood, reverse angle reaction shot matching A05 axis",
    "B01": "Lingji enters from screen-right backlit, Bajie screen-left turning right to face Lingji, camera on south side",
    "B02": "over-the-shoulder from Bajie screen-left looking right at Lingji screen-right, camera stays on south side same as B01, consistent spatial layout",
    "C05": "Tang Sanzang facing slightly screen-right toward the banquet crowd, consistent with establishing shot C01 geography",
    "D01": "over-the-shoulder from Tang Sanzang screen-left looking right at Lingji screen-right, six pillars behind, camera on south side of action line",
    "D02": "Lingji positioned screen-right facing left toward Tang Sanzang off-screen-left, consistent with D01 reverse angle",
    "D03": "Lingji still screen-right facing left, same axis as D01-D02, camera does not cross the line",
    "D04": "Tang Sanzang screen-left facing right toward Lingji off-screen-right, reverse angle reaction matching D02-D03 axis",
    "D05": "Tang Sanzang screen-left facing right, same axis as D04, eyeline directed screen-right toward Lingji",
    "D06": "Bajie screen-left facing right, Tang Sanzang blurred screen-right, new sub-axis but camera stays on south side",
    "D07": "Wukong enters from screen-right rushing toward Bajie screen-left, consistent with D06 spatial layout, camera stays on south side",
    "D08": "Wukong screen-right facing left, reverse angle CU matching D07, eyeline toward Bajie off-screen-left",
    "D09": "Bajie screen-left facing right, Wukong screen-right facing left, consistent with D07-D08 axis, camera on south side",
    "D10": "Bajie screen-left facing slightly right, same axis as D09, emotional closeup maintaining screen position",
}


def build_prompt(row: dict, suffix: str = "") -> str:
    """5-layer structured prompt: Style -> Scene -> Characters -> Axis Continuity -> Shot specifics."""
    scene = row["scene"].strip()
    shot_id = row["shot_id"].strip()
    lens = row["lens"].strip()
    action = row["action_summary"].strip()

    # Layer 1: Style Recipe (identical for every shot)
    layer1 = STYLE_RECIPE

    # Layer 2: Scene Context (same within a scene)
    layer2 = SCENE_CONTEXT.get(scene, "")

    # Layer 3: Character Anchors (only for characters in this shot)
    chars = SHOT_CHARACTERS.get(shot_id, [])
    layer3 = " ".join(CHARACTER_ANCHORS.get(c, "") for c in chars)

    # Layer 4: 180-degree rule axis continuity
    axis = AXIS_CONTINUITY.get(shot_id, "")
    layer4_axis = f"CONTINUITY RULE: {axis}, " if axis else ""

    # Layer 5: Shot-specific direction
    emotion = row.get("emotion", "").strip()
    dof = row.get("depth_of_field", "").strip()
    cam = row.get("camera_move", "").strip()

    layer5_parts = [f"shot type {lens}"]
    if emotion:
        layer5_parts.append(f"emotional tone: {emotion}")
    if dof:
        layer5_parts.append(dof)
    if cam:
        layer5_parts.append(f"camera: {cam}")
    layer5_parts.append(action)
    layer5_parts.append("no subtitles, no Chinese text burned into frame, no watermark")
    layer5 = ", ".join(layer5_parts)

    prompt = f"{layer1}{layer2}{layer3}{layer4_axis}{layer5}"
    if suffix:
        prompt += suffix
    return prompt


def scene_filename(scene: str, shot_id: str) -> str:
    return f"{scene}_{shot_id}.mp4"


# ---------------------------------------------------------------------------
# Credit check
# ---------------------------------------------------------------------------

def check_credit() -> int:
    """Return total_credit; 0 on error."""
    try:
        j = run_json([DREAMINA, "user_credit"])
        return int(j.get("total_credit", 0))
    except Exception:
        return 0


def ensure_credit() -> None:
    """Block until credit >= MIN_CREDIT."""
    credit = check_credit()
    if credit >= MIN_CREDIT:
        return
    log(f"⚠ 积分不足 ({credit} < {MIN_CREDIT})，等待充值后按 Enter 继续 ...")
    while True:
        try:
            input()
        except EOFError:
            time.sleep(30)
        credit = check_credit()
        if credit >= MIN_CREDIT:
            log(f"  积分已恢复: {credit}")
            return
        log(f"  仍不足 ({credit})，继续等待 ...")


# ---------------------------------------------------------------------------
# Intelligent reference image selection
# ---------------------------------------------------------------------------

SCENE_ESTABLISHING: dict[str, str] = {
    "A": "refs/gaolaozhuang/gate_south.png",
    "B": "refs/gaolaozhuang/gate_south.png",
    "C": "refs/gaolaozhuang/establishing_wide.png",
    "D": "refs/gaolaozhuang/establishing_wide.png",
}


def _is_scene_ref(p: Path) -> bool:
    return "gaolaozhuang" in str(p)


def _dedup_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p.resolve())
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def select_refs(row: dict) -> list[Path]:
    """按镜头类型智能挑选参考图。

    规则：
      CU/MCU  → 只传角色参考图（面部一致性最重要，背景无关）
      ELS/WIDE → 场景参考图优先，角色最多 1 张
      MLS/OTS/2shot → 场景参考 + 角色参考混合
      INSERT  → 场景参考 + 最多 1 张道具/角色
    """
    lens = row["lens"].strip()
    scene = row["scene"].strip()
    bundle = row["ref_bundle"].strip()
    raw_refs = [ROOT / x.strip() for x in bundle.split(";") if x.strip()]
    existing = [p for p in raw_refs if p.is_file()]

    char_refs = [p for p in existing if not _is_scene_ref(p)]
    bundle_scene_refs = [p for p in existing if _is_scene_ref(p)]

    est_rel = SCENE_ESTABLISHING.get(scene, "")
    est_ref = ROOT / est_rel if est_rel else None
    est_ok = est_ref and est_ref.is_file() and est_ref.stat().st_size > 5000

    scene_pool: list[Path] = []
    if est_ok:
        scene_pool.append(est_ref)
    scene_pool += bundle_scene_refs

    if lens in ("CU", "MCU"):
        refs = _dedup_paths(char_refs)[:2]
        if not refs:
            refs = _dedup_paths(scene_pool)[:1]
        return refs
    elif lens in ("ELS", "WIDE"):
        return _dedup_paths(scene_pool + char_refs[:1])[:3]
    elif lens == "INSERT":
        return _dedup_paths(scene_pool[:1] + char_refs[:1])[:2]
    else:  # MLS, OTS, 2shot
        return _dedup_paths(scene_pool[:1] + char_refs[:2])[:3]


# ---------------------------------------------------------------------------
# Submit / wait / download
# ---------------------------------------------------------------------------

def submit_multimodal(images: list[Path], prompt: str, duration: int) -> str:
    cmd: list[str] = [DREAMINA, "multimodal2video"]
    for p in images:
        cmd += ["--image", str(p.resolve())]
    cmd += [
        "--prompt", prompt,
        "--duration", str(duration),
        "--ratio", "16:9",
        "--video_resolution", "720p",
        "--model_version", os.environ.get("SHORTDRAMA_MODEL", "seedance2.0fast"),
        "--poll", "0",
    ]
    j = run_json(cmd)
    sid = j.get("submit_id")
    if not sid:
        raise RuntimeError(f"submit failed: {j}")
    return sid


def submit_text2video(prompt: str, duration: int) -> str:
    """Fallback: no reference images, pure text-to-video."""
    cmd = [
        DREAMINA, "text2video",
        "--prompt", prompt,
        "--duration", str(duration),
        "--ratio", "16:9",
        "--video_resolution", "720p",
        "--model_version", os.environ.get("SHORTDRAMA_MODEL", "seedance2.0fast"),
        "--poll", "0",
    ]
    j = run_json(cmd)
    sid = j.get("submit_id")
    if not sid:
        raise RuntimeError(f"text2video submit failed: {j}")
    return sid


class GenerationFailed(Exception):
    """Raised when gen_status == 'fail'."""
    def __init__(self, result: dict):
        self.result = result
        super().__init__(result.get("fail_reason", "unknown"))


SHOT_TIMEOUT = int(os.environ.get("SHORTDRAMA_SHOT_TIMEOUT", "600"))


def wait_result(submit_id: str) -> dict:
    deadline = time.time() + SHOT_TIMEOUT
    poll_count = 0
    while time.time() < deadline:
        try:
            j = run_json([DREAMINA, "query_result", f"--submit_id={submit_id}"], timeout=60)
        except Exception as e:
            log(f"    poll {submit_id[:8]} 查询出错: {e}")
            time.sleep(POLL_INTERVAL)
            continue
        status = j.get("gen_status")
        poll_count += 1
        if poll_count % 5 == 0:
            elapsed = int(time.time() - (deadline - SHOT_TIMEOUT))
            log(f"    poll {submit_id[:8]} | status={status} | {elapsed}s elapsed")
        if status == "success":
            return j
        if status == "fail":
            raise GenerationFailed(j)
        time.sleep(POLL_INTERVAL)
    raise TimeoutError(f"timeout ({SHOT_TIMEOUT}s) waiting for {submit_id[:12]}")


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        subprocess.run(
            ["curl", "-fsSL", "--retry", "3", "--retry-delay", "5", "-o", str(dest), url],
            check=True,
        )
        if dest.is_file() and dest.stat().st_size >= MIN_SKIP_BYTES:
            return
        log(f"  download too small ({dest.stat().st_size if dest.exists() else 0}B), retry {attempt+1}")
        if dest.exists():
            dest.unlink()
        time.sleep(3)
    raise RuntimeError(f"download failed after retries: {url}")


# ---------------------------------------------------------------------------
# Per-shot pipeline with retry + fallback
# ---------------------------------------------------------------------------

def pick_refs_for_retry(images: list[Path], prefer_side: bool) -> list[Path]:
    """Reorder refs: if prefer_side, put side/three_quarter views first and drop front views."""
    if not prefer_side or not images:
        return images
    side = [p for p in images if "side" in p.stem or "three_quarter" in p.stem]
    rest = [p for p in images if "front" not in p.stem and p not in side]
    front = [p for p in images if "front" in p.stem]
    reordered = side + rest + front
    if side:
        return reordered[:max(len(images) - 1, 1)]
    return reordered


def try_generate_shot(
    row: dict, images: list[Path], dur: int, st: dict, key: str, out_mp4: Path
) -> bool:
    """Attempt generation with escalating bypass strategies. Returns True on success."""
    retries_log: list[dict] = []
    strategies = RETRY_STRATEGIES[:MAX_RETRY]

    for attempt, strat in enumerate(strategies):
        tag = strat["tag"]
        suffix = strat["prompt_suffix"]
        use_t2v = strat["use_text2video"]
        prefer_side = strat["prefer_side_refs"]
        prompt = build_prompt(row, suffix)
        refs = pick_refs_for_retry(images, prefer_side) if not use_t2v else []

        # 信号量控制 API 并发——避免超出即梦同时处理上限
        with _api_semaphore:
            log(f"  [{tag}] attempt {attempt+1}/{len(strategies)}: {'text2video' if use_t2v else f'multimodal2video ({len(refs)} refs)'}")
            try:
                ensure_credit()
                if use_t2v or not refs:
                    sid = submit_text2video(prompt, dur)
                else:
                    sid = submit_multimodal(refs, prompt, dur)
            except Exception as e:
                retries_log.append({"attempt": attempt, "tag": tag, "error": str(e), "ts": int(time.time())})
                log(f"  submit error [{tag}]: {e}")
                time.sleep(5)
                continue

            with _state_lock:
                st.setdefault("shots", {})[key] = {
                    "submit_id": sid,
                    "out": str(out_mp4),
                    "started_at": int(time.time()),
                    "attempt": attempt,
                    "tag": tag,
                }
            save_state(st)

            try:
                j = wait_result(sid)
            except GenerationFailed as e:
                reason = e.result.get("fail_reason", "unknown")
                retries_log.append({"attempt": attempt, "tag": tag, "submit_id": sid, "fail_reason": reason, "ts": int(time.time())})
                log(f"  generation failed [{tag}]: {reason}")
                time.sleep(3)
                continue
            except Exception as e:
                retries_log.append({"attempt": attempt, "tag": tag, "submit_id": sid, "error": str(e), "ts": int(time.time())})
                log(f"  wait error [{tag}]: {e}")
                time.sleep(5)
                continue

        # 信号量外：下载不占 API 槽位
        vids = (j.get("result_json") or {}).get("videos") or []
        if not vids:
            retries_log.append({"attempt": attempt, "tag": tag, "submit_id": sid, "error": "no videos", "ts": int(time.time())})
            log(f"  no video [{tag}]")
            continue

        try:
            download(vids[0]["video_url"], out_mp4)
        except Exception as e:
            retries_log.append({"attempt": attempt, "tag": tag, "submit_id": sid, "error": f"download: {e}", "ts": int(time.time())})
            log(f"  download failed [{tag}]: {e}")
            continue

        with _state_lock:
            st["shots"][key] = {
                "submit_id": sid,
                "out": str(out_mp4),
                "started_at": st["shots"][key]["started_at"],
                "bytes": out_mp4.stat().st_size,
                "done_at": int(time.time()),
                "attempt": attempt,
                "tag": tag,
                "retries": retries_log if retries_log else None,
                "credit_count": j.get("credit_count"),
            }
        save_state(st)
        return True

    with _state_lock:
        st.setdefault("shots", {})[key] = {
            "out": str(out_mp4),
            "skipped": True,
            "retries": retries_log,
            "ts": int(time.time()),
        }
    save_state(st)
    return False


# ---------------------------------------------------------------------------
# ffmpeg concat with re-encode
# ---------------------------------------------------------------------------

def generate_black_placeholder(dest: Path) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=black:s=1280x720:d={BLACK_PLACEHOLDER_SEC}:r=24",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo",
            "-t", str(BLACK_PLACEHOLDER_SEC),
            "-c:v", "libx264", "-crf", "23", "-preset", "ultrafast",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )


CROSSFADE_SEC = 0.5
VIGNETTE_FILTER = "vignette=angle=PI/5:mode=forward"
COLOR_GRADE_FILTER = "eq=contrast=1.1:saturation=0.85:gamma=0.95"


def concat_with_post(clips: list[tuple[Path, bool]], output: Path) -> None:
    """拼接所有片段，场间加交叉溶解，全局加色彩统一和暗角。

    clips: [(path, is_scene_boundary_before_this)] — is_scene_boundary 表示这一段前面是换场
    """
    if not clips:
        return

    if len(clips) == 1:
        vf = f"fps=24,format=yuv420p,{COLOR_GRADE_FILTER},{VIGNETTE_FILTER}"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(clips[0][0]),
             "-vf", vf, "-c:v", "libx264", "-crf", "18", "-preset", "fast",
             "-c:a", "aac", "-b:a", "128k", str(output)],
            check=True, capture_output=True,
        )
        return

    filter_parts = []
    input_args = []
    n = len(clips)

    for i, (p, _) in enumerate(clips):
        input_args += ["-i", str(p)]

    # 每个输入流先统一帧率和像素格式、加色彩校正和暗角
    for i in range(n):
        filter_parts.append(
            f"[{i}:v]fps=24,scale=1280:720:force_original_aspect_ratio=decrease,"
            f"pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p,"
            f"{COLOR_GRADE_FILTER},{VIGNETTE_FILTER}[v{i}]"
        )

    # 逐段拼接，在场间边界加 crossfade
    current = "v0"
    for i in range(1, n):
        _, is_boundary = clips[i]
        if is_boundary:
            out_label = f"cf{i}"
            filter_parts.append(
                f"[{current}][v{i}]xfade=transition=fade:duration={CROSSFADE_SEC}:offset=0[{out_label}]"
            )
            current = out_label
        else:
            out_label = f"ct{i}"
            filter_parts.append(
                f"[{current}][v{i}]concat=n=2:v=1:a=0[{out_label}]"
            )
            current = out_label

    # 音频：直接拼接所有
    audio_parts = "".join(f"[{i}:a]" for i in range(n))
    audio_label = "aout"
    filter_parts.append(f"{audio_parts}concat=n={n}:v=0:a=1[{audio_label}]")

    filter_complex = ";\n".join(filter_parts)

    cmd = ["ffmpeg", "-y"] + input_args + [
        "-filter_complex", filter_complex,
        "-map", f"[{current}]", "-map", f"[{audio_label}]",
        "-c:v", "libx264", "-crf", "18", "-preset", "fast",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest",
        str(output),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def concat_simple_with_grading(file_list: Path, output: Path) -> None:
    """简化拼接备选方案——当 filter_complex 因片段过多失败时使用。
    先用 concat 协议拼接，再统一加色彩校正和暗角。"""
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(file_list),
            "-vf", f"fps=24,format=yuv420p,{COLOR_GRADE_FILTER},{VIGNETTE_FILTER}",
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            "-c:a", "aac", "-b:a", "128k",
            str(output),
        ],
        check=True,
    )


# ---------------------------------------------------------------------------
# Progress helpers
# ---------------------------------------------------------------------------

def fmt_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    return f"{m}m{s:02d}s"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def process_one_shot(
    idx: int, total: int, row: dict, st: dict, t_start: float
) -> tuple[str, Path, str, bool]:
    """处理单个镜头：跳过已有 / 恢复中断 / 新建生成。线程安全。"""
    scene = row["scene"].strip()
    shot_id = row["shot_id"].strip()
    name = scene_filename(scene, shot_id)
    out_mp4 = SCENES_DIR / name
    key = f"{scene}/{shot_id}"
    shot_t0 = time.time()

    elapsed = time.time() - t_start
    log(f"[{idx+1}/{total}] {key} | elapsed {fmt_duration(elapsed)}")

    # -- 跳过已有 --
    if out_mp4.is_file() and out_mp4.stat().st_size >= MIN_SKIP_BYTES:
        log(f"  跳过已有 {out_mp4.name}")
        return name, out_mp4, scene, True

    # -- 恢复中断的任务（限时，超时则清理后重新提交） --
    prev = st.get("shots", {}).get(key)
    if prev and prev.get("submit_id") and not prev.get("done_at") and not prev.get("skipped"):
        sid = prev["submit_id"]
        age = int(time.time()) - prev.get("started_at", 0)
        if age > SHOT_TIMEOUT:
            log(f"  旧任务 {sid[:8]} 已超时 ({age}s)，清理后重新提交")
        else:
            log(f"  恢复等待 {sid[:8]} (已等 {age}s)")
            with _api_semaphore:
                try:
                    j = wait_result(sid)
                    vids = (j.get("result_json") or {}).get("videos") or []
                    if vids:
                        download(vids[0]["video_url"], out_mp4)
                        with _state_lock:
                            st.setdefault("shots", {})[key] = {
                                **prev,
                                "bytes": out_mp4.stat().st_size,
                                "done_at": int(time.time()),
                            }
                        save_state(st)
                        log(f"  恢复完成 {out_mp4.name} ({fmt_duration(time.time() - shot_t0)})")
                        return name, out_mp4, scene, True
                except Exception as e:
                    log(f"  恢复失败，重新提交: {e}")

    # -- 准备参考图 --
    images = select_refs(row)
    if not images:
        log(f"  警告: {key} 无可用参考图")

    dur = clamp_duration(row["duration_sec"])

    # -- 带重试的生成 --
    ok = try_generate_shot(row, images, dur, st, key, out_mp4)
    shot_elapsed = time.time() - shot_t0

    if ok:
        log(f"  完成 {out_mp4.name} ({fmt_duration(shot_elapsed)})")
    else:
        log(f"  跳过 {key}（{MAX_RETRY} 次重试后失败，{fmt_duration(shot_elapsed)}）")

    return name, out_mp4, scene, ok


def main() -> int:
    if not SHOTS_CSV.is_file():
        log(f"missing {SHOTS_CSV}")
        return 1

    rows = list(csv.DictReader(SHOTS_CSV.read_text(encoding="utf-8").splitlines()))
    total = len(rows)
    st = load_state()
    skipped: list[str] = []
    success_count = 0
    skip_count = 0
    t_start = time.time()

    log(f"=== 短剧调度启动 | {total} 镜 | 并发={PARALLEL_SHOTS} | model={os.environ.get('SHORTDRAMA_MODEL','seedance2.0fast')} ===")

    # -- 并行处理所有镜头 --
    order: list[tuple[str, Path, str]] = []  # 按原始顺序，最终拼接用
    results: dict[int, tuple[str, Path, str, bool]] = {}

    with ThreadPoolExecutor(max_workers=PARALLEL_SHOTS) as pool:
        futures = {
            pool.submit(process_one_shot, idx, total, row, st, t_start): idx
            for idx, row in enumerate(rows)
        }
        for f in as_completed(futures):
            idx = futures[f]
            try:
                name, out_mp4, scene, ok = f.result()
                results[idx] = (name, out_mp4, scene, ok)
                if ok:
                    success_count += 1
                else:
                    skip_count += 1
                    key = f"{rows[idx]['scene'].strip()}/{rows[idx]['shot_id'].strip()}"
                    skipped.append(key)
            except Exception as e:
                row = rows[idx]
                key = f"{row['scene'].strip()}/{row['shot_id'].strip()}"
                log(f"  异常 {key}: {e}")
                skip_count += 1
                skipped.append(key)
                name = scene_filename(row["scene"].strip(), row["shot_id"].strip())
                out_mp4 = SCENES_DIR / name
                results[idx] = (name, out_mp4, row["scene"].strip(), False)

    # 按原始镜头顺序重建 order
    for idx in range(total):
        name, out_mp4, scene, _ = results[idx]
        order.append((name, out_mp4, scene))

    # -- write skip report --
    if skipped:
        skip_file = SCENES_DIR / "SKIPPED.txt"
        skip_file.write_text("\n".join(skipped) + "\n", encoding="utf-8")
        log(f"skipped shots written to {skip_file}")

    # -- 准备拼接列表（跳过的镜头用黑帧占位） --
    FINAL_OUT.parent.mkdir(parents=True, exist_ok=True)
    black_path = SCENES_DIR / "_black_placeholder.mp4"
    if skipped and not black_path.is_file():
        log("生成黑帧占位 ...")
        generate_black_placeholder(black_path)

    # 构建拼接片段列表，标记场间边界
    clips: list[tuple[Path, bool]] = []  # (path, 是否前面换场)
    prev_scene = ""
    for name, p, sc in order:
        is_boundary = (sc != prev_scene and prev_scene != "")
        if p.is_file() and p.stat().st_size >= MIN_SKIP_BYTES:
            clips.append((p, is_boundary))
        elif black_path.is_file():
            clips.append((black_path, is_boundary))
        else:
            log(f"  缺失且无占位: {name}，跳过")
        prev_scene = sc

    if not clips:
        log("没有可拼接的片段")
        return 1

    scene_boundaries = sum(1 for _, b in clips if b)
    log(f"拼接 {len(clips)} 个片段 -> {FINAL_OUT.name}")
    log(f"  场间交叉溶解: {scene_boundaries} 处 ({CROSSFADE_SEC}s)")
    log(f"  全局色彩校正: contrast=1.1 sat=0.85 gamma=0.95")
    log(f"  暗角遮罩: vignette angle=PI/5")

    # 尝试高级拼接（带 crossfade），片段过多时降级为简单拼接
    try:
        concat_with_post(clips, FINAL_OUT)
    except Exception as e:
        log(f"高级拼接失败 ({e})，降级为简单拼接 + 色彩校正 ...")
        list_path = SCENES_DIR / "concat_shortdrama.txt"
        lines = [f"file '{p.name}'" for p, _ in clips]
        list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            concat_simple_with_grading(list_path, FINAL_OUT)
        except Exception as e2:
            log(f"简单拼接也失败: {e2}")
            return 1

    # -- 音视频合成 --
    NARRATION_MP3 = ROOT / "audio" / "full_narration.mp3"
    FINAL_WITH_AUDIO = FINAL_OUT.parent / "shortdrama_final.mp4"

    if NARRATION_MP3.is_file() and NARRATION_MP3.stat().st_size > 0:
        log(f"检测到配音音轨: {NARRATION_MP3.name} ({NARRATION_MP3.stat().st_size} bytes)")
        log(f"合成音视频 -> {FINAL_WITH_AUDIO.name} ...")
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-i", str(FINAL_OUT),
                    "-i", str(NARRATION_MP3),
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "128k",
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-shortest",
                    str(FINAL_WITH_AUDIO),
                ],
                check=True, capture_output=True,
            )
            log(f"最终成片: {FINAL_WITH_AUDIO} ({FINAL_WITH_AUDIO.stat().st_size} bytes)")
        except Exception as e:
            log(f"音视频合成失败: {e}")
            log(f"纯视频仍可用: {FINAL_OUT}")
    else:
        log(f"未找到配音音轨 ({NARRATION_MP3})，跳过音视频合成")
        log(f"提示: 先运行 python3 -u scripts/generate_tts.py 生成配音")

    # -- 汇总 --
    total_elapsed = time.time() - t_start
    log("=" * 60)
    log(f"完成 | 成功 {success_count}/{total} | 跳过 {skip_count}/{total}")
    log(f"总耗时: {fmt_duration(total_elapsed)}")
    log(f"纯视频: {FINAL_OUT}")
    if FINAL_WITH_AUDIO.is_file():
        log(f"含配音: {FINAL_WITH_AUDIO}")
    if skipped:
        log(f"跳过的镜头: {', '.join(skipped)}")
        log("提示: 删除对应 mp4 或 state 条目后重跑可单独重试")
    log("=" * 60)

    return 0 if skip_count == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
