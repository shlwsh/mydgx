#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/deploy_qwen4_ollama.py - 把本机 Qwen4 Ollama 服务复制部署到另一台 DGX 节点

用途：
  本机（cube-0137）已用 Ollama 容器 `qwen4-ollama` 跑 Qwen4，并通过 `qwen4-lan`
  的 nginx 在管理网、CX-7 直连口上做只读/推理反代。本脚本把这套东西原样复制到
  目标节点：同步镜像、同步模型卷、写同样的 nginx 配置、起同名容器，最后验收。

用法：
  .venv/bin/python scripts/deploy_qwen4_ollama.py --target 172.19.50.70 \\
      --listen 172.19.50.70:11435 --listen 192.168.100.10:11435

  目标地址、账号和监听地址也可以写在根目录 .env 里（推荐）：
      QWEN4_TARGET=192.168.100.10
      QWEN4_TARGET_USER=winbot
      QWEN4_LISTEN=172.19.50.70:11435,192.168.100.10:11435

注意：
  1. 默认从本机 `qwen4-ollama` 容器读取 OLLAMA_* 环境变量，保证两端一致；
  2. 模型卷约 35 GB，走 ssh tar 流同步，重复执行会按远端体积自动跳过；
  3. GB10 是统一内存，Ollama 常驻会占约 21 GB。目标节点要跑双机 vLLM 前先停掉
     `qwen4-ollama`，否则会挤占 DeepSeek 的显存余量。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from env_helper import init_env, setup_logger  # noqa: E402

LOG = setup_logger("qwen4-deploy")

LOCAL_OLLAMA_CONTAINER = "qwen4-ollama"
LOCAL_LAN_CONTAINER = "qwen4-lan"
OLLAMA_IMAGE = "ollama/ollama:0.40.21"
NGINX_IMAGE = "nginx:1.30.8-alpine"
DEFAULT_VOLUME = "qwen4-ollama-models"
DEFAULT_MODEL = "qwen4:35b-a3b-q4_K_M"
DEFAULT_ALLOW = ("172.19.48.0/22", "192.168.100.0/24")


def run(cmd: str, dry_run: bool = False, capture: bool = False) -> str:
    """执行 shell 命令；capture=True 时返回标准输出。"""
    LOG.debug("执行：%s", cmd)
    if dry_run:
        LOG.info("[dry-run] %s", cmd)
        return ""
    if capture:
        result = subprocess.run(cmd, shell=True, text=True, capture_output=True)
        if result.returncode != 0:
            raise RuntimeError(f"命令失败：{cmd}\n{result.stderr.strip()}")
        return result.stdout.strip()
    subprocess.run(cmd, shell=True, check=True)
    return ""


def ssh_base(target: str, user: str) -> str:
    return f"ssh -o BatchMode=yes -o ConnectTimeout=10 {shlex.quote(user + '@' + target)}"


def remote(target: str, user: str, command: str, dry_run: bool = False, capture: bool = False) -> str:
    return run(f"{ssh_base(target, user)} {shlex.quote(command)}", dry_run=dry_run, capture=capture)


def local_envs(container: str) -> list[str]:
    """读取本机容器的 OLLAMA_* 环境变量，部署到目标节点时保持一致。"""
    raw = run(f"docker inspect {shlex.quote(container)} --format '{{{{json .Config.Env}}}}'", capture=True)
    envs = [item for item in json.loads(raw) if item.startswith("OLLAMA_")]
    if not envs:
        raise RuntimeError(f"容器 {container} 没有读到 OLLAMA_* 环境变量")
    return envs


def local_volume_bytes(volume: str) -> int:
    out = run(
        f"docker run --rm --entrypoint du -v {shlex.quote(volume)}:/src:ro {OLLAMA_IMAGE} -sb /src",
        capture=True,
    )
    return int(out.split()[0])


def remote_volume_bytes(target: str, user: str, volume: str) -> int:
    out = remote(
        target,
        user,
        f"docker run --rm --entrypoint du -v {volume}:/dst {OLLAMA_IMAGE} -sb /dst",
        capture=True,
    )
    return int(out.split()[0])


def sync_images(target: str, user: str, dry_run: bool) -> None:
    LOG.info("同步镜像 %s、%s 到 %s", OLLAMA_IMAGE, NGINX_IMAGE, target)
    run(
        f"docker save {OLLAMA_IMAGE} {NGINX_IMAGE} | {ssh_base(target, user)} 'docker load'",
        dry_run=dry_run,
    )


def sync_model_volume(
    target: str, user: str, volume: str, force: bool, dry_run: bool
) -> None:
    remote(target, user, f"docker volume create {volume}", dry_run=dry_run)
    if not force:
        src = local_volume_bytes(volume)
        dst = remote_volume_bytes(target, user, volume)
        if dst >= src and dst > 0:
            LOG.info("目标卷已有完整模型（%d 字节），跳过同步", dst)
            return
        LOG.info("目标卷当前 %d 字节，本机 %d 字节，开始同步", dst, src)

    LOG.info("同步模型卷（约 35 GB，走 ssh tar 流）……")
    run(
        f"docker run --rm --entrypoint tar -v {shlex.quote(volume)}:/src:ro {OLLAMA_IMAGE} -C /src -cf - . "
        f"| {ssh_base(target, user)} {shlex.quote(f'docker run --rm -i --entrypoint tar -v {volume}:/dst {OLLAMA_IMAGE} -C /dst -xf -')}",
        dry_run=dry_run,
    )


def render_nginx(listen: list[str], allow: list[str], upstream_port: int) -> str:
    listen_lines = "\n".join(f"        listen {addr};" for addr in listen)
    allow_lines = "\n".join(f"        allow {cidr};" for cidr in allow)
    return f"""worker_processes 1;
error_log /dev/stderr warn;

events {{
    worker_connections 256;
}}

http {{
    access_log /dev/stdout;
    server_tokens off;

    upstream ollama_local {{
        server 127.0.0.1:{upstream_port};
        keepalive 16;
    }}

    server {{
{listen_lines}

{allow_lines}
        deny all;

        client_max_body_size 64m;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_connect_timeout 30s;
        proxy_send_timeout 600s;
        proxy_read_timeout 600s;

        location ~ ^/(api/(version|tags|ps)|v1/models)$ {{
            limit_except GET {{ deny all; }}
            proxy_pass http://ollama_local;
        }}

        location ~ ^/(api/(chat|generate)|v1/chat/completions)$ {{
            limit_except POST {{ deny all; }}
            proxy_pass http://ollama_local;
        }}

        location / {{
            return 404;
        }}
    }}
}}
"""


def install_nginx_conf(target: str, user: str, content: str, dry_run: bool) -> None:
    remote_dir = "~/.config/qwen4-lan"
    remote(target, user, f"mkdir -p {remote_dir}", dry_run=dry_run)
    remote(target, user, f"cat > {remote_dir}/nginx.conf <<'QWEN4_NGINX_CONF'\n{content}QWEN4_NGINX_CONF", dry_run=dry_run)
    LOG.debug("nginx 配置已写入远端：%s", remote_dir)


def start_containers(
    target: str,
    user: str,
    envs: list[str],
    volume: str,
    model: str,
    host_port: int,
    dry_run: bool,
) -> None:
    env_flags = " ".join(f"-e {shlex.quote(item)}" for item in envs)
    remote(
        target,
        user,
        f"docker rm -f {LOCAL_OLLAMA_CONTAINER} {LOCAL_LAN_CONTAINER} >/dev/null 2>&1 || true",
        dry_run=dry_run,
    )
    remote(
        target,
        user,
        f"docker run -d --name {LOCAL_OLLAMA_CONTAINER} --restart unless-stopped --gpus all "
        f"-p 127.0.0.1:{host_port}:11434 -v {volume}:/root/.ollama {env_flags} {OLLAMA_IMAGE}",
        dry_run=dry_run,
    )
    remote(
        target,
        user,
        f"docker run -d --name {LOCAL_LAN_CONTAINER} --restart unless-stopped --network host "
        f"-v $HOME/.config/qwen4-lan/nginx.conf:/etc/nginx/nginx.conf:ro {NGINX_IMAGE}",
        dry_run=dry_run,
    )
    LOG.info("容器已启动，等待 Ollama 就绪……")
    if dry_run:
        return
    for _ in range(30):
        time.sleep(2)
        try:
            code = urllib.request.urlopen(f"http://{target}:{host_port}/api/version", timeout=3).status
            if code == 200:
                break
        except Exception:  # noqa: BLE001
            continue
    LOG.info("Ollama 端口探测结束")


def verify(target: str, listen: list[str], model: str, host_port: int, smoke_test: bool) -> bool:
    ok = True
    for addr in listen:
        base = f"http://{addr}"
        try:
            with urllib.request.urlopen(f"{base}/api/tags", timeout=10) as resp:
                tags = json.loads(resp.read().decode())
            names = [item["name"] for item in tags.get("models", [])]
            LOG.info("%s 可用，模型：%s", base, ", ".join(names) or "无")
            if model not in names:
                LOG.error("%s 上缺少模型 %s", base, model)
                ok = False
        except (urllib.error.URLError, OSError) as exc:
            LOG.error("访问 %s 失败：%s", base, exc)
            ok = False
    if smoke_test:
        payload = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": "用一句话介绍你自己"}],
                "stream": False,
                "options": {"num_predict": 48},
            }
        ).encode()
        req = urllib.request.Request(
            f"http://{listen[0]}/api/chat", data=payload, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode())
            text = (data.get("message") or {}).get("content") or (data.get("message") or {}).get("thinking") or ""
            LOG.info("真实推理返回：%s", text.strip()[:200])
            ok = ok and bool(data.get("done"))
        except (urllib.error.URLError, OSError) as exc:
            LOG.error("真实推理失败：%s", exc)
            ok = False
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(
        description="把本机 Qwen4 Ollama + nginx 反代复制部署到目标 DGX 节点",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
        "  .venv/bin/python scripts/deploy_qwen4_ollama.py --target 172.19.50.70 \\\n"
        "      --listen 172.19.50.70:11435 --listen 192.168.100.10:11435 --smoke-test\n",
    )
    parser.add_argument("--target", default=os.getenv("QWEN4_TARGET"), help="目标节点 SSH 地址（或 .env 的 QWEN4_TARGET）")
    parser.add_argument("--ssh-user", default=os.getenv("QWEN4_TARGET_USER", "winbot"), help="目标节点账号，默认 winbot")
    parser.add_argument(
        "--listen",
        action="append",
        default=None,
        help="nginx 监听地址，可重复；默认读 .env 的 QWEN4_LISTEN（逗号分隔）",
    )
    parser.add_argument("--allow", action="append", default=None, help="允许的网段，可重复，默认 172.19.48.0/22 与 192.168.100.0/24")
    parser.add_argument("--model", default=os.getenv("QWEN4_MODEL", DEFAULT_MODEL), help="模型名，默认 %(default)s")
    parser.add_argument("--volume", default=DEFAULT_VOLUME, help="Ollama 模型卷名，默认 %(default)s")
    parser.add_argument("--host-port", type=int, default=11435, help="Ollama 在目标机回环上的端口，默认 %(default)s")
    parser.add_argument("--skip-images", action="store_true", help="跳过镜像同步（目标机已有镜像时）")
    parser.add_argument("--skip-model", action="store_true", help="跳过模型卷同步（目标机已有完整模型时）")
    parser.add_argument("--force-model", action="store_true", help="强制重新同步模型卷")
    parser.add_argument("--smoke-test", action="store_true", help="验收时打一次真实 chat 请求")
    parser.add_argument("--dry-run", action="store_true", help="只打印命令，不实际执行")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    args = parser.parse_args()

    if args.debug:
        LOG.setLevel(logging.DEBUG)

    init_env()
    if not args.target:
        parser.error("必须提供 --target 或设置 .env 的 QWEN4_TARGET")
    if args.listen:
        listen = args.listen
    else:
        listen = [item.strip() for item in os.getenv("QWEN4_LISTEN", "").split(",") if item.strip()]
    if not listen:
        parser.error("必须提供 --listen 或设置 .env 的 QWEN4_LISTEN")
    allow = args.allow or list(DEFAULT_ALLOW)

    LOG.info("部署目标：%s@%s，模型 %s", args.ssh_user, args.target, args.model)
    LOG.info("nginx 监听：%s；放行：%s", ", ".join(listen), ", ".join(allow))

    envs = local_envs(LOCAL_OLLAMA_CONTAINER)
    LOG.info("沿用本机 Ollama 环境变量：%s", ", ".join(item.split("=")[0] for item in envs))

    if not args.skip_images:
        sync_images(args.target, args.ssh_user, args.dry_run)
    if not args.skip_model:
        sync_model_volume(args.target, args.ssh_user, args.volume, args.force_model, args.dry_run)

    install_nginx_conf(args.target, args.ssh_user, render_nginx(listen, allow, args.host_port), args.dry_run)
    start_containers(args.target, args.ssh_user, envs, args.volume, args.model, args.host_port, args.dry_run)

    if args.dry_run:
        LOG.info("dry-run 结束，未做任何变更")
        return 0
    ok = verify(args.target, listen, args.model, args.host_port, args.smoke_test)
    if ok:
        LOG.info("部署完成：%s", ", ".join(f"http://{a}" for a in listen))
        return 0
    LOG.error("部署已完成，但验收未全部通过，请查看上面的错误")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        LOG.error("外部命令执行失败：%s", exc)
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        LOG.error("部署失败：%s", exc)
        sys.exit(1)
