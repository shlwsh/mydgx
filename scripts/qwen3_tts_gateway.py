#!/usr/bin/env python3
"""管理仅供 LiteLLM 使用的 Qwen3-TTS 内网反代。"""

import argparse
from ipaddress import IPv4Address
import logging
import os
from pathlib import Path
import subprocess


LOG = logging.getLogger("qwen3-tts-gateway")
CONTAINER = "qwen3-tts-gateway"
NGINX_IMAGE = "nginx:1.30.8-alpine"


def run(*args):
    subprocess.run(args, check=True)


def configure(args):
    if args.listen_ip is None or args.gateway_ip is None:
        raise ValueError("请提供内网监听地址和网关来源地址")
    config = f"""events {{}}
http {{
    access_log /dev/stdout;
    error_log /dev/stderr warn;
    server {{
        listen {args.listen_ip}:{args.port};
        allow {args.gateway_ip};
        deny all;
        client_max_body_size 16m;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Authorization "";

        location = /health {{
            limit_except GET {{ deny all; }}
            proxy_pass http://127.0.0.1:{args.upstream_port};
        }}
        location = /v1/models {{
            limit_except GET {{ deny all; }}
            proxy_pass http://127.0.0.1:{args.upstream_port};
        }}
        location = /v1/audio/voices {{
            limit_except GET {{ deny all; }}
            proxy_pass http://127.0.0.1:{args.upstream_port};
        }}
        location = /v1/audio/speech {{
            limit_except POST {{ deny all; }}
            proxy_pass http://127.0.0.1:{args.upstream_port};
        }}
        location / {{ return 404; }}
    }}
}}
"""
    if args.dry_run:
        print(config)
        return
    directory = Path.home() / ".config" / CONTAINER
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "nginx.conf"
    candidate = path.with_suffix(".candidate")
    candidate.write_text(config, encoding="utf-8")
    run(
        "docker", "run", "--rm", "--network", "host",
        "-v", f"{candidate}:/etc/nginx/nginx.conf:ro",
        NGINX_IMAGE, "nginx", "-t",
    )
    exists = subprocess.run(
        ["docker", "container", "inspect", CONTAINER],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    changed = not path.exists() or path.read_text(encoding="utf-8") != config
    candidate.replace(path)
    if exists and changed:
        run("docker", "rm", "-f", CONTAINER)
        exists = False
    if exists:
        run("docker", "start", CONTAINER)
    else:
        run(
            "docker", "run", "-d", "--name", CONTAINER,
            "--restart", "unless-stopped", "--network", "host",
            "-v", f"{path}:/etc/nginx/nginx.conf:ro",
            NGINX_IMAGE,
        )
    LOG.info("TTS 反代已启动，入口 %s:%s，网关来源 %s", args.listen_ip, args.port, args.gateway_ip)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("apply", "status", "stop"))
    parser.add_argument("--listen-ip", type=IPv4Address, default=os.getenv("QWEN3_TTS_BRIDGE_LISTEN_IP"), help="反代监听的直连接口地址")
    parser.add_argument("--gateway-ip", type=IPv4Address, default=os.getenv("QWEN3_TTS_BRIDGE_GATEWAY_IP"), help="放行的 LiteLLM 网关来源地址")
    parser.add_argument("--port", type=int, default=30011, help="直连接口反代端口")
    parser.add_argument("--upstream-port", type=int, default=30010, help="本机 TTS 服务端口")
    parser.add_argument("--dry-run", action="store_true", help="输出 nginx 配置以供预演")
    args = parser.parse_args()
    if not all(1 <= port <= 65535 for port in (args.port, args.upstream_port)):
        parser.error("端口必须在 1 到 65535 之间")
    if args.action == "apply":
        if args.listen_ip is None or args.gateway_ip is None:
            parser.error("请提供 --listen-ip 和 --gateway-ip")
        configure(args)
    elif args.action == "status":
        run("docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$")
    else:
        run("docker", "stop", CONTAINER)


if __name__ == "__main__":
    main()
