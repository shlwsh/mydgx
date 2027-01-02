#!/usr/bin/env python3
"""MiniMax-H3-Image 健康守护脚本：仅在容器运行中且 Scheduler 退出时按冷却期自动重启。"""

import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

LOG = logging.getLogger("minimax-h3-watchdog")
CONTAINER = "minimax-h3-image"
STATE_FILE = Path.home() / ".config/minimax-h3-image-gateway/watchdog-state.json"
LOCAL_HTTP = build_opener(ProxyHandler({}))


def inspect_container() -> tuple[str, float]:
    """返回容器状态与已运行时长（秒）。"""
    out = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.State.Status}} {{.State.StartedAt}}", CONTAINER],
        text=True,
    ).strip()
    status, started_raw = out.split(" ", 1)
    # 兼容纳秒精度时间戳
    ts = started_raw.replace("Z", "+00:00")
    if "." in ts:
        head, tail = ts.split(".", 1)
        frac, tz = (tail.split("+", 1)[0], "+" + tail.split("+", 1)[1]) if "+" in tail else (tail, "+00:00")
        ts = f"{head}.{frac[:6]}{tz}"
    started_at = datetime.fromisoformat(ts)
    uptime = (datetime.now(timezone.utc) - started_at).total_seconds()
    return status, uptime


def probe_health(port: int) -> tuple[int, str]:
    try:
        with LOCAL_HTTP.open(f"http://127.0.0.1:{port}/health", timeout=8) as resp:
            return resp.status, resp.read(2048).decode("utf-8", errors="replace")
    except HTTPError as exc:
        return exc.code, exc.read(2048).decode("utf-8", errors="replace")
    except Exception as exc:
        return 0, repr(exc)


def load_last_restart() -> float:
    if not STATE_FILE.is_file():
        return 0.0
    try:
        return float(json.loads(STATE_FILE.read_text(encoding="utf-8")).get("last_restart", 0.0))
    except Exception:
        return 0.0


def save_last_restart(now: float) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"last_restart": now}, indent=2), encoding="utf-8")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=int(os.getenv("MINIMAX_H3_IMAGE_PORT", "30000")), help="本机 API 端口")
    parser.add_argument("--min-uptime", type=int, default=600, help="跳过冷启动加载窗口的最短运行时长（秒）")
    parser.add_argument("--cooldown", type=int, default=1800, help="两次自动重启之间的冷却时间（秒）")
    parser.add_argument("--dry-run", action="store_true", help="仅检查并打印动作，不实际重启")
    args = parser.parse_args()

    try:
        status, uptime = inspect_container()
    except subprocess.CalledProcessError:
        LOG.info("容器 %s 不存在，跳过", CONTAINER)
        return

    if status != "running":
        LOG.info("容器 %s 状态为 %s（非运行中），跳过", CONTAINER, status)
        return

    if uptime < args.min_uptime:
        LOG.info("容器 %s 运行仅 %.0fs（< %ds 启动窗口），跳过", CONTAINER, uptime, args.min_uptime)
        return

    code, body = probe_health(args.port)
    if code == 200:
        LOG.info("健康检查正常（HTTP 200，uptime=%.0fs）", uptime)
        return

    if "Scheduler worker exited" not in body:
        LOG.warning("健康检查非 200（HTTP %d），但非 Scheduler 退出：%s", code, body[:200])
        return

    now = time.time()
    elapsed_since_last = now - load_last_restart()
    if elapsed_since_last < args.cooldown:
        LOG.warning(
            "检测到 Scheduler worker exited，但距上次重启仅 %.0fs（< %ds 冷却期），暂不重启",
            elapsed_since_last,
            args.cooldown,
        )
        return

    if args.dry_run:
        LOG.warning("[dry-run] 检测到 Scheduler worker exited，将执行 docker restart -t 30 %s", CONTAINER)
        return

    LOG.warning("检测到 Scheduler worker exited，自动执行 docker restart -t 30 %s", CONTAINER)
    subprocess.run(["docker", "restart", "-t", "30", CONTAINER], check=True)
    save_last_restart(now)
    LOG.info("已触发容器 %s 自动重启", CONTAINER)


if __name__ == "__main__":
    main()
