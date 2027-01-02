#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/fix_nm_connectivity_icon.py - 修复 GNOME 无线/网卡图标问号，并安装连通性状态自愈守卫

背景：
  本机使用 Clash TUN（Meta）代理出网时，NetworkManager 逐设备连通性检测会让 wlP9s9
  一直处于 LIMITED；全局 Connectivity 依赖 Meta TUN 的检测结果。Clash TUN 重建或
  核心重载后，Meta 设备变为 UNKNOWN，全局状态可能落到 LIMITED，GNOME Shell 会把
  顶栏图标显示成 network-wireless-no-route-symbolic（带问号的无线图标）。

用法：
  python3 scripts/fix_nm_connectivity_icon.py check     # 只读检查状态、HTTP 探测与守卫
  sudo python3 scripts/fix_nm_connectivity_icon.py apply    # 立即重检并安装 60s 自愈 timer
  sudo python3 scripts/fix_nm_connectivity_icon.py rollback # 卸载自愈 timer 与守卫脚本
"""

import argparse
import logging
import os
import subprocess
import sys

LOGGER_NAME = "NmConnectivityIcon"
GUARD_PATH = "/usr/local/bin/nm-connectivity-guard.py"
SERVICE_PATH = "/etc/systemd/system/nm-connectivity-guard.service"
TIMER_PATH = "/etc/systemd/system/nm-connectivity-guard.timer"
NMCLI = "/usr/bin/nmcli"

GUARD_TEMPLATE = r'''#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""NetworkManager 连通性守卫：全局 Connectivity 非 full 时触发一次显式重检，修复图标问号。"""
import logging
import subprocess
import sys

NMCLI = "/usr/bin/nmcli"
LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"


def setup_logger():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format=LOG_FORMAT,
                        datefmt="%Y-%m-%d %H:%M:%S")
    return logging.getLogger("NmConnectivityGuard")


def run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def connectivity(logger):
    res = run([NMCLI, "-t", "-f", "CONNECTIVITY", "general", "status"], timeout=10)
    return res.stdout.strip() or "unknown"


def main():
    logger = setup_logger()
    before = connectivity(logger)
    if before == "full":
        return 0
    res = run([NMCLI, "networking", "connectivity", "check"], timeout=30)
    after = connectivity(logger)
    if after == "full":
        logger.info("NetworkManager 连通性已从 %s 恢复为 full（rc=%s）", before, res.returncode)
    else:
        logger.warning("NetworkManager 连通性仍为 %s（原 %s，rc=%s，stderr=%s）",
                       after, before, res.returncode, res.stderr.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

SERVICE_CONTENT = """[Unit]
Description=Refresh NetworkManager connectivity state when not full (fix GNOME network question-mark icon)
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=oneshot
ExecStart={guard_path}
TimeoutStartSec=40
""".format(guard_path=GUARD_PATH)

TIMER_CONTENT = """[Unit]
Description=Periodic NetworkManager connectivity guard (avoid GNOME Wi-Fi question-mark icon)

[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
Unit={service_name}

[Install]
WantedBy=timers.target
""".format(service_name=os.path.basename(SERVICE_PATH))


def setup_logger():
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s"))
    logger.addHandler(handler)
    return logger


def run_cmd(cmd, check=False, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=check)
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def require_root():
    if os.geteuid() != 0:
        print("请使用 sudo 运行本脚本（apply/rollback 需要写 systemd 配置）", file=sys.stderr)
        sys.exit(1)


def nm_connectivity():
    res = run_cmd([NMCLI, "-t", "-f", "CONNECTIVITY", "general", "status"], timeout=10)
    return res.stdout.strip() or "unknown"


def connectivity_http_code():
    res = run_cmd(["curl", "-sS", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}",
                   "http://connectivity-check.ubuntu.com./"], timeout=12)
    return res.stdout.strip() or "000"


def show_status():
    print("== NetworkManager 连通性 ==")
    print(run_cmd([NMCLI, "-f", "STATE,CONNECTIVITY", "general", "status"]).stdout.rstrip())
    prop = run_cmd(["busctl", "get-property", "org.freedesktop.NetworkManager",
                    "/org/freedesktop/NetworkManager",
                    "org.freedesktop.NetworkManager", "Connectivity"], timeout=10).stdout.strip()
    print(f"  Connectivity D-Bus 属性: {prop or '<unknown>'}（u 4=FULL，u 3=LIMITED）")
    print(f"  connectivity-check.ubuntu.com HTTP: {connectivity_http_code()}（期望 204）")

    print("== 自愈守卫 ==")
    guard_ok = os.path.isfile(GUARD_PATH)
    service_ok = os.path.isfile(SERVICE_PATH)
    timer_ok = os.path.isfile(TIMER_PATH)
    active = run_cmd(["systemctl", "is-active", os.path.basename(TIMER_PATH)]).stdout.strip()
    enabled = run_cmd(["systemctl", "is-enabled", os.path.basename(TIMER_PATH)]).stdout.strip()
    print(f"  {GUARD_PATH}: {'已安装' if guard_ok else '未安装'}")
    print(f"  {SERVICE_PATH}: {'已安装' if service_ok else '未安装'}")
    print(f"  {TIMER_PATH}: {'已安装' if timer_ok else '未安装'}（active={active or '-'}，enabled={enabled or '-'}）")

    conn = nm_connectivity()
    healthy = conn == "full" and guard_ok and service_ok and timer_ok and active == "active"
    if conn == "full":
        print("[结论] Connectivity=full，GNOME 网卡图标应为正常信号格")
    else:
        print(f"[结论] WARN：Connectivity={conn}，GNOME 会显示带问号的 no-route 图标；可先执行 nmcli networking connectivity check")
    if not healthy:
        print("[结论] WARN：自愈守卫未完整就位，执行 sudo .venv/bin/python scripts/fix_nm_connectivity_icon.py apply")
    else:
        print("[结论] PASS：连通性正常且自愈守卫已就位（60 秒周期仅在非 full 时触发重检）")
    return 0 if healthy else 1


def apply_guard(logger):
    require_root()
    with open(GUARD_PATH, "w", encoding="utf-8") as fp:
        fp.write(GUARD_TEMPLATE)
    os.chown(GUARD_PATH, 0, 0)
    os.chmod(GUARD_PATH, 0o755)
    with open(SERVICE_PATH, "w", encoding="utf-8") as fp:
        fp.write(SERVICE_CONTENT)
    with open(TIMER_PATH, "w", encoding="utf-8") as fp:
        fp.write(TIMER_CONTENT)
    logger.info("已写入守卫与 systemd 单元: %s / %s / %s", GUARD_PATH, SERVICE_PATH, TIMER_PATH)

    run_cmd(["systemctl", "daemon-reload"])
    res = run_cmd(["systemctl", "enable", "--now", os.path.basename(TIMER_PATH)])
    if res.returncode != 0:
        logger.error("启用 timer 失败: %s", res.stderr.strip())
        return 1
    logger.info("已启用 nm-connectivity-guard.timer（60 秒周期，仅在非 full 时重检）")

    # 立即执行一次守卫，确保当前图标状态恢复
    res = run_cmd([GUARD_PATH], timeout=45)
    if res.returncode != 0:
        logger.warning("守卫执行返回 rc=%s: %s", res.returncode, res.stderr.strip())
    # 若守卫没有恢复，显式再触发一次检查
    conn = nm_connectivity()
    if conn != "full":
        logger.info("当前 Connectivity=%s，显式触发 nmcli networking connectivity check", conn)
        run_cmd([NMCLI, "networking", "connectivity", "check"], timeout=30)
    conn = nm_connectivity()
    logger.info("当前 Connectivity=%s（GNOME 图标依据：非 full 时显示问号）", conn)
    if conn != "full":
        logger.error("连通性仍未恢复 full；请检查 Clash fake-ip / 路由与 HTTP 204 探测")
        return 1
    logger.info("应用完成：图标应已恢复正常；后续每 60 秒自动巡检，仅在非 full 时重检")
    return 0


def rollback_guard(logger):
    require_root()
    run_cmd(["systemctl", "disable", "--now", os.path.basename(TIMER_PATH)])
    for path in (TIMER_PATH, SERVICE_PATH, GUARD_PATH):
        if os.path.exists(path):
            os.remove(path)
            logger.info("已移除 %s", path)
    run_cmd(["systemctl", "daemon-reload"])
    logger.info("已回滚连通性自愈守卫")
    return 0


def main():
    parser = argparse.ArgumentParser(description="修复 GNOME 网卡/无线图标问号并安装 NetworkManager 连通性自愈守卫")
    parser.add_argument("action", nargs="?", choices=["check", "apply", "rollback"], default="check",
                        help="check=只读诊断（默认），apply=立即重检并安装 60s 自愈 timer，rollback=卸载守卫")
    args = parser.parse_args()
    logger = setup_logger()
    if args.action == "check":
        return show_status()
    if args.action == "apply":
        return apply_guard(logger)
    if args.action == "rollback":
        return rollback_guard(logger)
    return 0


if __name__ == "__main__":
    sys.exit(main())
