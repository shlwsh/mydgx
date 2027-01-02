#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机 Orca 多 Agent IDE（stablyai/orca）安装、检查与启动工具。

说明：
    Orca 是开源的 Agent Development Environment（ADE），用于在独立 git worktree 中
    并行运行 OpenCode / Codex / Antigravity / Cursor CLI 等多个 AI 编码代理。
    Linux 下桌面应用包名为 orca-ide，CLI 命令也是 orca-ide；/usr/bin/orca 是
    GNOME 屏幕阅读器，二者不要混用，也不要创建覆盖 /usr/bin/orca 的软链。

子命令：
    check    检查安装、桌面项、进程与已发现的 AI Agent
    install  下载并安装最新（或指定版本）orca-ide .deb，可 --dry-run 预演
    launch   在当前桌面会话启动 Orca（后台常驻，不阻塞终端）

典型用法：
    python3 scripts/workstation/install_orca_ide.py check
    python3 scripts/workstation/install_orca_ide.py install --dry-run
    python3 scripts/workstation/install_orca_ide.py install
    python3 scripts/workstation/install_orca_ide.py launch

详细说明见 `docs-md/workstation/Orca多Agent-IDE安装与接入说明_v1.0_20261221.md`。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desktop_common import sudo_password  # noqa: E402

LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger("install_orca_ide")

REPO = "stablyai/orca"
PACKAGE = "orca-ide"
BINARY = Path("/opt/Orca/orca-ide")
CLI = Path("/usr/bin/orca-ide")
DESKTOP = Path("/usr/share/applications/orca-ide.desktop")
ICON = Path("/usr/share/icons/hicolor/512x512/apps/orca-ide.png")
DOWNLOAD_DIR = ROOT / "temp" / "orca-dl"
LOG_DIR = ROOT / "temp"

ARCH_MAP = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}


def _env() -> dict[str, str]:
    return os.environ.copy()


def run(command: list[str], *, check: bool = True, timeout: int | None = None,
        sudo_pass: str | None = None, keep_env: bool = True) -> subprocess.CompletedProcess:
    """执行命令；传入 sudo_pass 时以 sudo -S -E 执行，口令走 stdin。"""
    real_cmd = list(command)
    stdin_data = None
    if sudo_pass is not None:
        real_cmd = ["sudo", "-S", "-p", ""]
        if keep_env and (os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")):
            real_cmd.append("-E")
        real_cmd += list(command)
        stdin_data = sudo_pass + "\n"
    logger.debug("执行命令：%s", " ".join(real_cmd))
    result = subprocess.run(
        real_cmd, input=stdin_data, text=True, capture_output=True,
        timeout=timeout, env=_env(),
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"命令失败（{result.returncode}）：{' '.join(real_cmd)}\n"
            f"stdout: {(result.stdout or '').strip()[-2000:]}\n"
            f"stderr: {(result.stderr or '').strip()[-2000:]}"
        )
    return result


def detect_arch() -> str:
    machine = platform.machine()
    if machine not in ARCH_MAP:
        raise SystemExit(f"不支持的 CPU 架构：{machine}")
    return ARCH_MAP[machine]


def installed_version() -> str | None:
    r = run(["dpkg-query", "-W", "-f=${Version}", PACKAGE], check=False)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def latest_release() -> tuple[str, str]:
    """返回 (tag, version)，例如 ('v1.4.316', '1.4.316')。优先 gh，其次跳转 URL。"""
    if shutil.which("gh"):
        r = run(["gh", "release", "view", "--repo", REPO, "--json", "tagName", "-q", ".tagName"],
                check=False, timeout=60)
        tag = r.stdout.strip()
        if r.returncode == 0 and tag:
            return tag, tag.lstrip("v")
    r = run(["curl", "-fsSL", "-o", "/dev/null", "-w", "%{url_effective}",
             f"https://github.com/{REPO}/releases/latest"], check=False, timeout=60)
    url = r.stdout.strip()
    m = re.search(r"/tag/([^/]+)$", url)
    if r.returncode != 0 or not m:
        raise RuntimeError("无法获取最新 release（gh 与 curl 均失败），请检查网络或代理")
    tag = m.group(1)
    return tag, tag.lstrip("v")


def deb_name(version: str, arch: str) -> str:
    return f"orca-ide_{version}_{arch}.deb"


def download_deb(tag: str, version: str, arch: str, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / deb_name(version, arch)
    url = f"https://github.com/{REPO}/releases/download/{tag}/{dest.name}"
    if dest.is_file() and dest.stat().st_size > 50_000_000:
        logger.info("复用已下载安装包：%s", dest)
        return dest
    logger.info("下载 %s", url)
    if shutil.which("gh"):
        r = run(["gh", "release", "download", "--repo", REPO, "--pattern", dest.name,
                 "--dir", str(target_dir), "--clobber"], check=False, timeout=1800)
        if r.returncode == 0 and dest.is_file():
            return dest
        logger.warning("gh 下载失败，改用 curl：%s", (r.stderr or "").strip()[-300:])
    r = run(["curl", "-fL", "--retry", "3", "--connect-timeout", "30",
             "-o", str(dest), url], check=False, timeout=1800)
    if r.returncode != 0 or not dest.is_file():
        raise RuntimeError(f"下载失败：{url}\n{(r.stderr or '').strip()[-500:]}")
    return dest


def apt_update_if_needed(sudo_pass: str) -> None:
    """缺少依赖时刷新 apt 索引，避免 xdotool/xclip 无法安装。"""
    lists = Path("/var/lib/apt/lists")
    has_lists = any(p.name.endswith("_Packages") for p in lists.iterdir()) if lists.is_dir() else False
    if has_lists:
        return
    logger.info("apt 索引为空，先执行 apt-get update")
    r = run(["apt-get", "-o", "Acquire::ForceIPv4=true", "update"],
            sudo_pass=sudo_pass, check=False, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"apt-get update 失败：\n{(r.stderr or '').strip()[-1500:]}")


def cmd_install(args: argparse.Namespace) -> int:
    arch = detect_arch()
    if args.deb:
        deb = Path(args.deb).expanduser().resolve()
        if not deb.is_file():
            raise SystemExit(f"安装包不存在：{deb}")
    else:
        tag, version = (args.tag, args.tag.lstrip("v")) if args.tag else latest_release()
        if args.version:
            version = args.version
            tag = version if version.startswith("v") else f"v{version}"
            if args.version.startswith("v"):
                tag = args.version
        deb = DOWNLOAD_DIR / deb_name(version, arch)
        if args.dry_run:
            logger.info("[预演] 将下载并安装：%s（tag %s，架构 %s）", deb.name, tag, arch)
            logger.info("[预演] 目标位置：/opt/Orca，命令入口 /usr/bin/orca-ide，桌面项 %s", DESKTOP)
            return 0
        if not deb.is_file():
            deb = download_deb(tag, version, arch, DOWNLOAD_DIR)

    logger.info("安装包：%s（%s）", deb, f"{deb.stat().st_size / 1e6:.1f} MB")
    if args.dry_run:
        logger.info("[预演] 将执行：apt-get install -y %s", deb)
        return 0

    sudo_pass = sudo_password(args.sudo_pass)
    apt_update_if_needed(sudo_pass)
    r = run(["apt-get", "-o", "Acquire::ForceIPv4=true", "install", "-y", str(deb)],
            sudo_pass=sudo_pass, check=False, timeout=1800)
    if r.returncode != 0 and "无法修正错误" in (r.stdout or "") + (r.stderr or ""):
        logger.warning("依赖解析失败，刷新 apt 索引后重试")
        run(["apt-get", "-o", "Acquire::ForceIPv4=true", "update"],
            sudo_pass=sudo_pass, check=False, timeout=600)
        r = run(["apt-get", "-o", "Acquire::ForceIPv4=true", "install", "-y", str(deb)],
                sudo_pass=sudo_pass, check=False, timeout=1800)
    if r.returncode != 0:
        logger.error("安装失败：\n%s\n%s", (r.stdout or "")[-3000:], (r.stderr or "")[-2000:])
        return 1
    logger.info("orca-ide 已安装：%s", installed_version())
    return cmd_check(args)


def _orca_flag(proc_text: str) -> bool:
    return "/opt/Orca/orca-ide" in proc_text


def cmd_check(_args: argparse.Namespace) -> int:
    ok = True
    version = installed_version()
    if version:
        logger.info("软件包：%s %s", PACKAGE, version)
    else:
        logger.error("软件包 %s 未安装", PACKAGE)
        ok = False

    if CLI.exists():
        r = run([str(CLI), "--version"], check=False, timeout=30)
        cli_ver = (r.stdout or "").strip().splitlines()[0] if r.stdout else ""
        logger.info("命令入口：%s → %s，版本 %s", CLI, CLI.resolve(), cli_ver or "未知")
    else:
        logger.error("缺少命令入口 %s", CLI)
        ok = False

    for path, label in ((BINARY, "主程序"), (DESKTOP, "桌面项"), (ICON, "图标")):
        exists = path.exists()
        logger.info("%s：%s %s", label, path, "存在" if exists else "缺失")
        ok = ok and exists

    ps = run(["pgrep", "-af", "/opt/Orca/orca-ide"], check=False)
    running = [line for line in ps.stdout.splitlines() if _orca_flag(line)]
    if running:
        logger.info("Orca 进程：运行中（%d 个进程，主进程 PID %s）",
                    len(running), running[0].split()[0])
    else:
        logger.info("Orca 进程：未运行（可用 launch 子命令启动）")

    if CLI.exists():
        r = run([str(CLI), "agent", "installed", "--json"], check=False, timeout=30)
        agents = []
        if r.returncode == 0 and r.stdout.strip():
            try:
                data = json.loads(r.stdout)
                agents = data.get("result", {}).get("agents", [])
            except json.JSONDecodeError:
                pass
            if agents:
                logger.info("已发现 Agent：%s", ", ".join(f"{a['name']}({a['id']})" for a in agents))
            else:
                logger.info("已发现 Agent：无（至少安装一个 CLI Agent 后再在 Orca 中选择）")

    logger.info("检查结论：%s", "✅ 正常" if ok else "❌ 异常")
    return 0 if ok else 1


def cmd_launch(args: argparse.Namespace) -> int:
    if not CLI.exists():
        logger.error("尚未安装 orca-ide，请先执行 install")
        return 1
    ps = run(["pgrep", "-af", "/opt/Orca/orca-ide"], check=False)
    if any(_orca_flag(line) for line in ps.stdout.splitlines()):
        logger.info("Orca 已在运行，直接检查状态")
    else:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / "orca-open.log"
        env = _env()
        if args.display:
            env["DISPLAY"] = args.display
        with open(log_path, "ab") as log:
            subprocess.Popen(
                [str(CLI), "open"], stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, env=env, cwd=str(ROOT),
            )
        logger.info("已发起启动：%s open（日志 %s，DISPLAY=%s）",
                    CLI, log_path, env.get("DISPLAY", "未设置"))
        time.sleep(8)
    r = run([str(CLI), "status"], check=False, timeout=30)
    text = (r.stdout or "").strip()
    print(text)
    ready = "runtimeReachable: true" in text
    logger.info("启动结论：%s", "✅ 运行正常" if ready else "⚠️ 运行时尚未就绪，请查看日志或稍后重试 status")
    return 0 if ready else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="本机 Orca 多 Agent IDE（orca-ide）安装、检查与启动工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出 DEBUG 日志")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="检查安装状态、进程与已发现的 AI Agent")
    p_check.set_defaults(func=cmd_check)

    p_install = sub.add_parser("install", help="下载并安装 orca-ide .deb")
    p_install.add_argument("--deb", help="使用本地 .deb 安装包，不走网络")
    p_install.add_argument("--tag", help="指定 GitHub release tag，例如 v1.4.316")
    p_install.add_argument("--version", help="指定版本号（默认取最新 release）")
    p_install.add_argument("--sudo-pass", help="本机 sudo 口令（默认读 .env 的 LOCAL_SUDO_PASS）")
    p_install.add_argument("--dry-run", action="store_true", help="只显示将执行的动作")
    p_install.set_defaults(func=cmd_install)

    p_launch = sub.add_parser("launch", help="在当前桌面会话启动 Orca 并检查运行时状态")
    p_launch.add_argument("--display", help="指定 X11 DISPLAY，例如 :10（默认继承当前环境）")
    p_launch.set_defaults(func=cmd_launch)

    args = parser.parse_args()
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
