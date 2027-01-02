#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/workstation/install_mp4_player.py - 本机 MP4 播放器（VLC）安装、默认关联与验证

对应文档：
    docs-md/workstation/本机MP4播放器VLC安装说明_v1.0_20261225.md

子命令：
    check      只读检查 vlc 安装状态与 video/mp4 默认应用（默认）
    apply      幂等安装 VLC，并把 video/mp4 默认应用设为 VLC
    verify     验证 VLC 版本、MP4/H.264 解码插件与默认关联
    rollback   取消默认关联，可选卸载 VLC

示例：
    python3 scripts/workstation/install_mp4_player.py check
    python3 scripts/workstation/install_mp4_player.py apply --dry-run
    python3 scripts/workstation/install_mp4_player.py apply
    python3 scripts/workstation/install_mp4_player.py verify
    python3 scripts/workstation/install_mp4_player.py rollback --remove-package

说明：
    * sudo 口令按 LOCAL_SUDO_PASS → NODE123_RDP_PASS → SSH_NODE123_PASS 顺序读取，不写死在代码里。
    * 本机为 aarch64 Ubuntu 24.04 + XRDP/GNOME on X11，VLC 3.x 自带 libavcodec，可解 H.264/H.265 MP4。
    * 原 GNOME Videos（totem）保持安装，不卸载；仅把 video/mp4 默认关联切到 VLC。
"""

import argparse
import logging
import os
import pwd
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
PACKAGE = "vlc"
DESKTOP_ID = "vlc.desktop"
MIME_TYPES = ("video/mp4",)
SUDO_PASS_KEYS = ("LOCAL_SUDO_PASS", "NODE123_RDP_PASS", "SSH_NODE123_PASS")

logger = logging.getLogger("mp4player")


def setup_logger(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=LOG_FORMAT,
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def ensure_venv() -> None:
    """存在项目根目录 .venv 时透明切到该解释器，与其他脚本保持一致。"""
    venv_python = PROJECT_ROOT / ".venv" / "bin" / "python"
    if not venv_python.is_file():
        return
    if Path(sys.executable).resolve() == venv_python.resolve():
        return
    if os.getenv("DGX_VENV_BOOTSTRAPPED"):
        return
    env = os.environ.copy()
    env["DGX_VENV_BOOTSTRAPPED"] = "1"
    sys.exit(subprocess.call([str(venv_python), *sys.argv], cwd=PROJECT_ROOT, env=env))


def load_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    env_file = PROJECT_ROOT / ".env"
    if not env_file.is_file():
        return values
    try:
        for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def sudo_candidates() -> list[str]:
    candidates: list[str] = []
    env_file = load_env_file()
    for key in SUDO_PASS_KEYS:
        value = os.getenv(key, "").strip() or env_file.get(key, "").strip()
        if value and value not in candidates:
            candidates.append(value)
    return candidates


class SudoHelper:
    """缓存探测结果：优先免密 sudo，否则依次尝试 .env 中的口令。"""

    def __init__(self) -> None:
        self._password: str | None = None
        self._checked = False

    def _probe(self) -> None:
        if self._checked:
            return
        self._checked = True
        if os.geteuid() == 0:
            self._password = ""
            return
        if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
            self._password = ""
            return
        for password in sudo_candidates():
            result = subprocess.run(
                ["sudo", "-S", "-p", "", "true"],
                input=password + "\n",
                text=True,
                capture_output=True,
            )
            if result.returncode == 0:
                self._password = password
                return
        raise SystemExit(
            "需要 sudo 权限，但免密不可用，且 LOCAL_SUDO_PASS / NODE123_RDP_PASS / "
            "SSH_NODE123_PASS 均未配置或无效。"
        )

    def run(
        self,
        command: list[str],
        *,
        dry_run: bool = False,
        check: bool = True,
        timeout: int = 1200,
    ) -> subprocess.CompletedProcess:
        self._probe()
        stdin_data = None
        if os.geteuid() != 0:
            if self._password == "":
                command = ["sudo", "-n", *command]
            else:
                command = ["sudo", "-S", "-p", "", *command]
                stdin_data = self._password + "\n"
        logger.debug("执行：%s", " ".join(command))
        if dry_run:
            logger.info("[预演] %s", " ".join(command))
            return subprocess.CompletedProcess(command, 0, "", "")
        result = subprocess.run(
            command, capture_output=True, text=True, input=stdin_data, timeout=timeout
        )
        if check and result.returncode != 0:
            raise RuntimeError(
                f"命令失败（{result.returncode}）：{' '.join(command)}\n"
                f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}"
            )
        return result


class Target:
    """桌面用户与图形会话环境。"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.user = args.user or os.getenv("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name
        self.home = Path(args.home) if args.home else Path(pwd.getpwnam(self.user).pw_dir)
        self.uid = pwd.getpwnam(self.user).pw_uid
        self.display = args.display or os.getenv("DISPLAY", "")

    def env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{self.uid}")
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{self.uid}/bus")
        if self.display:
            env["DISPLAY"] = self.display
        return env

    def run(self, command: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, env=self.env()
        )


def package_version() -> str:
    result = subprocess.run(
        ["dpkg-query", "-W", "-f=${Version}", PACKAGE], capture_output=True, text=True
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def default_player(target: Target, mime: str) -> str:
    result = target.run(["xdg-mime", "query", "default", mime])
    return result.stdout.strip() if result.returncode == 0 else ""


def codec_plugin_present() -> bool:
    roots = [
        Path("/usr/lib/aarch64-linux-gnu/vlc/plugins"),
        Path("/usr/lib/x86_64-linux-gnu/vlc/plugins"),
        Path("/usr/lib/vlc/plugins"),
    ]
    for root in roots:
        if root.is_dir() and any(root.glob("codec/*avcodec*")):
            return True
    return False


def install_package(sudo: SudoHelper, dry_run: bool) -> bool:
    version = package_version()
    if version:
        logger.info("VLC 已安装：%s", version)
        return False
    logger.info("开始安装 VLC（apt-get install %s）", PACKAGE)
    result = sudo.run(["apt-get", "install", "-y", PACKAGE], dry_run=dry_run, check=False)
    if dry_run:
        return True
    if result.returncode != 0:
        text = (result.stderr or "") + (result.stdout or "")
        if "404" in text or "Not Found" in text or "Failed to fetch" in text:
            logger.warning("APT 索引过期（404/Failed to fetch），刷新索引后重试")
            sudo.run(["apt-get", "update"])
            sudo.run(["apt-get", "install", "-y", PACKAGE])
        else:
            raise RuntimeError(f"安装 {PACKAGE} 失败：{result.stderr.strip()[:800]}")
    return True


def set_default_mime(target: Target, dry_run: bool) -> bool:
    changed = False
    for mime in MIME_TYPES:
        current = default_player(target, mime)
        if current == DESKTOP_ID:
            logger.info("%s 默认播放器已是 %s", mime, DESKTOP_ID)
            continue
        if dry_run:
            logger.info("[预演] xdg-mime default %s %s", DESKTOP_ID, mime)
            changed = True
            continue
        result = target.run(["xdg-mime", "default", DESKTOP_ID, mime])
        if result.returncode != 0:
            logger.warning("xdg-mime 设置失败：%s", result.stderr.strip())
            continue
        # 同步 GNOME 的关联记录，避免桌面缓存仍指向 totem
        update = target.run(["gio", "mime", mime, DESKTOP_ID])
        if update.returncode != 0:
            logger.debug("gio mime 返回非 0：%s", update.stderr.strip())
        logger.info("已将 %s 默认应用设为 %s（原为 %s）", mime, DESKTOP_ID, current or "未设置")
        changed = True
    return changed


def cmd_check(target: Target) -> int:
    version = package_version()
    print("== VLC ==")
    print(f"  dpkg 版本: {version or '未安装'}")
    if version:
        result = target.run(["/usr/bin/vlc", "--version"], timeout=15)
        first = (result.stdout or result.stderr).splitlines()
        print(f"  vlc --version: {first[0].strip() if first else '无输出'}")
        print(f"  libavcodec MP4 解码插件: {'存在' if codec_plugin_present() else '缺失'}")
    print("== 默认关联 ==")
    for mime in MIME_TYPES:
        print(f"  {mime}: {default_player(target, mime) or '未设置'}")
    ok = bool(version) and all(default_player(target, m) == DESKTOP_ID for m in MIME_TYPES)
    if ok:
        print("[结论] PASS：VLC 已安装且 video/mp4 默认打开方式为 VLC")
    else:
        print("[结论] WARN：尚未完成；执行 python3 scripts/workstation/install_mp4_player.py apply")
    return 0 if ok else 1


def cmd_apply(target: Target, sudo: SudoHelper, dry_run: bool) -> int:
    installed = install_package(sudo, dry_run)
    set_default_mime(target, dry_run)
    if dry_run:
        logger.info("[预演] 完成，未修改系统")
        return 0
    if installed:
        logger.info("VLC 安装完成")
    return cmd_check(target)


def cmd_verify(target: Target, sample: str, sudo: SudoHelper) -> int:
    problems: list[str] = []
    version = package_version()
    if not version:
        problems.append("VLC 未安装")
    else:
        logger.info("VLC 版本：%s", version)
        result = target.run(["/usr/bin/vlc", "--version"], timeout=15)
        if result.returncode != 0:
            problems.append(f"vlc --version 返回 {result.returncode}")
        if not codec_plugin_present():
            problems.append("未找到 VLC libavcodec 解码插件")
    if default_player(target, "video/mp4") != DESKTOP_ID:
        problems.append("video/mp4 默认应用不是 vlc.desktop")

    test_file = Path(sample) if sample else target.home / "Downloads" / "Mori-Demo.mp4"
    if test_file.is_file():
        logger.info("使用样本文件做无界面解码测试：%s", test_file)
        result = target.run(
            [
                "cvlc", "-I", "dummy", "--vout=dummy", "--aout=dummy",
                "--play-and-exit", "--run-time=2", str(test_file),
            ],
            timeout=20,
        )
        if result.returncode != 0:
            problems.append(f"VLC 解码样本失败（rc={result.returncode}）：{result.stderr.strip()[:200]}")
        else:
            logger.info("VLC 无界面解码样本成功")
    else:
        logger.info("未找到样本 MP4（%s），跳过解码测试", test_file)

    if problems:
        for item in problems:
            logger.error("验收失败：%s", item)
        return 1
    logger.info("验收通过：VLC 可播放 MP4，默认关联正确")
    return 0


def cmd_rollback(target: Target, sudo: SudoHelper, dry_run: bool, remove_package: bool) -> int:
    current = default_player(target, "video/mp4")
    if current == DESKTOP_ID:
        if dry_run:
            logger.info("[预演] 将 video/mp4 默认应用切回 org.gnome.Totem.desktop")
        else:
            target.run(["xdg-mime", "default", "org.gnome.Totem.desktop", "video/mp4"])
            target.run(["gio", "mime", "video/mp4", "org.gnome.Totem.desktop"])
            logger.info("已将 video/mp4 默认应用切回 org.gnome.Totem.desktop")
    if remove_package and package_version():
        logger.info("卸载 VLC（保留配置目录）")
        sudo.run(["apt-get", "remove", "-y", PACKAGE], dry_run=dry_run)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="本机 MP4 播放器（VLC）安装与校验")
    parser.add_argument("command", nargs="?", default="check", choices=["check", "apply", "verify", "rollback"])
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的操作")
    parser.add_argument("--remove-package", action="store_true", help="rollback 时同时卸载 VLC")
    parser.add_argument("--sample", default="", help="verify 使用的 MP4 样本路径")
    parser.add_argument("--user", default="", help="目标桌面用户，默认当前用户")
    parser.add_argument("--home", default="", help="目标用户家目录")
    parser.add_argument("--display", default="", help="图形 DISPLAY，默认继承环境")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出 DEBUG 日志")
    args = parser.parse_args()

    setup_logger(args.verbose)
    ensure_venv()
    target = Target(args)
    sudo = SudoHelper()

    if args.command == "check":
        return cmd_check(target)
    if args.command == "apply":
        return cmd_apply(target, sudo, args.dry_run)
    if args.command == "verify":
        return cmd_verify(target, args.sample, sudo)
    return cmd_rollback(target, sudo, args.dry_run, args.remove_package)


if __name__ == "__main__":
    sys.exit(main())
