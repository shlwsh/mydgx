#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/fix_wifi_roam.py - 修复工作站 WN-Office 无线频繁漫游导致的断网 / RDP 断线

背景：
  NetworkManager 对多 BSSID 的 WN-Office 连接会下发
  bgscan="simple:30:-65:300"；信号弱于 -65 dBm 时每 30 秒扫描并漫游。
  同时 AP 通过 802.11v WNM 下发 Disassociation Imminent (Timer 0)，
  wpa_supplicant 默认执行 BTM 漫游。每次漫游都会重启 DHCP，
  造成秒级断网，RDP TCP 连接随之卡顿或断开。

处置：
  安装 NetworkManager dispatcher 钩子（/etc/NetworkManager/dispatcher.d/50-wifi-stabilize），
  在无线连接 up / dhcp4-change 时：
    1. 设置 wpa_supplicant disable_btm=1，忽略 AP 的 BTM 漫游驱动；
    2. 将当前网络的 bgscan 调为 simple:30:-85:86400（信号低于 -85 dBm 才短周期扫描）。
  支持 --check / --apply / --rollback，需以 root 或 sudo 运行。
"""

import argparse
import logging
import os
import shutil
import stat
import subprocess
import sys
import time

LOGGER_NAME = "FixWifiRoam"
HOOK_PATH = "/etc/NetworkManager/dispatcher.d/50-wifi-stabilize"
HOOK_MARK = "wifi-stabilize-dispatcher-hook"
DEFAULT_IFACE = "wlP9s9"
CALM_BGSCAN = '"simple:30:-85:86400"'
DEFAULT_BGSCAN = '"simple:30:-65:300"'

HOOK_TEMPLATE = r'''#!/usr/bin/python3
# -*- coding: utf-8 -*-
# wifi-stabilize-dispatcher-hook
"""NetworkManager dispatcher hook: 关闭 BTM 漫游驱动并放慢 bgscan，防止 WN-Office 频繁漫游断网。"""
import logging
import subprocess
import sys
import time

IFACE = "{iface}"
BGSCAN = {bgscan!r}
WPA_CLI = "/usr/sbin/wpa_cli"
LOG_FILE = "/var/log/wifi-stabilize.log"


def setup_logger():
    logger = logging.getLogger("WiFiStabilize")
    logger.setLevel(logging.INFO)
    try:
        handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s"))
    logger.addHandler(handler)
    return logger


def wpa(*args):
    try:
        return subprocess.run(
            [WPA_CLI, "-i", IFACE, *args],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def main():
    logger = setup_logger()
    if len(sys.argv) < 3:
        return 0
    iface, action = sys.argv[1], sys.argv[2]
    if iface != IFACE or action not in ("up", "dhcp4-change", "reapply"):
        return 0

    net_id = None
    for _ in range(25):
        status = wpa("status")
        if status.returncode == 0 and "wpa_state=COMPLETED" in status.stdout:
            listing = wpa("list_networks").stdout
            for line in listing.splitlines()[1:]:
                parts = line.split("\t")
                if len(parts) >= 3 and "[CURRENT]" in line:
                    net_id = parts[0]
                    break
            if net_id is not None:
                break
        time.sleep(0.2)

    if net_id is None:
        logger.warning("未找到当前已连接的 wpa_supplicant 网络，跳过稳定化（action=%s）", action)
        return 0

    r1 = wpa("set", "disable_btm", "1")
    r2 = wpa("set_network", net_id, "bgscan", BGSCAN)
    if r1.returncode != 0 or r2.returncode != 0:
        logger.warning("稳定化设置部分失败: disable_btm=%r bgscan=%r", r1.stdout or r1.stderr,
                       r2.stdout or r2.stderr)
    else:
        logger.info("已应用无线稳定化: iface=%s action=%s disable_btm=1 bgscan=%s",
                    iface, action, BGSCAN)
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def setup_logger():
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s"))
    logger.addHandler(handler)
    return logger


def run_cmd(cmd, check=False, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=check)
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def require_root():
    if os.geteuid() != 0:
        print("请使用 sudo 运行本脚本（需要写入 /etc/NetworkManager/dispatcher.d 和调用 wpa_cli）", file=sys.stderr)
        sys.exit(1)


def wpa_cli(iface, *args):
    return run_cmd(["/usr/sbin/wpa_cli", "-i", iface, *args])


def current_net_id(iface):
    listing = wpa_cli(iface, "list_networks").stdout
    for line in listing.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 3 and "[CURRENT]" in line:
            return parts[0]
    return "0"


def show_status(iface, logger):
    print("== 无线状态 ==")
    link = run_cmd(["iw", "dev", iface, "link"])
    for line in link.stdout.splitlines()[:8]:
        print(f"  {line.strip()}")
    if link.returncode != 0:
        print(f"  iw link 失败: {link.stderr.strip()}")

    print("== 近 24 小时漫游/重连统计 ==")
    klog = run_cmd(["journalctl", "-k", "--since", "24 hours ago", "--no-pager"], timeout=15).stdout
    disc = sum(1 for line in klog.splitlines() if "disconnect from AP" in line)
    wlog = run_cmd(["journalctl", "-u", "wpa_supplicant", "--since", "24 hours ago", "--no-pager"],
                   timeout=15).stdout
    conn = sum(1 for line in wlog.splitlines() if "CTRL-EVENT-CONNECTED" in line)
    wnm = sum(1 for line in wlog.splitlines() if "WNM: Disassociation Imminent" in line)
    print(f"  内核切 AP 次数(disconnect from AP): {disc}")
    print(f"  wpa 重新连接次数(CTRL-EVENT-CONNECTED): {conn}")
    print(f"  AP WNM BTM 请求次数: {wnm}")

    hook_ok = os.path.isfile(HOOK_PATH) and HOOK_MARK in open(HOOK_PATH, encoding="utf-8", errors="ignore").read()
    since_ok = True
    if hook_ok:
        hook_mtime = os.path.getmtime(HOOK_PATH)
        since_ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(hook_mtime))
        klog_since = run_cmd(["journalctl", "-k", "--since", since_ts, "--no-pager"], timeout=15).stdout
        disc_since = sum(1 for line in klog_since.splitlines() if "disconnect from AP" in line)
        wlog_since = run_cmd(["journalctl", "-u", "wpa_supplicant", "--since", since_ts, "--no-pager"],
                             timeout=15).stdout
        roam_since = sum(1 for line in wlog_since.splitlines() if "SME: Trying to authenticate" in line)
        hours = max((time.time() - hook_mtime) / 3600.0, 1.0 / 60)
        # 允许 AP/802.1X 每天最多约 2 次正常重认证；修复前为每 30 秒一次（数百次/天）
        allowed = max(2, int(hours / 24 * 2) + 1)
        print(f"== 钩子安装（{since_ts}）后漫游统计 ==")
        print(f"  内核切 AP 次数: {disc_since}（已运行 {hours / 24:.1f} 天，允许 <= {allowed}）")
        print(f"  wpa 重新认证次数: {roam_since}")
        since_ok = disc_since <= allowed

    print("== wpa_supplicant 运行参数 ==")
    btm_r = wpa_cli(iface, "get", "disable_btm")
    btm = btm_r.stdout.strip()
    nid = current_net_id(iface)
    bg_r = wpa_cli(iface, "get_network", nid, "bgscan")
    bg = bg_r.stdout.strip()
    if "Permission denied" in (btm_r.stderr + bg_r.stderr):
        print("  （非 root 无法访问 wpa_supplicant 控制口，请用 sudo 运行 --check 查看运行参数）")
    else:
        print(f"  disable_btm = {btm or '<unknown>'}")
        print(f"  network[{nid}].bgscan = {bg or '<unknown>'}")

    print("== 持久化钩子 ==")
    print(f"  {HOOK_PATH}: {'已安装' if hook_ok else '未安装'}")

    healthy = btm.endswith("1") and "simple:30:-85:86400" in bg and hook_ok and since_ok
    if healthy:
        print("[结论] PASS：无线漫游已稳定，持久化钩子已就位")
    else:
        print("[结论] WARN：无线仍可能频繁漫游或持久化未完成，执行 --apply 修复")
    return 0 if healthy else 1


def apply_fix(iface, logger):
    require_root()
    if os.path.exists(HOOK_PATH):
        with open(HOOK_PATH, encoding="utf-8", errors="ignore") as fp:
            old = fp.read()
        if HOOK_MARK not in old:
            backup = f"{HOOK_PATH}.bak.{time.strftime('%Y%m%d%H%M%S')}"
            shutil.copy2(HOOK_PATH, backup)
            logger.info("已备份原钩子到 %s", backup)
    content = HOOK_TEMPLATE.format(iface=iface, bgscan=CALM_BGSCAN)
    with open(HOOK_PATH, "w", encoding="utf-8") as fp:
        fp.write(content)
    os.chown(HOOK_PATH, 0, 0)
    os.chmod(HOOK_PATH, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    logger.info("已写入并授权 NetworkManager dispatcher 钩子: %s", HOOK_PATH)

    res = run_cmd([HOOK_PATH, iface, "up"], timeout=15)
    if res.returncode != 0:
        logger.error("立即执行钩子失败: rc=%s stderr=%s", res.returncode, res.stderr.strip())
    else:
        logger.info("已立即应用无线稳定化参数")

    btm = wpa_cli(iface, "get", "disable_btm").stdout.strip()
    nid = current_net_id(iface)
    bg = wpa_cli(iface, "get_network", nid, "bgscan").stdout.strip()
    logger.info("当前生效值: disable_btm=%s bgscan=%s", btm, bg)
    if not (btm.endswith("1") and "simple:30:-85:86400" in bg):
        logger.error("无线稳定化参数未生效，请检查 /var/log/wifi-stabilize.log 与 journalctl -u wpa_supplicant")
        return 1
    logger.info("应用完成；后续每次无线重连都会自动重新下发稳定化参数")
    return 0


def rollback_fix(iface, logger):
    require_root()
    if os.path.exists(HOOK_PATH):
        os.remove(HOOK_PATH)
        logger.info("已移除 dispatcher 钩子: %s", HOOK_PATH)
    else:
        logger.info("钩子不存在，无需移除")
    wpa_cli(iface, "set", "disable_btm", "0")
    nid = current_net_id(iface)
    wpa_cli(iface, "set_network", nid, "bgscan", DEFAULT_BGSCAN)
    logger.info("已恢复 wpa_supplicant 默认参数（disable_btm=0，bgscan=%s）", DEFAULT_BGSCAN)
    return 0


def main():
    parser = argparse.ArgumentParser(description="修复工作站 WN-Office 无线频繁漫游导致的断网 / RDP 断线")
    parser.add_argument("action", nargs="?", choices=["check", "apply", "rollback"], default="check",
                        help="check=只读诊断（默认），apply=安装钩子并立即应用，rollback=移除钩子并恢复默认参数")
    parser.add_argument("--iface", default=DEFAULT_IFACE, help=f"无线网卡名（默认 {DEFAULT_IFACE}）")
    args = parser.parse_args()
    logger = setup_logger()
    if args.action == "check":
        return show_status(args.iface, logger)
    if args.action == "apply":
        return apply_fix(args.iface, logger)
    if args.action == "rollback":
        return rollback_fix(args.iface, logger)
    return 0


if __name__ == "__main__":
    sys.exit(main())
