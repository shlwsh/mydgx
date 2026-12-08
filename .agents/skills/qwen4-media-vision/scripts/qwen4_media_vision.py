#!/usr/bin/env python3
"""
Standalone Qwen4 Multimodal Vision CLI for Images & Videos.

Zero mandatory third-party dependencies (Python 3.9+ stdlib core).
Optional enhancements auto-detected at runtime:
  - Pillow (PIL): image resizing, animated GIF/WebP decoding, contact-sheet mode
  - ffmpeg / ffprobe (or opencv-python / PyAV): MP4/MOV/MKV/WebM/AVI frame extraction

Supports:
  - Single image, single video/animated GIF, or recursive media directory
  - Automatic proxy bypass for LAN/local endpoints & multi-subnet endpoint probing
  - Content-addressed SHA-256 disk caching (per-image, per-frame, and per-video)
  - Tolerant JSON repair for local LLM outputs & automatic QA flagging
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "qwen4-media-vision/1"
PROMPT_VERSION = "v1"

DEFAULT_ENDPOINT = "http://172.19.49.159:11435/v1"
FALLBACK_ENDPOINTS = (
    "http://172.19.49.159:11435/v1",  # Wi-Fi LAN
    "http://192.168.100.11:11435/v1",  # Wired LAN
    "http://127.0.0.1:11435/v1",       # Local host
)
DEFAULT_MODEL = "qwen4:35b-a3b-q4_K_M"
DEFAULT_API_KEY = "ollama"
DEFAULT_MAX_EDGE = 1280
DEFAULT_MIN_EDGE = 64
DEFAULT_TIMEOUT_SEC = 180
DEFAULT_MAX_FRAMES = 6
MAX_REQUEST_RAW_BYTES = 23 * 1024 * 1024  # 23 MiB raw (<32 MiB proxy limit after base64)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
ANIMATED_IMAGE_EXTS = {".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".wmv"}
ALL_MEDIA_EXTS = IMAGE_EXTS | ANIMATED_IMAGE_EXTS | VIDEO_EXTS

VALID_CATEGORIES = {
    "ui-screenshot",
    "arch-diagram",
    "data-chart",
    "slide-cover",
    "slide-content",
    "photo",
    "document",
    "video-frame",
    "video-contact-sheet",
    "decorative",
    "other",
}

DEFAULT_IMAGE_PROMPT = (
    "请仔细分析这张图片，并严格只返回一个合法的 JSON 对象（不要加 Markdown 代码块或任何额外解释），"
    "包含以下字段：\n"
    '- "category": 从 ["ui-screenshot","arch-diagram","data-chart","slide-cover","slide-content",'
    '"photo","document","video-frame","decorative","other"] 中选一项；\n'
    '- "summary": 一句简洁准确的中文摘要（说明主体内容与核心信息）；\n'
    '- "keyElements": 最多 8 个关键视觉元素或模块名称组成的字符串数组；\n'
    '- "ocrText": 图片中清晰可见的主要文字内容（按阅读顺序摘录，无文字留空字符串）；\n'
    '- "containsSensitiveInfo": 布尔值，是否包含真实患者姓名、身份证号、手机号、真实病历号、密钥/密码等敏感信息；\n'
    '- "sensitiveNote": 若 containsSensitiveInfo 为 true，简述敏感项与位置，否则留空字符串。'
)

DEFAULT_CONTACT_SHEET_PROMPT = (
    "这是一张按时间顺序拼接的视频关键帧网格图（每帧左上角标注了时间戳 MM:SS.s）。"
    "请结合全部关键帧分析视频内容，并严格只返回一个合法的 JSON 对象（不要加 Markdown 代码块）：\n"
    '- "category": 固定填写 "video-contact-sheet"；\n'
    '- "summary": 1-2 句中文总结整段视频的主题、场景演变与核心结果；\n'
    '- "keyElements": 最多 10 个视频中出现的关键主体、界面、动作或事件；\n'
    '- "ocrText": 视频画面中出现的关键字幕、标题、界面文字或报错信息汇总；\n'
    '- "timeline": 字符串数组，按时间顺序用 "MM:SS.s - 事件描述" 概括各关键帧变化；\n'
    '- "containsSensitiveInfo": 布尔值，画面中是否暴露真实个人隐私、手机号、证件号、账号密码或密钥；\n'
    '- "sensitiveNote": 如有敏感信息说明对应时间戳与内容，否则留空字符串。'
)

DEFAULT_VIDEO_SYNTHESIS_PROMPT = (
    "以下是一段视频按时间顺序抽帧并由视觉模型逐帧解析的结果。"
    "请综合全部时间点信息，严格只返回一个合法的 JSON 对象（不要加 Markdown 代码块）：\n"
    '- "summary": 1-2 句中文总结整段视频的主题、关键过程与最终状态；\n'
    '- "keyEvents": 最多 8 个关键事件或画面转折点组成的字符串数组；\n'
    '- "ocrHighlights": 视频中最重要的文字、标题、指标或报错摘录（字符串数组，最多 8 条）；\n'
    '- "containsSensitiveInfo": 布尔值，任一帧是否包含敏感隐私或凭证信息；\n'
    '- "sensitiveNote": 如有敏感信息简述对应时间点与内容，否则留空字符串。'
)


def _try_import_pil() -> Any:
    try:
        from PIL import Image, ImageDraw, ImageSequence  # type: ignore
        return Image, ImageDraw, ImageSequence
    except Exception:
        return None


def normalize_base_url(raw: Optional[str]) -> str:
    val = (raw or "").strip() or DEFAULT_ENDPOINT
    val = re.sub(r"/chat/completions/?$", "", val, flags=re.I)
    val = re.sub(r"/models/?$", "", val, flags=re.I)
    val = val.rstrip("/")
    if not val.endswith("/v1"):
        val = f"{val}/v1"
    return val


def resolve_endpoint(explicit: Optional[str] = None) -> str:
    raw = (
        explicit
        or os.environ.get("QWEN4_VISION_ENDPOINT")
        or os.environ.get("PPT_VISION_BASE_URL")
        or DEFAULT_ENDPOINT
    )
    return normalize_base_url(raw)


def resolve_model(explicit: Optional[str] = None) -> str:
    return (
        (explicit or "").strip()
        or os.environ.get("QWEN4_VISION_MODEL", "").strip()
        or os.environ.get("PPT_VISION_MODEL", "").strip()
        or DEFAULT_MODEL
    )


def resolve_api_key(explicit: Optional[str] = None) -> str:
    return (
        (explicit or "").strip()
        or os.environ.get("QWEN4_VISION_API_KEY", "").strip()
        or os.environ.get("PPT_VISION_API_KEY", "").strip()
        or DEFAULT_API_KEY
    )


def resolve_cache_dir(explicit: Optional[str] = None, cwd: Optional[Path] = None) -> Path:
    base = cwd or Path.cwd()
    raw = (explicit or "").strip() or os.environ.get("QWEN4_VISION_CACHE_DIR", "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else (base / p).resolve()
    return (base / ".cache" / "qwen4-media-vision").resolve()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def make_cache_key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    api_key: str = DEFAULT_API_KEY,
    timeout: int = DEFAULT_TIMEOUT_SEC,
) -> Dict[str, Any]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    # Bypass system HTTP(S) proxy for direct LAN/local access
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def check_endpoint(
    endpoint: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: int = 8,
) -> Dict[str, Any]:
    base = resolve_endpoint(endpoint)
    mdl = resolve_model(model)
    key = resolve_api_key(api_key)
    t0 = time.monotonic()
    try:
        res = _http_json(f"{base}/models", method="GET", api_key=key, timeout=timeout)
        models = [str(m.get("id", "")) for m in res.get("data", []) if isinstance(m, dict) and m.get("id")]
        found = mdl in models
        return {
            "ok": found or bool(models),
            "endpoint": base,
            "model": mdl,
            "modelFound": found,
            "availableModels": models,
            "durationMs": int((time.monotonic() - t0) * 1000),
            "error": None if found else (f"Model '{mdl}' not in available list" if models else "No models returned"),
        }
    except Exception as exc:
        return {
            "ok": False,
            "endpoint": base,
            "model": mdl,
            "modelFound": False,
            "availableModels": [],
            "durationMs": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }


def auto_discover_endpoint(
    preferred: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    candidates: List[str] = []
    first = resolve_endpoint(preferred)
    candidates.append(first)
    for ep in FALLBACK_ENDPOINTS:
        norm = normalize_base_url(ep)
        if norm not in candidates:
            candidates.append(norm)
    last_res: Dict[str, Any] = {}
    for ep in candidates:
        res = check_endpoint(ep, model=model, api_key=api_key, timeout=5)
        last_res = res
        if res.get("ok") and res.get("modelFound"):
            return ep, res
    return first, last_res


def repair_malformed_vision_json(raw: str) -> str:
    repaired = re.sub(
        r'(\]|"|\}|true|false|null|\d)\s*(?:\r?\n)+\s*'
        r'("(?:category|summary|keyElements|keyEvents|ocrText|ocrSample|ocrHighlights|timeline|'
        r'containsSensitiveInfo|sensitiveNote)"\s*:)',
        r"\1,\n\2",
        raw,
    )
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    return repaired


def _regex_recover_fields(raw: str) -> Optional[Dict[str, Any]]:
    cat_m = re.search(r'"category"\s*:\s*"([^"]+)"', raw)
    sum_m = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)
    if not cat_m and not sum_m:
        return None
    ocr_m = re.search(r'"(?:ocrText|ocrSample)"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)
    sens_m = re.search(r'"containsSensitiveInfo"\s*:\s*(true|false)', raw, flags=re.I)
    note_m = re.search(r'"sensitiveNote"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)

    def _unesc(s: str) -> str:
        try:
            return str(json.loads(f'"{s}"'))
        except Exception:
            return s.replace("\\n", "\n").replace('\\"', '"')

    return {
        "category": cat_m.group(1) if cat_m else "other",
        "summary": _unesc(sum_m.group(1)) if sum_m else "(部分解析恢复)",
        "keyElements": [],
        "ocrText": _unesc(ocr_m.group(1)) if ocr_m else "",
        "containsSensitiveInfo": (sens_m.group(1).lower() == "true") if sens_m else False,
        "sensitiveNote": _unesc(note_m.group(1)) if note_m else "",
    }


def parse_vision_json(raw_text: str, default_category: str = "other") -> Dict[str, Any]:
    trimmed = raw_text.strip()
    unfenced = re.sub(r"^```(?:json)?\s*", "", trimmed, flags=re.I)
    unfenced = re.sub(r"\s*```$", "", unfenced).strip()

    candidate = unfenced
    if not candidate.startswith("{"):
        i, j = candidate.find("{"), candidate.rfind("}")
        if i >= 0 and j > i:
            candidate = candidate[i : j + 1]

    parsed: Optional[Dict[str, Any]] = None
    for attempt in (candidate, repair_malformed_vision_json(candidate)):
        try:
            obj = json.loads(attempt)
            if isinstance(obj, dict):
                parsed = obj
                break
        except Exception:
            continue
    if parsed is None:
        parsed = _regex_recover_fields(candidate)

    if parsed is None:
        return {
            "category": default_category,
            "summary": trimmed[:240] or "(无解析输出)",
            "keyElements": [],
            "ocrText": trimmed[:600],
            "containsSensitiveInfo": False,
            "sensitiveNote": "",
            "parseFallback": True,
        }

    raw_cat = str(parsed.get("category", default_category)).strip().lower()
    category = raw_cat if raw_cat in VALID_CATEGORIES else default_category
    summary = str(parsed.get("summary", "")).strip() or "(无摘要)"
    key_els = parsed.get("keyElements") or parsed.get("keyEvents") or []
    key_elements = [str(x).strip() for x in key_els if str(x).strip()][:12] if isinstance(key_els, list) else []
    ocr_val = parsed.get("ocrText")
    if ocr_val is None:
        ocr_val = parsed.get("ocrSample")
    if ocr_val is None and isinstance(parsed.get("ocrHighlights"), list):
        ocr_val = " | ".join(str(x).strip() for x in parsed["ocrHighlights"] if str(x).strip())
    ocr_text = str(ocr_val or "").strip()
    timeline_raw = parsed.get("timeline")
    timeline = [str(x).strip() for x in timeline_raw if str(x).strip()] if isinstance(timeline_raw, list) else []

    out: Dict[str, Any] = {
        "category": category,
        "summary": summary,
        "keyElements": key_elements,
        "ocrText": ocr_text,
        "containsSensitiveInfo": bool(parsed.get("containsSensitiveInfo", False)),
        "sensitiveNote": str(parsed.get("sensitiveNote", "")).strip(),
        "parseFallback": False,
    }
    if timeline:
        out["timeline"] = timeline
    return out


def _compose_prompt(base_prompt: str, custom_prompt: Optional[str]) -> str:
    if not custom_prompt or not custom_prompt.strip():
        return base_prompt
    return (
        f"{base_prompt}\n\n"
        f"补充专项任务要求（请在 summary 与 keyElements/ocrText 中重点回答）：{custom_prompt.strip()}"
    )


def _prepare_image_bytes(
    raw_bytes: bytes,
    ext: str,
    max_edge: int,
) -> Tuple[bytes, str, Tuple[int, int], Tuple[int, int]]:
    pil = _try_import_pil()
    if pil is not None:
        Image, _, _ = pil
        with Image.open(io.BytesIO(raw_bytes)) as img:
            src_size = (int(img.width), int(img.height))
            rgb = img.convert("RGB")
            if max(rgb.width, rgb.height) > max_edge:
                rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            sent_size = (int(rgb.width), int(rgb.height))
            buf = io.BytesIO()
            if ext == ".png" and len(raw_bytes) < 2 * 1024 * 1024 and sent_size == src_size:
                return raw_bytes, "image/png", src_size, sent_size
            rgb.save(buf, format="JPEG", quality=88, optimize=True)
            out_bytes = buf.getvalue()
            return out_bytes, "image/jpeg", src_size, sent_size

    mime = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
    }.get(ext.lower(), "image/png")
    if len(raw_bytes) > MAX_REQUEST_RAW_BYTES:
        raise ValueError(
            f"Image exceeds {MAX_REQUEST_RAW_BYTES // (1024*1024)} MiB and Pillow is not installed to resize it."
        )
    return raw_bytes, mime, (0, 0), (0, 0)


def _call_qwen4_vision(
    img_bytes: bytes,
    mime_type: str,
    prompt_text: str,
    *,
    endpoint: str,
    model: str,
    api_key: str,
    timeout: int,
) -> Tuple[str, Dict[str, Any], int]:
    b64 = base64.b64encode(img_bytes).decode("ascii")
    payload = {
        "model": model,
        "stream": False,
        "temperature": 0.1,
        "reasoning_effort": "none",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                ],
            }
        ],
    }
    t0 = time.monotonic()
    res = _http_json(f"{endpoint}/chat/completions", method="POST", payload=payload, api_key=api_key, timeout=timeout)
    dur_ms = int((time.monotonic() - t0) * 1000)
    content = ""
    choices = res.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")
    usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
    return content, usage, dur_ms


def _call_qwen4_text(
    prompt_text: str,
    *,
    endpoint: str,
    model: str,
    api_key: str,
    timeout: int,
) -> Tuple[str, Dict[str, Any], int]:
    payload = {
        "model": model,
        "stream": False,
        "temperature": 0.1,
        "reasoning_effort": "none",
        "messages": [{"role": "user", "content": prompt_text}],
    }
    t0 = time.monotonic()
    res = _http_json(f"{endpoint}/chat/completions", method="POST", payload=payload, api_key=api_key, timeout=timeout)
    dur_ms = int((time.monotonic() - t0) * 1000)
    content = ""
    choices = res.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")
    usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
    return content, usage, dur_ms


def _read_cache(cache_path: Path, expected_key: str) -> Optional[Dict[str, Any]]:
    if not cache_path.is_file():
        return None
    try:
        obj = json.loads(cache_path.read_text(encoding="utf-8"))
        if obj.get("schemaVersion") == SCHEMA_VERSION and obj.get("cacheKey") == expected_key:
            return obj
    except Exception:
        return None
    return None


def _write_cache(cache_path: Path, entry: Dict[str, Any]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cache_path)


def format_timestamp(sec: float) -> str:
    sec = max(0.0, float(sec))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def analyze_image_bytes(
    raw_bytes: bytes,
    *,
    label: str,
    ext: str = ".png",
    source_path: Optional[str] = None,
    endpoint: str,
    model: str,
    api_key: str,
    cache_dir: Path,
    max_edge: int = DEFAULT_MAX_EDGE,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    custom_prompt: Optional[str] = None,
    base_prompt: str = DEFAULT_IMAGE_PROMPT,
    default_category: str = "other",
    refresh: bool = False,
) -> Dict[str, Any]:
    file_sha = sha256_bytes(raw_bytes)
    full_prompt = _compose_prompt(base_prompt, custom_prompt)
    prompt_sha = sha256_bytes(full_prompt.encode("utf-8"))[:16]
    cache_key = make_cache_key(SCHEMA_VERSION, PROMPT_VERSION, "img", file_sha, model, str(max_edge), prompt_sha)
    cache_path = cache_dir / f"{cache_key}.json"

    if not refresh:
        cached = _read_cache(cache_path, cache_key)
        if cached is not None:
            return {
                "kind": "image",
                "label": label,
                "sourcePath": source_path,
                "sha256": file_sha,
                "cacheKey": cache_key,
                "cacheHit": True,
                "cachePath": str(cache_path),
                "entry": cached,
            }

    prepared, mime_type, src_size, sent_size = _prepare_image_bytes(raw_bytes, ext, max_edge)
    raw_reply, usage, dur_ms = _call_qwen4_vision(
        prepared,
        mime_type,
        full_prompt,
        endpoint=endpoint,
        model=model,
        api_key=api_key,
        timeout=timeout,
    )
    analysis = parse_vision_json(raw_reply, default_category=default_category)
    entry = {
        "schemaVersion": SCHEMA_VERSION,
        "cacheKey": cache_key,
        "sha256": file_sha,
        "model": model,
        "endpoint": endpoint,
        "promptVersion": PROMPT_VERSION,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sourcePixelSize": list(src_size),
        "sentPixelSize": list(sent_size),
        "durationMs": dur_ms,
        "usage": usage,
        "analysis": analysis,
    }
    _write_cache(cache_path, entry)
    return {
        "kind": "image",
        "label": label,
        "sourcePath": source_path,
        "sha256": file_sha,
        "cacheKey": cache_key,
        "cacheHit": False,
        "cachePath": str(cache_path),
        "entry": entry,
    }


def is_animated_image(path: Path) -> bool:
    ext = path.suffix.lower()
    if ext in ANIMATED_IMAGE_EXTS:
        return True
    if ext == ".webp":
        pil = _try_import_pil()
        if pil is not None:
            Image, _, _ = pil
            try:
                with Image.open(path) as img:
                    return bool(getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1)
            except Exception:
                return False
    return False


def _ffmpeg_supports_image_export(ffmpeg_bin: str) -> bool:
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        out = proc.stdout + proc.stderr
        return bool(re.search(r"\b(?:mjpeg|png)\b", out))
    except Exception:
        return False


def find_ffmpeg_binary(explicit: Optional[str] = None) -> Optional[str]:
    candidates: List[str] = []
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(explicit)
        if found:
            return found
    env_bin = os.environ.get("QWEN4_FFMPEG_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        candidates.append(env_bin)
    in_path = shutil.which("ffmpeg")
    if in_path:
        candidates.append(in_path)
    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            candidates.append(str(exe))
    except Exception:
        pass
    for cand in candidates:
        if _ffmpeg_supports_image_export(cand):
            return cand
    return None


def find_browser_binary() -> Optional[str]:
    for env_key in ("QWEN4_CHROME_BIN", "CHROME_PATH", "PUPPETEER_EXECUTABLE_PATH"):
        val = os.environ.get(env_key, "").strip()
        if val and Path(val).is_file():
            return val
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    for mac_path in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ):
        if Path(mac_path).is_file():
            return mac_path
    return None


def _extract_animated_pil_frames(
    path: Path,
    max_frames: int,
    max_edge: int,
) -> Tuple[List[Dict[str, Any]], float, str]:
    pil = _try_import_pil()
    if pil is None:
        raise RuntimeError("Animated GIF/WebP extraction requires Pillow (`pip install pillow`).")
    Image, _, ImageSequence = pil
    frames_raw: List[Tuple[float, bytes]] = []
    cum_ms = 0.0
    with Image.open(path) as img:
        n_frames = max(1, int(getattr(img, "n_frames", 1)))
        indices = sorted(
            set(
                [0]
                if n_frames == 1 or max_frames <= 1
                else [round(i * (n_frames - 1) / (min(max_frames, n_frames) - 1)) for i in range(min(max_frames, n_frames))]
            )
        )
        idx_set = set(indices)
        for idx, frame in enumerate(ImageSequence.Iterator(img)):
            dur_ms = float(frame.info.get("duration", 100) or 100)
            if idx in idx_set:
                rgb = frame.convert("RGB")
                if max(rgb.width, rgb.height) > max_edge:
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=88, optimize=True)
                frames_raw.append((cum_ms / 1000.0, buf.getvalue()))
            cum_ms += dur_ms
    total_sec = cum_ms / 1000.0
    out = [
        {"index": i + 1, "timestampSec": round(ts, 2), "timestampLabel": format_timestamp(ts), "bytes": b}
        for i, (ts, b) in enumerate(frames_raw)
    ]
    return out, round(total_sec, 2), "pillow-animated"


def _probe_video_duration_ffmpeg(ffmpeg_bin: str, path: Path) -> Optional[float]:
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        sibling = Path(ffmpeg_bin).with_name("ffprobe")
        if sibling.is_file():
            ffprobe_bin = str(sibling)
    if ffprobe_bin:
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            val = proc.stdout.strip()
            if val and float(val) > 0:
                return float(val)
        except Exception:
            pass
    # Fallback: parse Duration: HH:MM:SS.xx from `ffmpeg -i`
    try:
        proc = subprocess.run([ffmpeg_bin, "-i", str(path)], capture_output=True, text=True, timeout=20)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return None


def _extract_video_frames_ffmpeg(
    ffmpeg_bin: str,
    path: Path,
    max_frames: int,
    interval_sec: Optional[float],
    max_edge: int,
) -> Tuple[List[Dict[str, Any]], float, str]:
    duration = _probe_video_duration_ffmpeg(ffmpeg_bin, path) or 0.0
    with tempfile.TemporaryDirectory(prefix="qwen4_frames_") as tmpdir:
        tmp = Path(tmpdir)
        scale_filter = f"scale='min({max_edge},iw)':'min({max_edge},ih)':force_original_aspect_ratio=decrease"
        frames: List[Dict[str, Any]] = []

        if duration > 0.2:
            if interval_sec and interval_sec > 0:
                timestamps: List[float] = []
                t = 0.0
                while t < duration and len(timestamps) < max_frames:
                    timestamps.append(t)
                    t += interval_sec
                if not timestamps:
                    timestamps = [0.0]
            else:
                count = max(1, min(max_frames, max(1, int(math.ceil(duration)))))
                if count == 1:
                    timestamps = [min(0.5, duration / 2.0)]
                else:
                    # Sample cleanly from 5% to 95% of video to avoid black head/tail frames
                    start_t = duration * 0.05
                    end_t = duration * 0.95
                    timestamps = [
                        start_t + (end_t - start_t) * i / (count - 1) for i in range(count)
                    ]

            for idx, ts in enumerate(timestamps, 1):
                out_jpg = tmp / f"frame_{idx:03d}.jpg"
                cmd = [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{ts:.3f}",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-vf",
                    scale_filter,
                    "-q:v",
                    "3",
                    "-y",
                    str(out_jpg),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                if proc.returncode == 0 and out_jpg.is_file():
                    frames.append(
                        {
                            "index": len(frames) + 1,
                            "timestampSec": round(ts, 2),
                            "timestampLabel": format_timestamp(ts),
                            "bytes": out_jpg.read_bytes(),
                        }
                    )
        else:
            # Unknown duration: fallback to fps=1 capped at max_frames
            out_pattern = str(tmp / "frame_%03d.jpg")
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-vf",
                f"fps=1,{scale_filter}",
                "-frames:v",
                str(max_frames),
                "-q:v",
                "3",
                "-y",
                out_pattern,
            ]
            subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True)
            for idx, jpg in enumerate(sorted(tmp.glob("frame_*.jpg")), 1):
                ts = float(idx - 1)
                frames.append(
                    {
                        "index": idx,
                        "timestampSec": ts,
                        "timestampLabel": format_timestamp(ts),
                        "bytes": jpg.read_bytes(),
                    }
                )
            duration = float(len(frames))

        if not frames:
            raise RuntimeError(f"ffmpeg extracted 0 frames from {path.name}")
        return frames, round(duration, 2), f"ffmpeg ({ffmpeg_bin})"


def _extract_video_frames_cv2(
    path: Path,
    max_frames: int,
    interval_sec: Optional[float],
    max_edge: int,
) -> Tuple[List[Dict[str, Any]], float, str]:
    import cv2  # type: ignore

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV failed to open video: {path}")
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration = total_frames / fps if fps > 0 and total_frames > 0 else 0.0
        if total_frames <= 0:
            raise RuntimeError("OpenCV could not determine frame count")
        if interval_sec and interval_sec > 0 and fps > 0:
            step = max(1, int(round(interval_sec * fps)))
            indices = list(range(0, total_frames, step))[:max_frames]
        else:
            count = max(1, min(max_frames, total_frames))
            indices = (
                [0]
                if count == 1
                else [round(i * (total_frames - 1) / (count - 1)) for i in range(count)]
            )
        frames: List[Dict[str, Any]] = []
        for idx, frame_no in enumerate(sorted(set(indices)), 1):
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
            ok, img = cap.read()
            if not ok or img is None:
                continue
            h, w = img.shape[:2]
            if max(h, w) > max_edge:
                scale = max_edge / float(max(h, w))
                img = cv2.resize(img, (int(w * scale), int(h * scale)))
            ok_enc, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if ok_enc:
                ts = frame_no / fps if fps > 0 else 0.0
                frames.append(
                    {
                        "index": idx,
                        "timestampSec": round(ts, 2),
                        "timestampLabel": format_timestamp(ts),
                        "bytes": bytes(buf),
                    }
                )
        return frames, round(duration, 2), "opencv-cv2"
    finally:
        cap.release()


def _extract_video_frames_pyav(
    path: Path,
    max_frames: int,
    interval_sec: Optional[float],
    max_edge: int,
) -> Tuple[List[Dict[str, Any]], float, str]:
    import av  # type: ignore

    container = av.open(str(path))
    try:
        stream = container.streams.video[0]
        duration = float(container.duration / av.time_base) if container.duration else 0.0
        decoded: List[Tuple[float, Any]] = []
        for frame in container.decode(stream):
            ts = float(frame.time or 0.0)
            decoded.append((ts, frame.to_image()))
        if not decoded:
            raise RuntimeError("PyAV decoded 0 frames")
        if duration <= 0.0:
            duration = decoded[-1][0]
        if interval_sec and interval_sec > 0:
            picked: List[Tuple[float, Any]] = []
            next_t = 0.0
            for ts, im in decoded:
                if ts >= next_t and len(picked) < max_frames:
                    picked.append((ts, im))
                    next_t = ts + interval_sec
            if not picked:
                picked = [decoded[0]]
        else:
            count = max(1, min(max_frames, len(decoded)))
            indices = [0] if count == 1 else [round(i * (len(decoded) - 1) / (count - 1)) for i in range(count)]
            picked = [decoded[i] for i in sorted(set(indices))]
        frames: List[Dict[str, Any]] = []
        for idx, (ts, im) in enumerate(picked, 1):
            rgb = im.convert("RGB")
            if max(rgb.width, rgb.height) > max_edge:
                rgb.thumbnail((max_edge, max_edge))
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=88, optimize=True)
            frames.append(
                {
                    "index": idx,
                    "timestampSec": round(ts, 2),
                    "timestampLabel": format_timestamp(ts),
                    "bytes": buf.getvalue(),
                }
            )
        return frames, round(duration, 2), "pyav"
    finally:
        container.close()


def _extract_video_frames_chrome(
    browser_bin: str,
    path: Path,
    max_frames: int,
    interval_sec: Optional[float],
    max_edge: int,
) -> Tuple[List[Dict[str, Any]], float, str]:
    import http.server
    import threading

    video_bytes = path.read_bytes()
    mime = {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mkv": "video/x-matroska",
    }.get(path.suffix.lower(), "video/mp4")

    done_event = threading.Event()
    result_box: Dict[str, Any] = {}

    html_doc = f"""<!doctype html><html><body>
<video id="v" muted playsinline preload="auto" src="/media"></video>
<canvas id="c"></canvas>
<script>
(async () => {{
  const v = document.getElementById('v');
  const c = document.getElementById('c');
  const ctx = c.getContext('2d');
  const maxFrames = {int(max_frames)};
  const intervalSec = {json.dumps(interval_sec)};
  const maxEdge = {int(max_edge)};
  try {{
    await new Promise((res, rej) => {{
      v.onloadeddata = () => res();
      v.onerror = () => rej(new Error('video load/decode error'));
      setTimeout(() => rej(new Error('video load timeout')), 15000);
    }});
    const dur = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
    const vw = v.videoWidth || 640, vh = v.videoHeight || 360;
    const scale = Math.min(1, maxEdge / Math.max(vw, vh));
    c.width = Math.max(2, Math.round(vw * scale));
    c.height = Math.max(2, Math.round(vh * scale));

    let times = [];
    if (dur > 0.2) {{
      if (intervalSec && intervalSec > 0) {{
        for (let t = 0; t < dur && times.length < maxFrames; t += intervalSec) times.push(t);
        if (!times.length) times = [0];
      }} else {{
        const cnt = Math.max(1, Math.min(maxFrames, Math.max(1, Math.ceil(dur))));
        if (cnt === 1) times = [Math.min(0.5, dur / 2)];
        else {{
          const s = dur * 0.05, e = dur * 0.95;
          for (let i = 0; i < cnt; i++) times.push(s + (e - s) * i / (cnt - 1));
        }}
      }}
    }} else {{
      times = [0];
    }}

    const frames = [];
    for (let i = 0; i < times.length; i++) {{
      const ts = times[i];
      await new Promise((res) => {{
        let settled = false;
        const finish = () => {{ if (!settled) {{ settled = true; res(); }} }};
        v.onseeked = finish;
        v.currentTime = Math.min(Math.max(0, ts), Math.max(0, dur - 0.04));
        setTimeout(finish, 1500);
      }});
      ctx.drawImage(v, 0, 0, c.width, c.height);
      const b64 = c.toDataURL('image/jpeg', 0.88).split(',')[1] || '';
      frames.push({{ index: i + 1, timestampSec: Number(ts.toFixed(2)), b64 }});
    }}
    await fetch('/done', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ ok: true, durationSec: Number(dur.toFixed(2)), frames }})
    }});
  }} catch (err) {{
    await fetch('/done', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ ok: false, error: String(err) }})
    }});
  }}
}})();
</script></body></html>"""

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/":
                data = html_doc.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.path == "/media":
                rng = self.headers.get("Range")
                total = len(video_bytes)
                if rng and rng.startswith("bytes="):
                    start_s, _, end_s = rng[6:].partition("-")
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else total - 1
                    end = min(end, total - 1)
                    chunk = video_bytes[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self.wfile.write(video_bytes)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/done":
                n = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(n)
                try:
                    result_box.update(json.loads(raw.decode("utf-8")))
                except Exception as exc:
                    result_box["ok"] = False
                    result_box["error"] = str(exc)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
                done_event.set()
                return
            self.send_response(404)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    proc: Optional[subprocess.Popen[bytes]] = None
    try:
        with tempfile.TemporaryDirectory(prefix="qwen4_chrome_") as profile_dir:
            cmd = [
                browser_bin,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--autoplay-policy=no-user-gesture-required",
                f"--user-data-dir={profile_dir}",
                f"http://127.0.0.1:{port}/",
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            done_event.wait(timeout=30)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        server.shutdown()
        server.server_close()

    if not result_box.get("ok"):
        raise RuntimeError(f"Headless browser video extraction failed: {result_box.get('error', 'timeout')}")
    out_frames: List[Dict[str, Any]] = []
    for item in result_box.get("frames", []):
        raw_jpg = base64.b64decode(item["b64"])
        ts = float(item["timestampSec"])
        out_frames.append(
            {
                "index": int(item["index"]),
                "timestampSec": round(ts, 2),
                "timestampLabel": format_timestamp(ts),
                "bytes": raw_jpg,
            }
        )
    if not out_frames:
        raise RuntimeError("Headless browser extracted 0 frames")
    return out_frames, round(float(result_box.get("durationSec", 0.0)), 2), f"headless-chrome ({Path(browser_bin).name})"


def extract_video_frames(
    path: Path,
    *,
    max_frames: int = DEFAULT_MAX_FRAMES,
    interval_sec: Optional[float] = None,
    max_edge: int = DEFAULT_MAX_EDGE,
    ffmpeg_bin: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], float, str]:
    if is_animated_image(path):
        return _extract_animated_pil_frames(path, max_frames=max_frames, max_edge=max_edge)

    ff = find_ffmpeg_binary(ffmpeg_bin)
    if ff:
        return _extract_video_frames_ffmpeg(ff, path, max_frames, interval_sec, max_edge)

    try:
        import cv2  # type: ignore  # noqa: F401
        return _extract_video_frames_cv2(path, max_frames, interval_sec, max_edge)
    except ImportError:
        pass

    try:
        import av  # type: ignore  # noqa: F401
        return _extract_video_frames_pyav(path, max_frames, interval_sec, max_edge)
    except ImportError:
        pass

    browser = find_browser_binary()
    if browser:
        return _extract_video_frames_chrome(browser, path, max_frames, interval_sec, max_edge)

    raise RuntimeError(
        f"No video decoder found for '{path.name}'. Install ffmpeg (`sudo apt install ffmpeg` or `brew install ffmpeg`), "
        "or install `pip install imageio-ffmpeg` / `pip install opencv-python`, or ensure Chrome/Chromium is available, "
        "or pass `--ffmpeg /path/to/ffmpeg`."
    )


def build_contact_sheet(frames: Sequence[Dict[str, Any]], max_edge: int = DEFAULT_MAX_EDGE) -> Optional[bytes]:
    pil = _try_import_pil()
    if pil is None or not frames:
        return None
    Image, ImageDraw, _ = pil
    imgs = [Image.open(io.BytesIO(f["bytes"])).convert("RGB") for f in frames]
    try:
        n = len(imgs)
        cols = min(3, n)
        rows = int(math.ceil(n / cols))
        cell_w = min(480, max(240, max_edge // cols))
        aspect = imgs[0].height / max(1, imgs[0].width)
        cell_h = max(160, int(round(cell_w * aspect)))
        pad = 8
        sheet_w = cols * cell_w + (cols + 1) * pad
        sheet_h = rows * cell_h + (rows + 1) * pad
        canvas = Image.new("RGB", (sheet_w, sheet_h), (24, 28, 36))
        draw = ImageDraw.Draw(canvas)

        for idx, (frame, im) in enumerate(zip(frames, imgs)):
            r, c = divmod(idx, cols)
            x = pad + c * (cell_w + pad)
            y = pad + r * (cell_h + pad)
            thumb = im.copy()
            thumb.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
            ox = x + (cell_w - thumb.width) // 2
            oy = y + (cell_h - thumb.height) // 2
            canvas.paste(thumb, (ox, oy))
            tag = f"#{frame['index']} {frame['timestampLabel']}"
            draw.rectangle([x + 4, y + 4, x + 4 + max(92, len(tag) * 7 + 10), y + 22], fill=(0, 0, 0))
            draw.text((x + 9, y + 7), tag, fill=(255, 255, 255))

        if max(canvas.width, canvas.height) > max_edge:
            canvas.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue()
    finally:
        for im in imgs:
            im.close()


def analyze_video_file(
    path: Path,
    *,
    label: str,
    endpoint: str,
    model: str,
    api_key: str,
    cache_dir: Path,
    max_edge: int = DEFAULT_MAX_EDGE,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    custom_prompt: Optional[str] = None,
    max_frames: int = DEFAULT_MAX_FRAMES,
    interval_sec: Optional[float] = None,
    video_mode: str = "frames",
    ffmpeg_bin: Optional[str] = None,
    save_frames_dir: Optional[Path] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    vid_sha = sha256_file(path)
    prompt_sig = sha256_bytes((custom_prompt or "").encode("utf-8"))[:16]
    cache_key = make_cache_key(
        SCHEMA_VERSION,
        PROMPT_VERSION,
        "video",
        vid_sha,
        video_mode,
        str(max_frames),
        str(interval_sec or ""),
        str(max_edge),
        model,
        prompt_sig,
    )
    cache_path = cache_dir / f"{cache_key}.json"

    if not refresh and save_frames_dir is None:
        cached = _read_cache(cache_path, cache_key)
        if cached is not None:
            return {
                "kind": "video",
                "label": label,
                "sourcePath": str(path.resolve()),
                "sha256": vid_sha,
                "cacheKey": cache_key,
                "cacheHit": True,
                "cachePath": str(cache_path),
                "entry": cached,
            }

    frames, duration_sec, extractor = extract_video_frames(
        path,
        max_frames=max_frames,
        interval_sec=interval_sec,
        max_edge=max_edge,
        ffmpeg_bin=ffmpeg_bin,
    )

    saved_frame_paths: List[str] = []
    if save_frames_dir is not None:
        save_frames_dir.mkdir(parents=True, exist_ok=True)
        for f in frames:
            fp = save_frames_dir / f"{path.stem}_f{f['index']:02d}_{f['timestampLabel'].replace(':', '-')}.jpg"
            fp.write_bytes(f["bytes"])
            saved_frame_paths.append(str(fp.resolve()))

    t0 = time.monotonic()
    effective_mode = video_mode
    frame_results: List[Dict[str, Any]] = []

    if effective_mode == "contact-sheet":
        sheet = build_contact_sheet(frames, max_edge=max_edge)
        if sheet is None:
            effective_mode = "frames"
        else:
            if save_frames_dir is not None:
                sp = save_frames_dir / f"{path.stem}_contact_sheet.jpg"
                sp.write_bytes(sheet)
                saved_frame_paths.append(str(sp.resolve()))
            sheet_res = analyze_image_bytes(
                sheet,
                label=f"{label} [contact-sheet {len(frames)}f]",
                ext=".jpg",
                source_path=str(path.resolve()),
                endpoint=endpoint,
                model=model,
                api_key=api_key,
                cache_dir=cache_dir,
                max_edge=max_edge,
                timeout=timeout,
                custom_prompt=custom_prompt,
                base_prompt=DEFAULT_CONTACT_SHEET_PROMPT,
                default_category="video-contact-sheet",
                refresh=refresh,
            )
            analysis = sheet_res["entry"]["analysis"]
            entry = {
                "schemaVersion": SCHEMA_VERSION,
                "cacheKey": cache_key,
                "sha256": vid_sha,
                "model": model,
                "endpoint": endpoint,
                "promptVersion": PROMPT_VERSION,
                "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "videoMeta": {
                    "durationSec": duration_sec,
                    "sampledFrames": len(frames),
                    "mode": "contact-sheet",
                    "extractor": extractor,
                    "timestamps": [f["timestampLabel"] for f in frames],
                    "savedFrames": saved_frame_paths,
                },
                "durationMs": int((time.monotonic() - t0) * 1000),
                "analysis": analysis,
                "frames": [],
            }
            _write_cache(cache_path, entry)
            return {
                "kind": "video",
                "label": label,
                "sourcePath": str(path.resolve()),
                "sha256": vid_sha,
                "cacheKey": cache_key,
                "cacheHit": False,
                "cachePath": str(cache_path),
                "entry": entry,
            }

    # Mode: frames (serial per-frame cached vision + final Qwen4 text synthesis)
    frame_prompt = (
        f"这是视频抽样帧。{DEFAULT_IMAGE_PROMPT}"
    )
    for f in frames:
        res = analyze_image_bytes(
            f["bytes"],
            label=f"{label}@{f['timestampLabel']}",
            ext=".jpg",
            source_path=str(path.resolve()),
            endpoint=endpoint,
            model=model,
            api_key=api_key,
            cache_dir=cache_dir,
            max_edge=max_edge,
            timeout=timeout,
            custom_prompt=custom_prompt,
            base_prompt=frame_prompt,
            default_category="video-frame",
            refresh=refresh,
        )
        a = res["entry"]["analysis"]
        frame_results.append(
            {
                "index": f["index"],
                "timestampSec": f["timestampSec"],
                "timestampLabel": f["timestampLabel"],
                "cacheHit": res["cacheHit"],
                "durationMs": res["entry"]["durationMs"],
                "analysis": a,
            }
        )

    timeline_lines = []
    for fr in frame_results:
        fa = fr["analysis"]
        ocr_snip = f" | OCR: {fa['ocrText'][:160]}" if fa.get("ocrText") else ""
        sens_snip = f" | SENSITIVE: {fa['sensitiveNote']}" if fa.get("containsSensitiveInfo") else ""
        timeline_lines.append(f"- [{fr['timestampLabel']}] ({fa['category']}) {fa['summary']}{ocr_snip}{sens_snip}")

    synth_input = _compose_prompt(DEFAULT_VIDEO_SYNTHESIS_PROMPT, custom_prompt) + "\n\n逐帧解析结果：\n" + "\n".join(timeline_lines)
    raw_synth, usage, _ = _call_qwen4_text(
        synth_input,
        endpoint=endpoint,
        model=model,
        api_key=api_key,
        timeout=timeout,
    )
    synth = parse_vision_json(raw_synth, default_category="video-frame")
    any_sens = bool(synth.get("containsSensitiveInfo")) or any(
        fr["analysis"].get("containsSensitiveInfo") for fr in frame_results
    )
    sens_notes = [synth.get("sensitiveNote", "")] + [
        f"{fr['timestampLabel']}: {fr['analysis'].get('sensitiveNote', '')}"
        for fr in frame_results
        if fr["analysis"].get("containsSensitiveInfo") and fr["analysis"].get("sensitiveNote")
    ]
    merged_analysis = {
        "category": "video-frame",
        "summary": synth["summary"],
        "keyElements": synth["keyElements"],
        "ocrText": synth["ocrText"] or " | ".join(
            fr["analysis"]["ocrText"][:80] for fr in frame_results if fr["analysis"].get("ocrText")
        )[:600],
        "timeline": [f"{fr['timestampLabel']} - {fr['analysis']['summary']}" for fr in frame_results],
        "containsSensitiveInfo": any_sens,
        "sensitiveNote": "; ".join(n for n in sens_notes if n.strip()),
        "parseFallback": bool(synth.get("parseFallback", False)),
    }

    entry = {
        "schemaVersion": SCHEMA_VERSION,
        "cacheKey": cache_key,
        "sha256": vid_sha,
        "model": model,
        "endpoint": endpoint,
        "promptVersion": PROMPT_VERSION,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "videoMeta": {
            "durationSec": duration_sec,
            "sampledFrames": len(frames),
            "mode": "frames",
            "extractor": extractor,
            "timestamps": [f["timestampLabel"] for f in frames],
            "savedFrames": saved_frame_paths,
        },
        "durationMs": int((time.monotonic() - t0) * 1000),
        "usage": usage,
        "analysis": merged_analysis,
        "frames": frame_results,
    }
    _write_cache(cache_path, entry)
    return {
        "kind": "video",
        "label": label,
        "sourcePath": str(path.resolve()),
        "sha256": vid_sha,
        "cacheKey": cache_key,
        "cacheHit": False,
        "cachePath": str(cache_path),
        "entry": entry,
    }


def summarize_qa(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    flagged: List[Dict[str, Any]] = []
    sensitive_count = 0
    parse_fallback_count = 0
    empty_ocr_count = 0

    for item in items:
        a = item["entry"]["analysis"]
        label = item.get("label") or item.get("sha256", "")[:12]
        reasons: List[str] = []
        if a.get("containsSensitiveInfo"):
            sensitive_count += 1
            note = a.get("sensitiveNote") or ""
            reasons.append(f"sensitive-info({note})" if note else "sensitive-info")
        if a.get("parseFallback") or (a.get("category") == "other" and str(a.get("summary", "")).strip().startswith("{")):
            parse_fallback_count += 1
            reasons.append("parse-fallback")
        if a.get("category") in {"slide-content", "arch-diagram", "document"} and len(str(a.get("ocrText", "")).strip()) < 4:
            empty_ocr_count += 1
            reasons.append("empty-ocr")
        if reasons:
            flagged.append(
                {
                    "label": label,
                    "kind": item.get("kind", "image"),
                    "category": a.get("category", "other"),
                    "reasons": reasons,
                    "summary": a.get("summary", ""),
                }
            )

    return {
        "totalChecked": len(items),
        "flaggedCount": len(flagged),
        "sensitiveCount": sensitive_count,
        "parseFallbackCount": parse_fallback_count,
        "emptyOcrCount": empty_ocr_count,
        "flaggedItems": flagged,
        "recommendedInspectLabels": [x["label"] for x in flagged],
    }


def _collect_media_files(target: Path) -> List[Path]:
    if target.is_file():
        return [target]
    files: List[Path] = []
    for p in sorted(target.rglob("*")):
        if p.is_file() and p.suffix.lower() in ALL_MEDIA_EXTS:
            files.append(p)
    return files


def analyze_target(
    target_path: Path,
    *,
    endpoint: str,
    model: str,
    api_key: str,
    cache_dir: Path,
    max_edge: int = DEFAULT_MAX_EDGE,
    min_edge: int = DEFAULT_MIN_EDGE,
    include_small: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    custom_prompt: Optional[str] = None,
    max_frames: int = DEFAULT_MAX_FRAMES,
    interval_sec: Optional[float] = None,
    video_mode: str = "frames",
    ffmpeg_bin: Optional[str] = None,
    save_frames_dir: Optional[Path] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    abs_target = target_path.resolve()
    if not abs_target.exists():
        raise FileNotFoundError(f"Target not found: {abs_target}")

    files = _collect_media_files(abs_target)
    target_kind = "directory" if abs_target.is_dir() else (
        "video" if (abs_target.suffix.lower() in VIDEO_EXTS or is_animated_image(abs_target)) else "image"
    )
    items: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    pil = _try_import_pil()

    for fpath in files:
        label = str(fpath.relative_to(abs_target)) if abs_target.is_dir() else fpath.name
        ext = fpath.suffix.lower()
        try:
            if ext in VIDEO_EXTS or is_animated_image(fpath):
                res = analyze_video_file(
                    fpath,
                    label=label,
                    endpoint=endpoint,
                    model=model,
                    api_key=api_key,
                    cache_dir=cache_dir,
                    max_edge=max_edge,
                    timeout=timeout,
                    custom_prompt=custom_prompt,
                    max_frames=max_frames,
                    interval_sec=interval_sec,
                    video_mode=video_mode,
                    ffmpeg_bin=ffmpeg_bin,
                    save_frames_dir=save_frames_dir,
                    refresh=refresh,
                )
                items.append(res)
            elif ext in IMAGE_EXTS:
                if abs_target.is_dir() and not include_small and pil is not None:
                    Image, _, _ = pil
                    with Image.open(fpath) as im:
                        if im.width < min_edge or im.height < min_edge:
                            skipped.append({"label": label, "reason": f"small image ({im.width}x{im.height})"})
                            continue
                res = analyze_image_bytes(
                    fpath.read_bytes(),
                    label=label,
                    ext=ext,
                    source_path=str(fpath),
                    endpoint=endpoint,
                    model=model,
                    api_key=api_key,
                    cache_dir=cache_dir,
                    max_edge=max_edge,
                    timeout=timeout,
                    custom_prompt=custom_prompt,
                    refresh=refresh,
                )
                items.append(res)
            else:
                skipped.append({"label": label, "reason": f"unsupported extension ({ext})"})
        except Exception as exc:
            skipped.append({"label": label, "reason": str(exc)})

    cache_hits = sum(1 for x in items if x.get("cacheHit"))
    qa_summary = summarize_qa(items)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "target": str(abs_target),
        "targetKind": target_kind,
        "endpoint": endpoint,
        "model": model,
        "cacheDir": str(cache_dir),
        "totalItems": len(items),
        "cacheHits": cache_hits,
        "analyzed": len(items) - cache_hits,
        "skippedCount": len(skipped),
        "sensitiveCount": qa_summary["sensitiveCount"],
        "qaSummary": qa_summary,
        "items": items,
        "skipped": skipped,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="qwen4_media_vision.py",
        description="Standalone local/LAN Qwen4 multimodal analyzer for images, animated GIF/WebP, and videos.",
    )
    p.add_argument("target", nargs="?", help="Image, video, animated GIF/WebP, or directory path")
    p.add_argument("--check", action="store_true", help="Check Qwen4 endpoint connectivity and model availability")
    p.add_argument("--auto-endpoint", action="store_true", help="Auto-probe Wi-Fi LAN, Wired LAN, and 127.0.0.1")
    p.add_argument("--endpoint", help=f"OpenAI-compatible Base URL (default: {DEFAULT_ENDPOINT})")
    p.add_argument("--model", help=f"Model ID (default: {DEFAULT_MODEL})")
    p.add_argument("--api-key", help="API key (default: ollama)")
    p.add_argument("--cache-dir", help="SHA-256 disk cache directory (default: .cache/qwen4-media-vision)")
    p.add_argument("--max-edge", type=int, default=DEFAULT_MAX_EDGE, help=f"Max image edge px (default: {DEFAULT_MAX_EDGE})")
    p.add_argument("--min-edge", type=int, default=DEFAULT_MIN_EDGE, help=f"Skip smaller dir icons px (default: {DEFAULT_MIN_EDGE})")
    p.add_argument("--include-small", action="store_true", help="Include small icons in directory scans")
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC, help=f"HTTP timeout seconds (default: {DEFAULT_TIMEOUT_SEC})")
    p.add_argument("--prompt", help="Optional custom task prompt appended to structured JSON instructions")
    p.add_argument("--video-mode", choices=["frames", "contact-sheet"], default="frames", help="Video analysis mode (default: frames)")
    p.add_argument("--max-frames", type=int, default=DEFAULT_MAX_FRAMES, help=f"Max video/GIF frames to sample (default: {DEFAULT_MAX_FRAMES})")
    p.add_argument("--interval", type=float, help="Optional fixed sampling interval in seconds for videos")
    p.add_argument("--ffmpeg", help="Explicit path to ffmpeg binary")
    p.add_argument("--save-frames", help="Optional directory to save extracted video/GIF frames")
    p.add_argument("--refresh", action="store_true", help="Bypass disk cache and re-run analysis")
    p.add_argument("--out", "-o", help="Write full JSON report to path")
    p.add_argument("--json", action="store_true", help="Print full JSON report to stdout")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    model = resolve_model(args.model)
    api_key = resolve_api_key(args.api_key)

    if args.check:
        if args.auto_endpoint:
            ep, res = auto_discover_endpoint(args.endpoint, model=model, api_key=api_key)
        else:
            ep = resolve_endpoint(args.endpoint)
            res = check_endpoint(ep, model=model, api_key=api_key)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif res["ok"]:
            print(f"[qwen4-vision] OK: {res['endpoint']} | model={res['model']} ({res['durationMs']}ms)")
        else:
            print(f"[qwen4-vision] FAIL: {res['endpoint']} | {res['error']}", file=sys.stderr)
        return 0 if res["ok"] else 1

    if not args.target:
        print("Error: specify an image/video/directory path, or use --check.", file=sys.stderr)
        return 2

    if args.auto_endpoint:
        endpoint, _ = auto_discover_endpoint(args.endpoint, model=model, api_key=api_key)
    else:
        endpoint = resolve_endpoint(args.endpoint)

    cache_dir = resolve_cache_dir(args.cache_dir)
    save_frames_dir = Path(args.save_frames).resolve() if args.save_frames else None

    report = analyze_target(
        Path(args.target),
        endpoint=endpoint,
        model=model,
        api_key=api_key,
        cache_dir=cache_dir,
        max_edge=args.max_edge,
        min_edge=args.min_edge,
        include_small=args.include_small,
        timeout=args.timeout,
        custom_prompt=args.prompt,
        max_frames=args.max_frames,
        interval_sec=args.interval,
        video_mode=args.video_mode,
        ffmpeg_bin=args.ffmpeg,
        save_frames_dir=save_frames_dir,
        refresh=args.refresh,
    )

    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    qa = report["qaSummary"]
    print(
        f"[qwen4-vision] {report['totalItems']} item(s) from {report['targetKind']} "
        f"({report['cacheHits']} cached, {report['analyzed']} fresh, {report['skippedCount']} skipped, "
        f"{qa['sensitiveCount']} sensitive, {qa['flaggedCount']} flagged) | model={report['model']}"
    )
    for item in report["items"]:
        a = item["entry"]["analysis"]
        tag = "CACHE" if item["cacheHit"] else f"{item['entry']['durationMs']}ms"
        extra = ""
        if item["kind"] == "video":
            vm = item["entry"].get("videoMeta", {})
            extra = f" [{vm.get('mode', 'frames')}, {vm.get('sampledFrames', 0)}f, {vm.get('durationSec', 0)}s]"
        sens = f" | SENSITIVE: {a['sensitiveNote'] or 'check'}" if a.get("containsSensitiveInfo") else ""
        print(f"  - [{tag}] {item['label']} ({a['category']}){extra}: {a['summary']}{sens}")
    for sk in report["skipped"]:
        print(f"  ~ [SKIP] {sk['label']}: {sk['reason']}")
    if qa["flaggedItems"]:
        print(f"[qwen4-vision] Flagged for inspection: {', '.join(qa['recommendedInspectLabels'])}")
        for f in qa["flaggedItems"]:
            print(f"  ! {f['label']} [{'; '.join(f['reasons'])}]: {f['summary']}")
    if args.out:
        print(f"[qwen4-vision] Report written: {Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
