#!/usr/bin/env python3
"""Qwen3-TTS OpenAI 兼容语音合成服务（供 LiteLLM 内网接入）。"""

import argparse
import asyncio
from contextlib import asynccontextmanager
import io
import logging
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
import soundfile as sf
import torch
import uvicorn

LOG = logging.getLogger("qwen3-tts-server")

# OpenAI 常见音色别名映射到 Qwen3-TTS CustomVoice 预设音色，方便通用客户端直接调用
OPENAI_VOICE_ALIASES = {
    "alloy": "vivian",
    "ash": "ryan",
    "ballad": "serena",
    "coral": "vivian",
    "echo": "dylan",
    "fable": "eric",
    "nova": "serena",
    "onyx": "uncle_fu",
    "sage": "sohee",
    "shimmer": "ono_anna",
    "verse": "aiden",
}

CONTENT_TYPES = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "pcm": "audio/pcm",
}


class SpeechRequest(BaseModel):
    """OpenAI /v1/audio/speech 兼容请求体。"""

    model: str = Field(default="qwen3-tts", description="模型名称")
    input: str = Field(..., min_length=1, max_length=4096, description="待合成文本")
    voice: str = Field(default="Vivian", description="音色名称或 OpenAI 别名")
    response_format: str = Field(default="mp3", description="音频格式：mp3/wav/flac/opus/aac/pcm")
    speed: float = Field(default=1.0, ge=0.25, le=4.0, description="语速系数（当前主要用于参数兼容）")
    language: str = Field(default="Auto", description="语言：Auto/Chinese/English/Japanese/Korean 等")
    instruct: Optional[str] = Field(default=None, max_length=512, description="自然语言语气/情绪控制指令")


class TTSState:
    """运行期共享状态。"""

    def __init__(self, model_path: str, served_name: str, device: str, dtype: str, attn_impl: str):
        self.model_path = model_path
        self.served_name = served_name
        self.device = device
        self.dtype_name = dtype
        self.attn_impl = attn_impl
        self.model: Any = None
        self.speakers: list[str] = []
        self.languages: list[str] = []
        self.lock = asyncio.Lock()
        self.loaded = False

    def load(self) -> None:
        from qwen_tts import Qwen3TTSModel

        dtype_map = {
            "bfloat16": torch.bfloat16,
            "float16": torch.float16,
            "float32": torch.float32,
        }
        torch_dtype = dtype_map.get(self.dtype_name, torch.bfloat16)
        kwargs: dict[str, Any] = {
            "device_map": self.device,
            "dtype": torch_dtype,
        }
        if self.attn_impl and self.attn_impl != "auto":
            kwargs["attn_implementation"] = self.attn_impl

        t0 = time.monotonic()
        LOG.info("正在加载模型: %s (device=%s, dtype=%s, attn=%s)", self.model_path, self.device, self.dtype_name, self.attn_impl)
        try:
            self.model = Qwen3TTSModel.from_pretrained(self.model_path, **kwargs)
        except Exception as exc:
            if "attn_implementation" in kwargs:
                LOG.warning("使用 attn_implementation=%s 加载失败 (%s)，回退为 sdpa", self.attn_impl, exc)
                kwargs["attn_implementation"] = "sdpa"
                self.model = Qwen3TTSModel.from_pretrained(self.model_path, **kwargs)
            else:
                raise

        if hasattr(self.model, "get_supported_speakers"):
            try:
                self.speakers = list(self.model.get_supported_speakers() or [])
            except Exception as exc:
                LOG.warning("读取支持音色列表失败: %s", exc)
        if hasattr(self.model, "get_supported_languages"):
            try:
                self.languages = list(self.model.get_supported_languages() or [])
            except Exception as exc:
                LOG.warning("读取支持语言列表失败: %s", exc)

        self.loaded = True
        LOG.info(
            "模型加载完成，耗时 %.2fs；音色数量=%d；语言数量=%d",
            time.monotonic() - t0,
            len(self.speakers),
            len(self.languages),
        )

    def resolve_voice(self, voice: str) -> str:
        raw = (voice or "vivian").strip()
        lower = raw.lower()
        if lower in OPENAI_VOICE_ALIASES:
            mapped = OPENAI_VOICE_ALIASES[lower]
            if not self.speakers or mapped in self.speakers:
                return mapped
        if self.speakers:
            for spk in self.speakers:
                if spk.lower() == lower:
                    return spk
            return self.speakers[0]
        return lower


def encode_audio(wav_data: Any, sample_rate: int, fmt: str) -> bytes:
    """将 numpy 波形数组编码为目标格式字节流。"""
    fmt = fmt.lower()
    if fmt not in CONTENT_TYPES:
        raise ValueError(f"不支持的音频格式: {fmt}，可选: {', '.join(CONTENT_TYPES)}")

    wav_buf = io.BytesIO()
    sf.write(wav_buf, wav_data, sample_rate, format="WAV", subtype="PCM_16")
    wav_bytes = wav_buf.getvalue()

    if fmt == "wav":
        return wav_bytes
    if fmt == "pcm":
        pcm_buf = io.BytesIO()
        sf.write(pcm_buf, wav_data, sample_rate, format="RAW", subtype="PCM_16")
        return pcm_buf.getvalue()
    if fmt == "flac":
        flac_buf = io.BytesIO()
        sf.write(flac_buf, wav_data, sample_rate, format="FLAC")
        return flac_buf.getvalue()

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("系统未安装 ffmpeg，无法转码为 mp3/opus/aac")

    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0"]
    if fmt == "mp3":
        cmd += ["-f", "mp3", "-codec:a", "libmp3lame", "-q:a", "2", "pipe:1"]
    elif fmt == "opus":
        cmd += ["-f", "ogg", "-codec:a", "libopus", "-b:a", "48k", "pipe:1"]
    elif fmt == "aac":
        cmd += ["-f", "adts", "-codec:a", "aac", "-b:a", "128k", "pipe:1"]

    proc = subprocess.run(cmd, input=wav_bytes, capture_output=True, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg 转码 {fmt} 失败: {err}")
    return proc.stdout


def build_app(state: TTSState) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        state.load()
        yield

    app = FastAPI(title="Qwen3-TTS OpenAI-Compatible API", version="1.0.0", lifespan=lifespan)

    @app.get("/health")
    async def health():
        return {
            "status": "ok" if state.loaded else "loading",
            "model": state.served_name,
            "speakers": state.speakers,
            "languages": state.languages,
        }

    @app.get("/v1/models")
    async def list_models():
        return {
            "object": "list",
            "data": [
                {
                    "id": state.served_name,
                    "object": "model",
                    "created": 1767072000,
                    "owned_by": "qwen",
                }
            ],
        }

    @app.get("/v1/audio/voices")
    async def list_voices():
        return {
            "object": "list",
            "default_voice": state.speakers[0] if state.speakers else "Vivian",
            "voices": state.speakers,
            "openai_aliases": OPENAI_VOICE_ALIASES,
            "languages": state.languages,
        }

    @app.post("/v1/audio/speech")
    async def audio_speech(req: SpeechRequest):
        if not state.loaded:
            raise HTTPException(status_code=503, detail="模型尚未加载完成")
        fmt = req.response_format.lower()
        if fmt not in CONTENT_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"不支持的 response_format={fmt}，可选: {', '.join(CONTENT_TYPES)}",
            )

        voice = state.resolve_voice(req.voice)
        language = (req.language or "auto").strip().lower()
        instruct = (req.instruct or "").strip() or None

        def _infer():
            gen_kwargs: dict[str, Any] = {
                "text": req.input,
                "language": language,
                "speaker": voice,
            }
            if instruct:
                gen_kwargs["instruct"] = instruct
            wavs, sr = state.model.generate_custom_voice(**gen_kwargs)
            return wavs[0], int(sr)

        t0 = time.monotonic()
        async with state.lock:
            try:
                wav_data, sr = await asyncio.to_thread(_infer)
                audio_bytes = await asyncio.to_thread(encode_audio, wav_data, sr, fmt)
            except Exception as exc:
                LOG.exception("语音合成失败")
                raise HTTPException(status_code=500, detail=f"语音合成失败: {exc}") from exc

        elapsed = time.monotonic() - t0
        LOG.info(
            "合成完成: chars=%d voice=%s lang=%s fmt=%s sr=%d bytes=%d elapsed=%.2fs",
            len(req.input),
            voice,
            language,
            fmt,
            sr,
            len(audio_bytes),
            elapsed,
        )
        return Response(
            content=audio_bytes,
            media_type=CONTENT_TYPES[fmt],
            headers={
                "X-TTS-Voice": voice,
                "X-TTS-Sample-Rate": str(sr),
                "X-TTS-Elapsed": f"{elapsed:.3f}",
            },
        )

    @app.exception_handler(Exception)
    async def fallback_handler(_request, exc):
        LOG.error("未处理异常: %s", exc)
        return JSONResponse(status_code=500, content={"error": {"message": str(exc)}})

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-path",
        default=os.getenv("QWEN3_TTS_MODEL_PATH", str(Path.home() / ".cache/models/Qwen3-TTS-12Hz-1.7B-CustomVoice")),
        help="本地模型权重目录或 HuggingFace/ModelScope ID",
    )
    parser.add_argument(
        "--served-name",
        default=os.getenv("QWEN3_TTS_SERVED_NAME", "qwen3-tts"),
        help="对外暴露的模型名称",
    )
    parser.add_argument("--host", default=os.getenv("QWEN3_TTS_HOST", "127.0.0.1"), help="监听地址")
    parser.add_argument("--port", type=int, default=int(os.getenv("QWEN3_TTS_PORT", "30010")), help="监听端口")
    parser.add_argument("--device", default=os.getenv("QWEN3_TTS_DEVICE", "cuda:0"), help="推理设备")
    parser.add_argument(
        "--dtype",
        choices=("bfloat16", "float16", "float32"),
        default=os.getenv("QWEN3_TTS_DTYPE", "bfloat16"),
        help="权重精度",
    )
    parser.add_argument(
        "--attn-implementation",
        default=os.getenv("QWEN3_TTS_ATTN_IMPL", "sdpa"),
        help="注意力实现：sdpa/flash_attention_2/eager/auto",
    )
    args = parser.parse_args()

    state = TTSState(
        model_path=args.model_path,
        served_name=args.served_name,
        device=args.device,
        dtype=args.dtype,
        attn_impl=args.attn_implementation,
    )
    app = build_app(state)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
