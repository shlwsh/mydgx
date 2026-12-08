# Qwen4 Media Vision — Reference & Troubleshooting

## 1. Standalone Installation in Another Project

Copy the directory intact:

```bash
cp -R .agents/skills/qwen4-media-vision /path/to/other-project/.agents/skills/
```

Or install globally for all projects:

```bash
cp -R .agents/skills/qwen4-media-vision ~/.agents/skills/
```

Run the bundled self-test anywhere (zero network required):

```bash
python3 <SKILL_DIR>/scripts/test_qwen4_media_vision.py
```

## 2. Output JSON Schema (`qwen4-media-vision/1`)

```json
{
  "schemaVersion": "qwen4-media-vision/1",
  "target": "/abs/path/to/target",
  "targetKind": "image | video | directory",
  "endpoint": "http://172.19.49.159:11435/v1",
  "model": "qwen4:35b-a3b-q4_K_M",
  "cacheDir": "/abs/path/.cache/qwen4-media-vision",
  "totalItems": 1,
  "cacheHits": 0,
  "analyzed": 1,
  "skippedCount": 0,
  "sensitiveCount": 0,
  "qaSummary": {
    "totalChecked": 1,
    "flaggedCount": 0,
    "sensitiveCount": 0,
    "parseFallbackCount": 0,
    "emptyOcrCount": 0,
    "flaggedItems": [],
    "recommendedInspectLabels": []
  },
  "items": [
    {
      "kind": "image | video",
      "label": "demo.mp4",
      "sha256": "...",
      "cacheHit": false,
      "entry": {
        "durationMs": 4200,
        "videoMeta": {
          "durationSec": 18.4,
          "sampledFrames": 6,
          "mode": "frames",
          "extractor": "ffmpeg (...)",
          "timestamps": ["00:00.9", "00:04.2"]
        },
        "analysis": {
          "category": "video-frame",
          "summary": "...",
          "keyElements": ["..."],
          "ocrText": "...",
          "timeline": ["00:00.9 - ..."],
          "containsSensitiveInfo": false,
          "sensitiveNote": "",
          "parseFallback": false
        },
        "frames": []
      }
    }
  ],
  "skipped": []
}
```

## 3. Video Mode Selection

| Mode | Calls to Qwen4 | Best For | Dependencies |
|---|---|---|---|
| `--video-mode frames` *(default)* | `N` cached frame calls + `1` text synthesis call | Detailed UI/log/OCR inspection, exact per-timestamp evidence, partial cache reuse | `ffmpeg` / `cv2` / `PyAV` / headless Chrome (or `Pillow` for GIF/animated WebP) |
| `--video-mode contact-sheet` | `1` single vision call | Rapid triage of many short clips or animations | Same decoder + `Pillow` (auto-falls back to `frames` without Pillow) |

- Use `--interval 5` to sample every 5 seconds (capped by `--max-frames`, default `6`).
- Use `--save-frames ./temp/frames` to keep extracted JPEG keyframes so flagged timestamps can be visually inspected later.

## 4. Network & Error Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| Connection timeout / refused | Run `--check --auto-endpoint`. Confirm client IP is in allowed subnets (`172.19.48.0/22`, `192.168.100.0/24`, or `127.0.0.1`). Script already bypasses `HTTP_PROXY`/`HTTPS_PROXY`. |
| HTTP `413` payload too large | Lower `--max-edge` (e.g. `1024`) or ensure `Pillow` is installed so large PNGs are compressed under 23 MiB raw (32 MiB proxy limit). |
| `No video decoder found` | Install `ffmpeg` (`sudo apt install ffmpeg` / `brew install ffmpeg`), or `pip install imageio-ffmpeg`, or pass `--ffmpeg /path/to/ffmpeg`. Animated `.gif` works with `Pillow` alone. |
| `parse-fallback` flagged | Usually transient LLM truncation; re-run that single item with `--refresh`. |
