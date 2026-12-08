#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/workstation/install_flameshot.py - Flameshot 截图工具部署、校验与回滚

对应文档：
    docs-md/workstation/本机截图工具Flameshot部署说明_v1.1_20261208.md

子命令：
    check      只读检查当前状态（默认）
    apply      幂等部署：装包、用户级桌面项、全局快捷键、默认保存参数
    verify     实拍一张全屏图，核对分辨率与快捷键绑定
    rollback   撤销快捷键、桌面项，可选卸载软件包

示例：
    python3 scripts/workstation/install_flameshot.py check
    python3 scripts/workstation/install_flameshot.py apply --dry-run
    python3 scripts/workstation/install_flameshot.py apply
    python3 scripts/workstation/install_flameshot.py verify
    python3 scripts/workstation/install_flameshot.py rollback --remove-package

说明：
    * 面向 XRDP + GNOME on X11（DISPLAY 形如 :10.0）；Wayland 会话不保证可用。
    * 快捷键必须是 GTK 加速器格式，默认 <Primary><Alt>s，即 Ctrl+Alt+S。
    * gnome-screenshot 不做卸载：本机 nvidia-system-station(-apps) 依赖它。
    * 凭证只从 .env 的 LOCAL_SUDO_PASS 或系统环境变量读取，不写死在代码里。
"""

import argparse
import configparser
import json
import logging
import os
import pwd
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
DESKTOP_ID = "org.flameshot.Flameshot.desktop"
KEYBINDING_BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/flameshot/"
KEYBINDING_ROOT = "org.gnome.settings-daemon.plugins.media-keys"

DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=截图（Flameshot）
GenericName=截图工具
Comment=手工框选截图，可标注并另存为文件
Exec=flameshot gui
Icon=org.flameshot.Flameshot
Terminal=false
Categories=Graphics;
Keywords=screenshot;capture;snip;截图;截屏;
StartupNotify=false
Actions=full;config;

[Desktop Action full]
Name=全屏截图
Exec=flameshot full

[Desktop Action config]
Name=首选项
Exec=flameshot config
"""

CONFIG_DEFAULTS = {
    "saveAsFileExtension": "png",
    "saveAfterCopy": "true",
    "showStartupLaunchMessage": "false",
}

logger = logging.getLogger("flameshot")


def setup_logger(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=LOG_FORMAT,
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def ensure_venv() -> None:
    """存在项目根目录 .venv 时透明切到该解释器，与其他脚本保持一致。"""
    venv_python = (
        PROJECT_ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    )
    if not venv_python.is_file():
        return
    if Path(sys.executable).resolve() == venv_python.resolve():
        return
    if os.getenv("DGX_VENV_BOOTSTRAPPED"):
        return
    env = os.environ.copy()
    env["DGX_VENV_BOOTSTRAPPED"] = "1"
    sys.exit(subprocess.call([str(venv_python), *sys.argv], cwd=PROJECT_ROOT, env=env))


# --------------------------------------------------------------------------- 基础执行


def load_sudo_password() -> str:
    """按 环境变量 → 根目录 .env 的顺序取 sudo 口令，取不到返回空串。"""
    value = os.getenv("LOCAL_SUDO_PASS", "").strip()
    if value:
        return value
    env_file = PROJECT_ROOT / ".env"
    if not env_file.is_file():
        return ""
    try:
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("LOCAL_SUDO_PASS=") and not line.startswith("#"):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def run(
    command: list[str],
    *,
    sudo: bool = False,
    dry_run: bool = False,
    check: bool = True,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """执行命令。sudo 优先免密，失败时用 .env 中的口令；dry_run 只打印不执行。"""
    stdin_data = None
    if sudo and os.geteuid() != 0:
        probe = subprocess.run(["sudo", "-n", "true"], capture_output=True, text=True)
        if probe.returncode == 0:
            command = ["sudo", "-n", *command]
        else:
            password = load_sudo_password()
            if not password:
                raise SystemExit(
                    "需要 sudo 权限，但免密不可用且未配置 LOCAL_SUDO_PASS。"
                    "请在有免密 sudo 的账号下执行，或把口令写入根目录 .env。"
                )
            command = ["sudo", "-S", "-p", "", *command]
            stdin_data = password + "\n"

    logger.debug("执行：%s", " ".join(command))
    if dry_run:
        logger.info("[预演] %s", " ".join(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    result = subprocess.run(
        command, capture_output=True, text=True, input=stdin_data, timeout=timeout, env=env
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"命令失败（{result.returncode}）：{' '.join(command)}\n"
            f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}"
        )
    return result


def capture(command: list[str], **kwargs) -> str:
    return run(command, check=False, **kwargs).stdout.strip()


# --------------------------------------------------------------------------- 环境解析


class Target:
    """脚本作用的桌面用户、家目录与图形会话。"""

    def __init__(self, args: argparse.Namespace):
        self.user = args.user or os.getenv("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name
        self.home = Path(args.home) if args.home else Path(pwd.getpwnam(self.user).pw_dir)
        self.display = args.display or os.getenv("DISPLAY", "")
        self.uid = pwd.getpwnam(self.user).pw_uid
        self.applications_dir = self.home / ".local/share/applications"
        self.desktop_file = self.applications_dir / DESKTOP_ID
        self.config_file = self.home / ".config/flameshot/flameshot.ini"
        self.save_dir = Path(args.save_dir) if args.save_dir else self.home / "Pictures"

    @property
    def run_as_root(self) -> bool:
        return os.geteuid() == 0

    def session_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self.display:
            env["DISPLAY"] = self.display
        env["HOME"] = str(self.home)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{self.uid}")
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{self.uid}/bus")
        return env

    def _as_user(self, command: list[str]) -> list[str]:
        """以 root 运行时切回桌面用户，并带上图形会话与 D-Bus 环境。"""
        if not self.run_as_root:
            return command
        return [
            "sudo",
            "-u",
            self.user,
            "--",
            "env",
            f"HOME={self.home}",
            f"DISPLAY={self.display}",
            f"XDG_RUNTIME_DIR=/run/user/{self.uid}",
            f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{self.uid}/bus",
            *command,
        ]

    def gsettings(self, *args: str) -> str:
        """读写目标用户的 dconf；脚本以 root 运行时切回桌面用户。"""
        result = run(self._as_user(["gsettings", *args]), check=False, env=self.session_env())
        if result.returncode != 0:
            logger.warning("gsettings %s 失败：%s", " ".join(args), result.stderr.strip())
        return result.stdout.strip()

    def flameshot(self, *args: str) -> subprocess.CompletedProcess:
        return run(
            self._as_user(["flameshot", *args]), check=False, env=self.session_env(), timeout=60
        )


# --------------------------------------------------------------------------- 各步骤


def package_version() -> str:
    result = run(["dpkg-query", "-W", "-f=${Version}", "flameshot"], check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def install_package(dry_run: bool) -> bool:
    version = package_version()
    if version:
        logger.info("Flameshot 已安装：%s", version)
        return False
    logger.info("开始安装 Flameshot（apt）")
    result = run(["apt-get", "install", "-y", "flameshot"], sudo=True, dry_run=dry_run, check=False)
    if result.returncode == 0:
        return True
    # ESM 源索引过期时 Qt5 依赖会 404，刷新索引后重试即可
    if "404" in (result.stderr or "") or "Not Found" in (result.stderr or ""):
        logger.warning("首次安装遇到 404，刷新 apt 索引后重试")
        run(["apt-get", "update"], sudo=True, dry_run=dry_run)
        run(["apt-get", "install", "-y", "flameshot"], sudo=True, dry_run=dry_run)
    else:
        run(["apt-get", "install", "-y", "flameshot"], sudo=True, dry_run=dry_run)
    return True


def write_desktop_entry(target: Target, dry_run: bool) -> bool:
    current = target.desktop_file.read_text(encoding="utf-8") if target.desktop_file.is_file() else ""
    if current == DESKTOP_ENTRY:
        logger.info("桌面项已是目标内容：%s", target.desktop_file)
        return False
    if dry_run:
        logger.info("[预演] 写入桌面项 %s", target.desktop_file)
        return False
    target.applications_dir.mkdir(parents=True, exist_ok=True)
    target.desktop_file.write_text(DESKTOP_ENTRY, encoding="utf-8")
    logger.info("已写入桌面项：%s", target.desktop_file)
    run(["desktop-file-validate", str(target.desktop_file)], check=False)
    run(["update-desktop-database", str(target.applications_dir)], check=False)
    return True


def read_keybinding_list(target: Target) -> list[str]:
    raw = target.gsettings("get", KEYBINDING_ROOT, "custom-keybindings")
    try:
        values = json.loads(raw.replace("'", '"'))
        return [str(v) for v in values]
    except (json.JSONDecodeError, AttributeError):
        return []


def configure_keybinding(target: Target, key: str, dry_run: bool) -> bool:
    changed = False
    entries = read_keybinding_list(target)
    if KEYBINDING_BASE not in entries:
        entries.append(KEYBINDING_BASE)
        if dry_run:
            logger.info("[预演] 自定义快捷键列表追加 %s", KEYBINDING_BASE)
        else:
            target.gsettings("set", KEYBINDING_ROOT, "custom-keybindings", repr(entries))
            logger.info("自定义快捷键列表已追加 %s", KEYBINDING_BASE)
        changed = True

    desired = {
        "name": "Flameshot 截图",
        "command": "flameshot gui",
        "binding": key,
    }
    for prop, value in desired.items():
        current = target.gsettings("get", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}", prop)
        if current.strip("'\"") == value:
            continue
        if dry_run:
            logger.info("[预演] 设置 %s = %s", prop, value)
        else:
            target.gsettings(
                "set", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}", prop, value
            )
            logger.info("已设置快捷键 %s = %s", prop, value)
        changed = True

    if not re.fullmatch(r"(<[^<>]+>)+[^<>]*", key):
        logger.warning("快捷键 %s 不像 GTK 加速器格式，建议写成 <Primary><Alt>s", key)
    return changed


def write_config(target: Target, dry_run: bool) -> bool:
    parser = configparser.ConfigParser()
    parser.optionxform = str  # Flameshot 读的是 camelCase 键名，不能小写化
    if target.config_file.is_file():
        try:
            parser.read(target.config_file, encoding="utf-8")
        except configparser.Error as exc:
            logger.warning("现有配置无法解析，跳过修改：%s", exc)
            return False
    if not parser.has_section("General"):
        parser.add_section("General")

    desired = {"savePath": str(target.save_dir), **CONFIG_DEFAULTS}
    changed = False
    # copyPath 在 12.1 下会让 flameshot full 卡死，发现即删除
    if parser.has_option("General", "copyPath"):
        parser.remove_option("General", "copyPath")
        changed = True
        logger.warning("已移除 copyPath：该键会导致 flameshot full 卡住不返回")
    for prop, value in desired.items():
        if parser.get("General", prop, fallback=None) == value:
            continue
        parser.set("General", prop, value)
        changed = True

    if not changed:
        logger.info("截图参数已是目标值：%s", target.config_file)
        return False
    if dry_run:
        logger.info("[预演] 写入截图参数 %s", target.config_file)
        return False
    target.config_file.parent.mkdir(parents=True, exist_ok=True)
    with target.config_file.open("w", encoding="utf-8") as handle:
        parser.write(handle)
    logger.info("已写入截图参数：%s（保存目录 %s）", target.config_file, target.save_dir)
    return True


def config_problems(target: Target) -> list[str]:
    """检查 flameshot.ini 里已知会报错的设置项。"""
    problems: list[str] = []
    if not target.config_file.is_file():
        return problems
    text = target.config_file.read_text(encoding="utf-8", errors="ignore")
    if "copyPath" in text:
        problems.append(
            "配置文件含 copyPath：启动会报 Unrecognized setting: 'copyPath'，且 flameshot full 会卡住"
        )
    return problems


def png_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as handle:
        head = handle.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"不是 PNG：{path}")
    return struct.unpack(">II", head[16:24])


def screen_size(target: Target) -> tuple[int, int] | None:
    result = run(["xdpyinfo"], check=False, env=target.session_env())
    for line in result.stdout.splitlines():
        if "dimensions:" in line:
            token = line.split("dimensions:")[1].split()[0]
            width, _, height = token.partition("x")
            if width.isdigit() and height.isdigit():
                return int(width), int(height)
    return None


def running_gui_instances() -> list[str]:
    """列出正在交互式框选的 flameshot 进程；它们会抢占截图请求，导致 full 失败。"""
    result = run(["pgrep", "-a", "-x", "flameshot"], check=False)
    return [line for line in result.stdout.splitlines() if line.strip().endswith("gui")]


def take_test_screenshot(target: Target) -> tuple[bool, str]:
    workdir = PROJECT_ROOT / "temp"
    workdir.mkdir(parents=True, exist_ok=True)
    shot = workdir / "flameshot_verify.png"
    if not os.access(workdir, os.W_OK):
        shot = Path("/tmp/flameshot_verify.png")
    if shot.exists():
        shot.unlink()

    busy = running_gui_instances()
    if busy:
        logger.warning("检测到正在运行的 flameshot gui（%s），等待其退出", ", ".join(busy))
        for _ in range(10):
            time.sleep(0.5)
            if not running_gui_instances():
                break
        else:
            return False, "有 flameshot 框选窗口未关闭，先按 Esc 退出再自检"

    result = target.flameshot("full", "--path", str(shot))
    if result.returncode != 0 or not shot.is_file():
        detail = (result.stderr or result.stdout).strip()
        return False, f"截图失败：{detail or 'flameshot full 返回非零且未生成文件'}"
    try:
        width, height = png_size(shot)
    finally:
        shot.unlink(missing_ok=True)
    expected = screen_size(target)
    if expected and (width, height) != expected:
        return False, f"截图尺寸 {width}×{height} 与屏幕 {expected[0]}×{expected[1]} 不一致"
    return True, f"全屏截图成功，{width}×{height}"


def collect_state(target: Target) -> dict:
    version = package_version()
    binding = target.gsettings("get", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}", "binding")
    command = target.gsettings("get", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}", "command")
    return {
        "user": target.user,
        "display": target.display or "(未设置)",
        "version": version or "(未安装)",
        "desktop_entry": target.desktop_file.is_file(),
        "desktop_command": "flameshot gui" if "Exec=flameshot gui" in (
            target.desktop_file.read_text(encoding="utf-8") if target.desktop_file.is_file() else ""
        ) else "(未使用框选入口)",
        "keybinding": binding.strip("'\"") or "(未设置)",
        "keybinding_command": command.strip("'\"") or "(未设置)",
        "config_file": target.config_file.is_file(),
        "config_problems": config_problems(target),
        "save_dir": str(target.save_dir),
        "resolution": screen_size(target),
    }


def print_state(state: dict) -> None:
    resolution = state["resolution"]
    print(f"Flameshot 状态（用户 {state['user']}，DISPLAY {state['display']}）")
    print("─" * 60)
    print(f"  软件包版本：{state['version']}")
    print(f"  桌面入口：{'已存在' if state['desktop_entry'] else '缺失'}（{state['desktop_command']}）")
    print(f"  截图快捷键：{state['keybinding']} → {state['keybinding_command']}")
    print(f"  配置文件：{'已存在' if state['config_file'] else '未创建'}，保存目录 {state['save_dir']}")
    if resolution:
        print(f"  当前分辨率：{resolution[0]}×{resolution[1]}")
    else:
        print("  当前分辨率：无法读取（检查 DISPLAY 是否可访问）")
    for problem in state["config_problems"]:
        print(f"  [错误] {problem}")


# --------------------------------------------------------------------------- 子命令


def cmd_check(target: Target, args: argparse.Namespace) -> int:
    state = collect_state(target)
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
    else:
        print_state(state)
        ok = (
            bool(state["version"])
            and state["desktop_entry"]
            and state["keybinding"] != "(未设置)"
            and not state["config_problems"]
        )
        print(f"\n结论：{'部署完整' if ok else '尚未完成部署或存在配置问题，可执行 apply --dry-run 预演'}。")
    return 0


def cmd_apply(target: Target, args: argparse.Namespace) -> int:
    if not target.display and not args.dry_run:
        print("未检测到 DISPLAY。请先进入桌面会话的终端，或显式传 --display :10.0。")
        return 1

    install_package(args.dry_run)
    if not args.skip_desktop_entry:
        write_desktop_entry(target, args.dry_run)
    if not args.skip_keybinding:
        configure_keybinding(target, args.key, args.dry_run)
    if not args.skip_config:
        write_config(target, args.dry_run)

    if args.dry_run:
        logger.info("预演结束，未做任何修改。去掉 --dry-run 后执行。")
        return 0

    logger.info("部署步骤完成，开始自检")
    failures = run_verify(target)
    return 0 if not failures else 1


def run_verify(target: Target) -> list[str]:
    failures: list[str] = []
    problems = config_problems(target)
    print(f"  {'[通过]' if not problems else '[失败]'} 配置文件：{target.config_file}")
    for problem in problems:
        print(f"        {problem}")
    if problems:
        failures.extend(problems)

    ok, detail = take_test_screenshot(target)
    print(f"  {'[通过]' if ok else '[失败]'} 实拍截图：{detail}")
    if not ok:
        failures.append(detail)

    binding = target.gsettings(
        "get", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}", "binding"
    ).strip("'\"")
    expected = target.gsettings(
        "get", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}", "command"
    ).strip("'\"")
    binding_ok = binding.startswith("<") and expected == "flameshot gui"
    print(f"  {'[通过]' if binding_ok else '[失败]'} 快捷键绑定：{binding or '未设置'} → {expected or '未设置'}")
    if not binding_ok:
        failures.append("快捷键绑定不完整")

    entry_ok = target.desktop_file.is_file() and "Exec=flameshot gui" in target.desktop_file.read_text(
        encoding="utf-8"
    )
    print(f"  {'[通过]' if entry_ok else '[失败]'} 桌面入口：{target.desktop_file}")
    if not entry_ok:
        failures.append("桌面入口缺失或未指向框选")
    return failures


def cmd_verify(target: Target, args: argparse.Namespace) -> int:
    print(f"Flameshot 自检（用户 {target.user}，DISPLAY {target.display or '未设置'}）")
    print("─" * 60)
    if not target.display:
        print("  [失败] 未检测到 DISPLAY，无法抓屏")
        return 1
    failures = run_verify(target)
    print(f"\n结论：{'全部通过' if not failures else f'{len(failures)} 项未通过'}。")
    return 0 if not failures else 1


def cmd_rollback(target: Target, args: argparse.Namespace) -> int:
    entries = read_keybinding_list(target)
    if KEYBINDING_BASE in entries:
        entries = [entry for entry in entries if entry != KEYBINDING_BASE]
        if args.dry_run:
            logger.info("[预演] 从自定义快捷键列表移除 %s", KEYBINDING_BASE)
        else:
            target.gsettings("set", KEYBINDING_ROOT, "custom-keybindings", repr(entries))
            target.gsettings(
                "reset-recursively", f"{KEYBINDING_ROOT}.custom-keybinding:{KEYBINDING_BASE}"
            )
            logger.info("已移除快捷键 %s", KEYBINDING_BASE)
    else:
        logger.info("快捷键 %s 本来就不在列表中", KEYBINDING_BASE)

    if target.desktop_file.exists():
        if args.dry_run:
            logger.info("[预演] 删除桌面项 %s", target.desktop_file)
        else:
            target.desktop_file.unlink()
            run(["update-desktop-database", str(target.applications_dir)], check=False)
            logger.info("已删除桌面项 %s", target.desktop_file)

    if args.purge_config and target.config_file.exists():
        if args.dry_run:
            logger.info("[预演] 删除配置 %s", target.config_file)
        else:
            target.config_file.unlink()
            logger.info("已删除配置 %s", target.config_file)

    if not args.remove_package:
        logger.info("软件包未卸载（需要时加 --remove-package）")
        return 0

    if args.dry_run:
        logger.info("[预演] sudo apt-get remove -y flameshot")
        return 0
    run(["apt-get", "remove", "-y", "flameshot"], sudo=True, check=False)
    if args.autoremove:
        run(["apt-get", "autoremove", "-y"], sudo=True, check=False)
    logger.info("已卸载 Flameshot")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="部署并校验 Flameshot 截图工具（XRDP + GNOME on X11）。",
        epilog="对应文档：docs-md/workstation/本机截图工具Flameshot部署说明_v1.1_20261208.md",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--user", help="桌面用户，默认当前用户或 SUDO_USER")
    common.add_argument("--home", help="桌面用户家目录，默认按账号查询")
    common.add_argument("--display", help="X 显示，默认读环境变量 DISPLAY，如 :10.0")
    common.add_argument("--save-dir", help="默认保存目录，默认 ~/Pictures")
    common.add_argument("--key", default="<Primary><Alt>s", help="GTK 格式快捷键，默认 <Primary><Alt>s")
    common.add_argument("--skip-desktop-entry", action="store_true", help="不写用户级桌面项")
    common.add_argument("--skip-keybinding", action="store_true", help="不配置全局快捷键")
    common.add_argument("--skip-config", action="store_true", help="不写 flameshot.ini")
    common.add_argument("--dry-run", action="store_true", help="只打印将要执行的动作")
    common.add_argument("--json", action="store_true", help="check 输出 JSON")
    common.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", parents=[common], help="只读检查当前状态（默认）")
    sub.add_parser("apply", parents=[common], help="幂等部署")
    sub.add_parser("verify", parents=[common], help="实拍自检")
    rollback = sub.add_parser("rollback", parents=[common], help="撤销配置")
    rollback.add_argument("--remove-package", action="store_true", help="同时卸载 flameshot")
    rollback.add_argument("--autoremove", action="store_true", help="卸载后清理 Qt5 依赖")
    rollback.add_argument("--purge-config", action="store_true", help="删除 flameshot.ini")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "command", None):
        args = parser.parse_args(["check", *sys.argv[1:]])
    setup_logger(args.verbose)
    target = Target(args)

    if args.command == "apply":
        return cmd_apply(target, args)
    if args.command == "verify":
        return cmd_verify(target, args)
    if args.command == "rollback":
        return cmd_rollback(target, args)
    return cmd_check(target, args)


if __name__ == "__main__":
    ensure_venv()
    sys.exit(main())
