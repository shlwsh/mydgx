#!/usr/bin/env python3
"""修复 Cursor 桌面项的 IBus 环境注入（首汉字不上屏 / 中文输入异常）。

deb 升级会重写 /usr/share/applications/cursor.desktop，且常覆盖用户级同名文件。
本脚本把 GTK/Qt/XIM 与 IBUS_ENABLE_SYNC_MODE=1 写回用户级桌面项（可选系统级），
并检查当前 Cursor 进程是否已带上这些变量。

示例：
    .venv/bin/python scripts/fix_cursor_im_env.py check
    .venv/bin/python scripts/fix_cursor_im_env.py fix
    .venv/bin/python scripts/fix_cursor_im_env.py fix --system
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from desktop_common import (  # noqa: E402
    SYSTEM_APPLICATIONS_DIR,
    USER_APPLICATIONS_DIR,
    run,
    sudo_password,
)

LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger("fix_cursor_im_env")

CURSOR_BIN_CANDIDATES = (
    Path("/usr/share/cursor/cursor"),
    Path.home() / "squashfs-root/usr/share/cursor/cursor",
    Path.home() / ".local/bin/cursor",
)
IM_PREFIX = (
    "/usr/bin/env GTK_IM_MODULE=ibus QT_IM_MODULE=ibus "
    "XMODIFIERS=@im=ibus IBUS_ENABLE_SYNC_MODE=1"
)
REQUIRED_ENV = (
    "GTK_IM_MODULE=ibus",
    "QT_IM_MODULE=ibus",
    "XMODIFIERS=@im=ibus",
    "IBUS_ENABLE_SYNC_MODE=1",
)
USER_DESKTOP = USER_APPLICATIONS_DIR / "cursor.desktop"
SYSTEM_DESKTOP = SYSTEM_APPLICATIONS_DIR / "cursor.desktop"
EXEC_RE = re.compile(r"^Exec=(.*)$", re.MULTILINE)


def resolve_cursor_bin(explicit: str | None = None) -> Path:
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"指定的 Cursor 二进制不存在：{path}")
        return path
    for candidate in CURSOR_BIN_CANDIDATES:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    which = subprocess.run(["which", "cursor"], capture_output=True, text=True)
    if which.returncode == 0 and which.stdout.strip():
        return Path(which.stdout.strip()).resolve()
    raise FileNotFoundError("未找到 Cursor 可执行文件，请用 --bin 指定")


def desired_exec(cursor_bin: Path, new_window: bool = False) -> str:
    suffix = " --new-window %F" if new_window else " %F"
    return f"{IM_PREFIX} {cursor_bin}{suffix}"


def desktop_needs_fix(text: str, cursor_bin: Path) -> bool:
    expected = {
        desired_exec(cursor_bin, False),
        desired_exec(cursor_bin, True),
    }
    found = {m.group(1).strip() for m in EXEC_RE.finditer(text)}
    return not expected.issubset(found)


def patch_desktop_text(text: str, cursor_bin: Path) -> str:
    """按出现顺序改写 Exec：首条主入口，其余带 --new-window 的动作行。"""
    main_done = False

    def repl(match: re.Match[str]) -> str:
        nonlocal main_done
        old = match.group(1).strip()
        if "--new-window" in old or main_done:
            return f"Exec={desired_exec(cursor_bin, True)}"
        main_done = True
        return f"Exec={desired_exec(cursor_bin, False)}"

    return EXEC_RE.sub(repl, text)


def write_user_desktop(cursor_bin: Path) -> bool:
    USER_APPLICATIONS_DIR.mkdir(parents=True, exist_ok=True)
    if USER_DESKTOP.is_file():
        original = USER_DESKTOP.read_text(encoding="utf-8")
    elif SYSTEM_DESKTOP.is_file():
        original = SYSTEM_DESKTOP.read_text(encoding="utf-8")
        logger.info("用户级桌面项不存在，以系统级为模板复制")
    else:
        raise FileNotFoundError("未找到 cursor.desktop（用户级与系统级均缺失）")

    if not desktop_needs_fix(original, cursor_bin):
        logger.info("用户级桌面项已含完整 IBus 注入：%s", USER_DESKTOP)
        return False

    patched = patch_desktop_text(original, cursor_bin)
    USER_DESKTOP.write_text(patched, encoding="utf-8")
    logger.info("已写入用户级桌面项：%s", USER_DESKTOP)
    return True


def write_system_desktop(cursor_bin: Path, sudo_pass: str) -> bool:
    if not SYSTEM_DESKTOP.is_file():
        logger.warning("系统级桌面项不存在，跳过：%s", SYSTEM_DESKTOP)
        return False
    original = SYSTEM_DESKTOP.read_text(encoding="utf-8")
    if not desktop_needs_fix(original, cursor_bin):
        logger.info("系统级桌面项已含完整 IBus 注入：%s", SYSTEM_DESKTOP)
        return False
    patched = patch_desktop_text(original, cursor_bin)
    tmp = Path("/tmp/cursor.desktop.imfix")
    tmp.write_text(patched, encoding="utf-8")
    run(["cp", str(tmp), str(SYSTEM_DESKTOP)], sudo_pass=sudo_pass)
    tmp.unlink(missing_ok=True)
    logger.info("已写入系统级桌面项：%s", SYSTEM_DESKTOP)
    return True


def refresh_desktop_database() -> None:
    for directory in (USER_APPLICATIONS_DIR, SYSTEM_APPLICATIONS_DIR):
        subprocess.run(
            ["update-desktop-database", str(directory)],
            capture_output=True,
            text=True,
            check=False,
        )
    logger.info("已刷新桌面数据库缓存")


def list_cursor_pids() -> list[int]:
    result = subprocess.run(
        ["pgrep", "-f", r"/usr/share/cursor/cursor|/squashfs-root/.*/cursor"],
        capture_output=True,
        text=True,
    )
    if result.returncode not in (0, 1):
        return []
    pids: list[int] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def read_proc_environ(pid: int) -> dict[str, str]:
    raw = Path(f"/proc/{pid}/environ").read_bytes()
    env: dict[str, str] = {}
    for item in raw.split(b"\0"):
        if not item or b"=" not in item:
            continue
        key, _, value = item.partition(b"=")
        try:
            env[key.decode()] = value.decode(errors="replace")
        except Exception:  # noqa: BLE001
            continue
    return env


def _env_missing(env: dict[str, str]) -> list[str]:
    missing: list[str] = []
    for item in REQUIRED_ENV:
        key, _, expect = item.partition("=")
        if env.get(key) != expect:
            missing.append(item)
    return missing


def check_running_process() -> tuple[bool, list[str]]:
    """返回 (是否已带齐 IM 变量, 说明行)。

    注意：Chromium/Electron 主进程有时会 scrub `/proc/self/environ` 中的 IM 变量，
    但 utility/扩展子进程仍保留启动时注入的值。因此只要进程树中任一相关进程完整，
    即视为本次冷启动已带上 IBus 环境。
    """
    notes: list[str] = []
    pids = list_cursor_pids()
    if not pids:
        notes.append("当前无 Cursor 进程")
        return True, notes

    mains: list[tuple[int, dict[str, str]]] = []
    children: list[tuple[int, dict[str, str]]] = []
    for pid in pids[:40]:
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            env = read_proc_environ(pid)
            if "--type=" in cmdline or "extensions/" in cmdline or "gitWorker" in cmdline:
                children.append((pid, env))
            else:
                mains.append((pid, env))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue

    if not mains and not children:
        notes.append("有 Cursor 进程但无法读取 environ")
        return False, notes

    ok_any = False
    for pid, env in mains:
        missing = _env_missing(env)
        if not missing:
            notes.append(f"主进程 pid {pid}：IM 环境完整")
            ok_any = True
        else:
            notes.append(f"主进程 pid {pid}：/proc 中缺少 {', '.join(missing)}")

    child_ok = 0
    child_checked = 0
    for pid, env in children[:12]:
        child_checked += 1
        if not _env_missing(env):
            child_ok += 1
            ok_any = True
    if child_checked:
        notes.append(f"子进程抽样 {child_checked} 个，其中 {child_ok} 个 IM 环境完整")
        if child_ok and mains and all(_env_missing(env) for _, env in mains):
            notes.append(
                "说明：主进程 /proc 未显示 IM 变量，但子进程已继承注入值，"
                "通常表示桌面项冷启动已生效（Electron 常见现象）"
            )
    return ok_any, notes


def check_desktop_files(cursor_bin: Path) -> list[str]:
    lines: list[str] = []
    for label, path in (("用户级", USER_DESKTOP), ("系统级", SYSTEM_DESKTOP)):
        if not path.is_file():
            lines.append(f"{label} {path}：不存在")
            continue
        text = path.read_text(encoding="utf-8")
        if desktop_needs_fix(text, cursor_bin):
            execs = EXEC_RE.findall(text)
            lines.append(f"{label} {path}：缺少完整 IBus 注入；当前 Exec={execs!r}")
        else:
            lines.append(f"{label} {path}：OK")
    return lines


def cmd_check(cursor_bin: Path) -> int:
    logger.info("Cursor 二进制：%s", cursor_bin)
    desktop_lines = check_desktop_files(cursor_bin)
    for line in desktop_lines:
        logger.info("%s", line)
    ok, notes = check_running_process()
    for line in notes:
        logger.info("运行中：%s", line)
    # 判定以用户级桌面项为准（GNOME 优先用它）；系统级缺失只警告
    user_ok = any(line.startswith("用户级") and "：OK" in line for line in desktop_lines)
    system_bad = any(line.startswith("系统级") and ("缺少" in line or "不存在" in line) for line in desktop_lines)
    if system_bad:
        logger.warning("系统级桌面项未注入（可选：fix --system）；不影响用户级优先解析")
    if not user_ok or not ok:
        logger.warning(
            "判定：未就绪。请执行 fix 后彻底退出 Cursor 再从应用菜单冷启动"
        )
        return 1
    logger.info("判定：用户级桌面项与进程树 IM 环境正常")
    return 0


def cmd_fix(cursor_bin: Path, do_system: bool, password: str | None) -> int:
    changed = write_user_desktop(cursor_bin)
    if do_system:
        pw = sudo_password(password)
        changed = write_system_desktop(cursor_bin, pw) or changed
    refresh_desktop_database()
    for line in check_desktop_files(cursor_bin):
        logger.info("%s", line)
    ok, notes = check_running_process()
    for line in notes:
        logger.info("运行中：%s", line)
    if not ok:
        logger.warning(
            "桌面项已修复，但当前 Cursor 进程仍缺 IM 变量。"
            "请彻底退出所有 Cursor 窗口后，从应用菜单重新启动（不要用旧进程派生的 New Window）"
        )
    elif changed:
        logger.info("已更新桌面项；若进程已带齐变量则无需重启，否则请冷启动一次")
    else:
        logger.info("桌面项无需改动")
    return 0 if all("OK" in x or "不存在" not in x for x in check_desktop_files(cursor_bin) if "用户级" in x) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="检查/修复 Cursor 桌面项 IBus 环境（缓解首汉字不上屏）"
    )
    parser.add_argument(
        "action",
        choices=("check", "fix"),
        help="check=只诊断；fix=写入用户级桌面项（可加 --system）",
    )
    parser.add_argument(
        "--bin",
        default=None,
        help="Cursor 可执行文件路径（默认自动探测 deb / AppImage 解包路径）",
    )
    parser.add_argument(
        "--system",
        action="store_true",
        help="同时修补 /usr/share/applications/cursor.desktop（需 sudo；下次 deb 升级仍可能被覆盖）",
    )
    parser.add_argument("--sudo-password", default=None, help="sudo 口令；默认读 .env")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cursor_bin = resolve_cursor_bin(args.bin)
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 2
    if args.action == "check":
        return cmd_check(cursor_bin)
    return cmd_fix(cursor_bin, args.system, args.sudo_password)


if __name__ == "__main__":
    sys.exit(main())
