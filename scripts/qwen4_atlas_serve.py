#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/qwen4_atlas_serve.py — cube-f22b 上 Atlas Qwen4-35B-A3B 的启停与局域网反代

用途：
  管理本机 `qwen4-atlas`（Atlas / spark serve）与 `qwen4-lan`（nginx 反代到 :11435）。
  默认内存预算约 53.5 GiB（--gpu-memory-utilization 0.44），与双机 DeepSeek vLLM 互斥。

子命令：
  status   查看容器与 /v1/models
  start    启动 Atlas（可选同时起局域网反代）
  stop     停止 Atlas（可选同时停反代）
  apply-lan 写入 nginx 配置并（重）启 qwen4-lan
  smoke    对本机回环与局域网入口做冒烟

示例：
  python3 scripts/qwen4_atlas_serve.py status
  python3 scripts/qwen4_atlas_serve.py start --with-lan
  python3 scripts/qwen4_atlas_serve.py smoke
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
ASSET_DIR = SCRIPTS_DIR / "qwen4-atlas"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from env_helper import init_env, setup_logger  # noqa: E402

LOG = setup_logger("qwen4-atlas")

ATLAS_NAME = "qwen4-atlas"
LAN_NAME = "qwen4-lan"
ATLAS_IMAGE = "ghcr.io/atlas-inf/atlas-gb10:sha-e735f1b"
NGINX_IMAGE = "nginx:1.30.8-alpine"
DEFAULT_MODEL_DIR = Path.home() / ".cache/models/Qwen4-35B-A3B-NVFP4"
DEFAULT_ENV = ASSET_DIR / "qwen4.env"
DEFAULT_NGINX_SRC = ASSET_DIR / "nginx-lan.conf"
DEFAULT_NGINX_DST = Path.home() / ".config/qwen4-lan/nginx.conf"
DEFAULT_LISTEN = ("172.19.50.70:11435", "192.168.100.10:11435")
SERVED_MODEL = "qwen4-35b-a3b-mtp"
LOOPBACK = "http://127.0.0.1:8888"


def run(cmd: list[str] | str, check: bool = True, capture: bool = False) -> str:
    if isinstance(cmd, str):
        LOG.debug("执行：%s", cmd)
        result = subprocess.run(cmd, shell=True, text=True, capture_output=True)
    else:
        LOG.debug("执行：%s", " ".join(cmd))
        result = subprocess.run(cmd, text=True, capture_output=True)
    if check and result.returncode != 0:
        raise RuntimeError(
            f"命令失败（{result.returncode}）：{cmd}\n{result.stderr.strip()}"
        )
    return (result.stdout or "").strip()


def http_json(url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    # 局域网地址必须绕过本机代理
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def container_running(name: str) -> bool:
    out = run(
        ["docker", "ps", "--filter", f"name=^{name}$", "--format", "{{.Names}}"],
        check=False,
    )
    return name in out.splitlines()


def cmd_status(_: argparse.Namespace) -> int:
    for name in (ATLAS_NAME, LAN_NAME):
        state = run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"name=^{name}$",
                "--format",
                "{{.Status}}",
            ],
            check=False,
        )
        LOG.info("%s：%s", name, state or "不存在")
    try:
        models = http_json(f"{LOOPBACK}/v1/models", timeout=5)
        ids = [m.get("id") for m in models.get("data", [])]
        LOG.info("回环 /v1/models：%s", ids)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("回环 /v1/models 不可用：%s", exc)
        return 1
    return 0


def atlas_run_args(model_dir: Path, env_file: Path, util: float) -> list[str]:
    return [
        "docker",
        "run",
        "-d",
        "--gpus",
        "all",
        "--name",
        ATLAS_NAME,
        "--cpuset-cpus",
        "5-9,15-19",
        "-p",
        "127.0.0.1:8888:8888",
        "-v",
        f"{model_dir}:/models/Qwen4-35B-A3B-NVFP4:ro",
        "--env-file",
        str(env_file),
        "-e",
        "ATLAS_MTP_GATE_FORCE=1",
        "-e",
        "ATLAS_MTP_SPEC_THINK=1",
        "-e",
        "ATLAS_MTP_MAX_SEQS=8",
        "-e",
        "ATLAS_PLE_RESIDENT=0",
        ATLAS_IMAGE,
        "serve",
        "/models/Qwen4-35B-A3B-NVFP4",
        "--host",
        "0.0.0.0",
        "--port",
        "8888",
        "--model-name",
        SERVED_MODEL,
        "--kernel-target",
        "qwen4-35b-a3b",
        "--reference-mode",
        "--gpu-memory-utilization",
        f"{util:.2f}",
        "--oom-guard-mb",
        "2048",
        "--kv-cache-dtype",
        "bf16",
        "--lm-head-dtype",
        "fp8",
        "--max-seq-len",
        "32768",
        "--max-prefill-tokens",
        "8192",
        "--max-num-seqs",
        "8",
        "--max-batch-size",
        "8",
        "--ssm-cache-slots",
        "16",
        "--vision-max-pixels",
        "1048576",
        "--enable-prefix-caching=true",
        "--fast-load-prefetch-shards",
        "--content-loop-watchdog=false",
        "--stream-loop-guards=false",
        "--speculative",
        "--num-drafts",
        "2",
        "--request-timeout",
        "3600",
        "--no-tui",
    ]


def wait_models(timeout_s: int = 300) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not container_running(ATLAS_NAME):
            logs = run(["docker", "logs", "--tail", "40", ATLAS_NAME], check=False)
            raise RuntimeError(f"{ATLAS_NAME} 已退出：\n{logs}")
        try:
            http_json(f"{LOOPBACK}/v1/models", timeout=3)
            return
        except Exception:  # noqa: BLE001
            time.sleep(5)
    raise TimeoutError(f"{timeout_s}s 内 /v1/models 未就绪")


def cmd_start(args: argparse.Namespace) -> int:
    model_dir = Path(args.model_dir)
    env_file = Path(args.env_file)
    if not model_dir.is_dir():
        LOG.error("模型目录不存在：%s", model_dir)
        return 2
    if not env_file.is_file():
        LOG.error("环境变量文件不存在：%s", env_file)
        return 2
    if container_running("qwen4-ollama"):
        LOG.warning("检测到 qwen4-ollama 仍在运行，会与 Atlas 抢统一内存；建议先 stop")
    run(["docker", "rm", "-f", ATLAS_NAME], check=False)
    run(atlas_run_args(model_dir, env_file, args.gpu_memory_utilization))
    LOG.info("已启动 %s，等待就绪…", ATLAS_NAME)
    wait_models(args.wait_s)
    LOG.info("Atlas 就绪：%s", LOOPBACK)
    if args.with_lan:
        return cmd_apply_lan(args)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    run(["docker", "rm", "-f", ATLAS_NAME], check=False)
    LOG.info("已停止 %s", ATLAS_NAME)
    if args.with_lan:
        run(["docker", "rm", "-f", LAN_NAME], check=False)
        LOG.info("已停止 %s", LAN_NAME)
    return 0


def render_nginx(listens: list[str], allows: list[str]) -> str:
    listen_lines = "\n".join(f"        listen {x};" for x in listens)
    allow_lines = "\n".join(f"        allow {x};" for x in allows)
    return f"""worker_processes 1;
error_log /dev/stderr warn;

events {{
    worker_connections 256;
}}

http {{
    access_log /dev/stdout;
    server_tokens off;

    upstream atlas_local {{
        server 127.0.0.1:8888;
        keepalive 16;
    }}

    server {{
{listen_lines}

{allow_lines}
        deny all;

        client_max_body_size 64m;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_buffering off;
        proxy_connect_timeout 30s;
        proxy_send_timeout 600s;
        proxy_read_timeout 600s;

        location = /v1/models {{
            limit_except GET {{ deny all; }}
            proxy_pass http://atlas_local;
        }}

        location = /v1/chat/completions {{
            limit_except POST {{ deny all; }}
            proxy_pass http://atlas_local;
        }}

        location / {{
            return 404;
        }}
    }}
}}
"""


def cmd_apply_lan(args: argparse.Namespace) -> int:
    listens = args.listen or list(DEFAULT_LISTEN)
    allows = args.allow or ["172.19.48.0/22", "192.168.100.0/24"]
    conf = render_nginx(listens, allows)
    dst = Path(args.nginx_dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(conf, encoding="utf-8")
    # 同步一份到脚本资产目录，便于入库对照
    if DEFAULT_NGINX_SRC.parent.is_dir():
        DEFAULT_NGINX_SRC.write_text(conf, encoding="utf-8")
    LOG.info("已写入 %s", dst)
    run(["docker", "rm", "-f", LAN_NAME], check=False)
    run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            LAN_NAME,
            "--restart",
            "unless-stopped",
            "--network",
            "host",
            "-v",
            f"{dst}:/etc/nginx/nginx.conf:ro",
            NGINX_IMAGE,
        ]
    )
    time.sleep(1)
    if not container_running(LAN_NAME):
        LOG.error("%s 启动失败", LAN_NAME)
        return 1
    LOG.info("%s 已就绪，监听 %s", LAN_NAME, ", ".join(listens))
    return 0


def cmd_smoke(args: argparse.Namespace) -> int:
    urls = [f"{LOOPBACK}/v1/models"]
    for listen in args.listen or list(DEFAULT_LISTEN):
        host = listen.rsplit(":", 1)[0]
        port = listen.rsplit(":", 1)[1]
        urls.append(f"http://{host}:{port}/v1/models")
    ok = True
    for url in urls:
        try:
            models = http_json(url, timeout=10)
            ids = [m.get("id") for m in models.get("data", [])]
            LOG.info("OK %s → %s", url, ids)
        except Exception as exc:  # noqa: BLE001
            LOG.error("FAIL %s → %s", url, exc)
            ok = False
    chat_url = f"{LOOPBACK}/v1/chat/completions"
    if args.listen:
        host, port = args.listen[0].rsplit(":", 1)
        chat_url = f"http://{host}:{port}/v1/chat/completions"
    try:
        resp = http_json(
            chat_url,
            payload={
                "model": SERVED_MODEL,
                "messages": [{"role": "user", "content": "用一句话介绍你自己"}],
                "max_tokens": 64,
                "reasoning_effort": "low",
            },
            timeout=180,
        )
        msg = resp["choices"][0]["message"]
        usage = resp.get("usage") or {}
        LOG.info(
            "chat content=%r ttft_ms=%s tok/s=%s",
            (msg.get("content") or "")[:120],
            usage.get("time_to_first_token_ms"),
            usage.get("response_token/s"),
        )
    except Exception as exc:  # noqa: BLE001
        LOG.error("chat 失败：%s", exc)
        ok = False
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="管理本机 Atlas Qwen4 与局域网反代")
    p.add_argument(
        "--model-dir",
        default=os.getenv("QWEN4_ATLAS_MODEL_DIR", str(DEFAULT_MODEL_DIR)),
        help="本地权重目录",
    )
    p.add_argument(
        "--env-file",
        default=os.getenv("QWEN4_ATLAS_ENV", str(DEFAULT_ENV)),
        help="ATLAS_* 环境变量文件",
    )
    p.add_argument(
        "--gpu-memory-utilization",
        type=float,
        default=float(os.getenv("QWEN4_ATLAS_GPU_UTIL", "0.44")),
        help="统一内存占用上限比例，默认 0.44（约 53.5 GiB）",
    )
    p.add_argument(
        "--listen",
        action="append",
        default=None,
        help="局域网监听 host:port，可重复；默认管理网+CX7",
    )
    p.add_argument(
        "--allow",
        action="append",
        default=None,
        help="允许来源 CIDR，可重复",
    )
    p.add_argument(
        "--nginx-dst",
        default=str(DEFAULT_NGINX_DST),
        help="nginx.conf 落盘路径",
    )
    p.add_argument("--wait-s", type=int, default=300, help="start 等待 /v1/models 秒数")

    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="查看状态")
    sp = sub.add_parser("start", help="启动 Atlas")
    sp.add_argument("--with-lan", action="store_true", help="同时 apply-lan")
    sp = sub.add_parser("stop", help="停止 Atlas")
    sp.add_argument("--with-lan", action="store_true", help="同时停 qwen4-lan")
    sub.add_parser("apply-lan", help="配置并启动局域网反代")
    sub.add_parser("smoke", help="冒烟验证")
    return p


def main(argv: list[str] | None = None) -> int:
    init_env()
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "status": cmd_status,
        "start": cmd_start,
        "stop": cmd_stop,
        "apply-lan": cmd_apply_lan,
        "smoke": cmd_smoke,
    }
    try:
        return handlers[args.cmd](args)
    except Exception as exc:  # noqa: BLE001
        LOG.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
