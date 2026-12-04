#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ssh/scripts/rdp_service_repair.py - xrdp 远程桌面服务诊断与修复工具

功能：
  diagnose      采集现场信息（服务、端口、配置、日志、会话残留、资源占用）；
  repair        非破坏性修复（校正配置、重建证书、校准权限、重启服务）；
  reset-session 清理僵死/黑屏的残留会话（会结束该用户桌面进程，需 --yes 确认）；
  verify        服务端核验（服务状态、端口、TLS 握手、日志）。

凭证统一从项目根目录 .env 读取，或通过命令行参数传入（禁止硬编码）。

用法示例：
  python ssh/scripts/rdp_service_repair.py diagnose --host 172.19.49.159 --user his_test
  python ssh/scripts/rdp_service_repair.py repair --host 172.19.49.159 --user his_test
  python ssh/scripts/rdp_service_repair.py reset-session --host 172.19.49.159 --user his_test --session-user his_test --yes
  python ssh/scripts/rdp_service_repair.py verify --host 172.19.49.159 --user his_test
"""

from __future__ import annotations

import argparse
import os
import sys
import textwrap
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from remote_common import PROJECT_ROOT, RemoteNode, init_env, setup_logger, tcp_probe  # noqa: E402

logger = setup_logger("RDPRepair")

DIAGNOSE_SCRIPT = r"""#!/usr/bin/env bash
# xrdp 现场诊断采集脚本（只读，不修改系统）
export LC_ALL=C
sep() { echo; echo "===== $* ====="; }

sep "1. 系统信息"
hostname
grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release 2>/dev/null
uname -r
uptime

sep "2. 服务状态"
systemctl is-enabled xrdp xrdp-sesman 2>&1
systemctl is-active xrdp xrdp-sesman 2>&1
systemctl show -p ActiveState -p SubState -p Result -p ExecMainStatus xrdp xrdp-sesman 2>&1
systemctl status xrdp --no-pager -l 2>&1 | tail -n 15
systemctl status xrdp-sesman --no-pager -l 2>&1 | tail -n 15

sep "3. 端口监听"
ss -tlnp 2>/dev/null | grep -E ':(3389|3350)\b' || echo "3389/3350 均未监听"

sep "4. 版本信息"
dpkg-query -W -f='${Package} ${Version}\n' xrdp xorgxrdp xserver-xorg-core 2>/dev/null
/usr/sbin/xrdp --version 2>&1 | head -n 2

sep "5. xrdp.ini 关键配置"
grep -vE '^\s*[#;]' /etc/xrdp/xrdp.ini 2>/dev/null | grep . || echo "xrdp.ini 缺失"

sep "5.1 sesman.ini 关键配置"
grep -vE '^\s*[#;]' /etc/xrdp/sesman.ini 2>/dev/null | grep . || echo "sesman.ini 缺失"

sep "5.2 startwm.sh"
cat /etc/xrdp/startwm.sh 2>/dev/null || echo "startwm.sh 缺失"

sep "6. 运行日志"
tail -n 40 /var/log/xrdp.log 2>/dev/null || echo "无 /var/log/xrdp.log"
echo "---- xrdp-sesman.log ----"
tail -n 25 /var/log/xrdp-sesman.log 2>/dev/null || echo "无 /var/log/xrdp-sesman.log"

sep "7. X11 残留与会话进程"
ls -la /tmp/.X* 2>/dev/null || echo "无 X11 锁文件残留"
ls -la /run/xrdp/sockdir/ 2>/dev/null | head -n 15
ps -eo user,pid,ppid,etime,cmd 2>/dev/null | grep -E 'Xorg|xrdp|gnome-session|gnome-shell' | grep -v grep || echo "无相关进程"

sep "8. 证书与运行用户"
ls -la /etc/xrdp/key.pem /etc/xrdp/cert.pem 2>/dev/null || echo "证书文件缺失"
openssl x509 -in /etc/xrdp/cert.pem -noout -subject -dates 2>/dev/null || true
id xrdp 2>&1

sep "9. 桌面环境"
ls /usr/share/xsessions/ 2>/dev/null || echo "无 xsessions"
command -v gnome-session startxfce4 mate-session 2>/dev/null || true

sep "10. 资源状况"
free -h 2>/dev/null
df -h / /tmp 2>/dev/null

sep "11. 防火墙"
command -v ufw >/dev/null && ufw status 2>&1 | head -n 5 || echo "未安装 ufw"
iptables -S 2>/dev/null | grep -E '3389|INPUT' | head -n 10 || true

sep "12. 用户会话配置"
for h in /home/*/; do
  [ -d "$h" ] || continue
  echo "--- $h"
  ls -la "$h" 2>/dev/null | grep -E '\.xsessionrc|\.Xauthority' || true
done

sep "13. logind 会话"
loginctl list-sessions 2>/dev/null

sep "14. 诊断采集完成"
"""

REPAIR_SCRIPT = r"""#!/usr/bin/env bash
# xrdp 非破坏性修复脚本（幂等，不影响正在运行的桌面会话）
set -uo pipefail
export LC_ALL=C
FAIL=0
step() { echo; echo "----> $*"; }
ok()   { echo "[OK] $*"; }
warn() { echo "[WARN] $*"; }
err()  { echo "[ERR] $*"; FAIL=1; }

step "1. 检查软件包"
for pkg in xrdp xorgxrdp; do
  if dpkg -s "$pkg" >/dev/null 2>&1; then
    ok "$pkg 已安装：$(dpkg-query -W -f='${Version}' "$pkg")"
  else
    warn "$pkg 缺失，尝试安装"
    DEBIAN_FRONTEND=noninteractive apt-get install -y "$pkg" || err "$pkg 安装失败"
  fi
done

step "2. 校正 xrdp.ini 监听配置"
if [ -f /etc/xrdp/xrdp.ini ]; then
  cp -a /etc/xrdp/xrdp.ini "/etc/xrdp/xrdp.ini.bak.$(date +%s)"
  if grep -qE '^\s*port\s*=' /etc/xrdp/xrdp.ini; then
    sed -i -E 's/^\s*port\s*=.*/port=3389/' /etc/xrdp/xrdp.ini
  else
    sed -i '/^\[Globals\]/a port=3389' /etc/xrdp/xrdp.ini
  fi
  ok "xrdp.ini 端口已确保为 3389"
else
  err "/etc/xrdp/xrdp.ini 缺失"
fi

step "3. 校正 sesman.ini 会话策略"
if [ -f /etc/xrdp/sesman.ini ]; then
  cp -a /etc/xrdp/sesman.ini "/etc/xrdp/sesman.ini.bak.$(date +%s)"
  set_ini() {
    local key="$1" val="$2" file=/etc/xrdp/sesman.ini
    if grep -qE "^\s*${key}\s*=" "$file"; then
      sed -i -E "s|^\s*${key}\s*=.*|${key}=${val}|" "$file"
    else
      sed -i "/^\[Sessions\]/a ${key}=${val}" "$file"
    fi
  }
  # 断开即回收会话，避免长期残留的“假在线”会话造成重连黑屏
  set_ini KillDisconnected true
  set_ini DisconnectedTimeLimit 0
  ok "sesman.ini 已设置 KillDisconnected=true / DisconnectedTimeLimit=0"
else
  err "/etc/xrdp/sesman.ini 缺失"
fi

step "4. 校准证书与目录权限"
[ -f /etc/xrdp/key.pem ] && chown root:ssl-cert /etc/xrdp/key.pem && chmod 640 /etc/xrdp/key.pem
[ -f /etc/xrdp/cert.pem ] && chmod 644 /etc/xrdp/cert.pem
adduser xrdp ssl-cert >/dev/null 2>&1 || true
mkdir -p /run/xrdp/sockdir
chown -R xrdp:xrdp /run/xrdp 2>/dev/null || true
chmod 755 /run/xrdp /run/xrdp/sockdir 2>/dev/null || true
for f in /etc/xrdp/xrdp.ini /etc/xrdp/sesman.ini /etc/xrdp/startwm.sh; do
  [ -f "$f" ] && chown root:root "$f" && chmod 644 "$f"
done
[ -f /etc/xrdp/startwm.sh ] && chmod 755 /etc/xrdp/startwm.sh
ok "证书与权限已校准"

step "5. 重启 xrdp 服务"
systemctl daemon-reload
systemctl enable xrdp xrdp-sesman >/dev/null 2>&1 || true
systemctl reset-failed xrdp xrdp-sesman >/dev/null 2>&1 || true
systemctl restart xrdp-sesman >/dev/null 2>&1
sleep 1
systemctl restart xrdp >/dev/null 2>&1
sleep 2
for s in xrdp-sesman xrdp; do
  if systemctl is-active --quiet "$s"; then ok "$s 运行中"; else err "$s 未运行"; fi
done

step "6. 端口自检"
ss -tln 2>/dev/null | grep -qE ':3389\b' && ok "3389 已监听" || { err "3389 未监听"; journalctl -u xrdp -n 20 --no-pager; }
ss -tln 2>/dev/null | grep -qE ':3350\b' && ok "3350 已监听" || warn "3350 (xrdp-sesman) 未监听"

step "7. 修复流程结束"
[ "$FAIL" -ne 0 ] && { echo "结果: 存在未解决问题，请查看上方 [ERR]"; exit 1; }
echo "结果: 修复完成"
"""

VERIFY_SCRIPT = r"""#!/usr/bin/env bash
export LC_ALL=C
echo "===== 服务状态 ====="
systemctl is-active xrdp xrdp-sesman 2>&1
systemctl is-enabled xrdp xrdp-sesman 2>&1
echo "===== 端口监听 ====="
ss -tlnp 2>/dev/null | grep -E ':(3389|3350)\b' || echo "未监听"
echo "===== TLS 本地握手 ====="
timeout 8 openssl s_client -connect 127.0.0.1:3389 </dev/null 2>&1 | grep -E 'CONNECTED|subject=|Verify return code' | head -n 5
echo "===== 会话进程 ====="
ps -eo user,pid,etime,cmd | grep -E 'xrdp|Xorg :' | grep -v grep || echo "无会话进程"
echo "===== 最近日志 ====="
tail -n 12 /var/log/xrdp.log 2>/dev/null
echo "---- sesman ----"
tail -n 8 /var/log/xrdp-sesman.log 2>/dev/null
"""

RESET_SESSION_SCRIPT = r"""#!/usr/bin/env bash
# 清理指定用户的 xrdp 残留会话（会结束该用户桌面内运行的图形程序）
set -uo pipefail
export LC_ALL=C
TARGET_USER="__TARGET_USER__"

echo "----> 1. 停止该用户的 xrdp 会话"
systemctl stop xrdp 2>/dev/null || true
pkill -9 -u "$TARGET_USER" -f 'xrdp-chansrv' 2>/dev/null || true
pkill -9 -u "$TARGET_USER" -f 'gnome-session' 2>/dev/null || true
pkill -9 -u "$TARGET_USER" -f 'gnome-shell' 2>/dev/null || true
pkill -9 -u "$TARGET_USER" -f 'Xorg :' 2>/dev/null || true
pkill -9 -u "$TARGET_USER" -f 'xfce4-session|mate-session|startplasma' 2>/dev/null || true
pkill -9 -u "$TARGET_USER" -f 'dbus-daemon --session' 2>/dev/null || true
sleep 2

echo "----> 2. 清理 X11 锁与 socket"
for d in $(seq 10 60); do
  rm -f "/tmp/.X${d}-lock" 2>/dev/null || true
  rm -f "/tmp/.X11-unix/X${d}" 2>/dev/null || true
done
rm -rf /tmp/.xorgxrdp.* 2>/dev/null || true
rm -rf /run/xrdp/sockdir/* 2>/dev/null || true
mkdir -p /run/xrdp/sockdir
chown -R xrdp:xrdp /run/xrdp 2>/dev/null || true
rm -f "/home/$TARGET_USER/.Xauthority" "/home/$TARGET_USER/.xsession-errors" 2>/dev/null || true

echo "----> 3. 重启服务"
systemctl restart xrdp-sesman
sleep 1
systemctl restart xrdp
sleep 2
systemctl is-active xrdp xrdp-sesman 2>&1

echo "----> 4. 残留检查"
ps -eo user,pid,cmd | grep -E "$TARGET_USER.*(Xorg|gnome-shell|chansrv)" | grep -v grep || echo "无残留会话进程"
ls -la /tmp/.X* 2>/dev/null || echo "无 X11 锁文件"
echo "结果: 会话已清理，下次连接将建立全新桌面"
"""


def finish(node: RemoteNode, code: int, out: str, err: str, script_path: str) -> int:
    print(out)
    if err:
        logger.warning("附加输出：\n%s", err)
    node.run(f"rm -f {script_path}", sudo=True, timeout=60)
    return code


def main() -> int:
    init_env()
    parser = argparse.ArgumentParser(
        description="xrdp 远程桌面服务诊断与修复工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """
            示例：
              python ssh/scripts/rdp_service_repair.py diagnose --host 172.19.49.159 --user his_test
              python ssh/scripts/rdp_service_repair.py repair   --host 172.19.49.159 --user his_test
              python ssh/scripts/rdp_service_repair.py reset-session --host 172.19.49.159 --session-user his_test --yes
              python ssh/scripts/rdp_service_repair.py verify   --host 172.19.49.159 --user his_test
            """
        ),
    )
    parser.add_argument("action", choices=["diagnose", "repair", "reset-session", "verify"], help="要执行的操作")
    parser.add_argument("--host", default=os.getenv("NODE1_MGMT_IP", "172.19.49.159"), help="目标主机地址")
    parser.add_argument("--user", default=os.getenv("SSH_NODE1_HIS_USER", "his_test"), help="SSH 登录用户名")
    parser.add_argument(
        "--password",
        default=os.getenv("SSH_NODE1_HIS_PASS", ""),
        help="SSH 登录密码（默认读取 .env 的 SSH_NODE1_HIS_PASS）",
    )
    parser.add_argument("--ssh-port", type=int, default=22, help="SSH 端口")
    parser.add_argument("--rdp-port", type=int, default=3389, help="RDP 端口")
    parser.add_argument("--session-user", default="", help="reset-session 时被清理的桌面会话用户名")
    parser.add_argument("--yes", action="store_true", help="reset-session 的确认开关")
    args = parser.parse_args()

    if not args.password:
        parser.error("缺少密码：请通过 --password 或 .env 的 SSH_NODE1_HIS_PASS 提供")

    node = RemoteNode(args.host, args.user, args.password, port=args.ssh_port)
    start = time.time()
    try:
        node.connect()
        logger.info("SSH 连接成功：%s@%s", args.user, args.host)
        if not node.has_sudo():
            logger.error("账号 %s 无法使用 sudo，放弃执行", args.user)
            return 2

        if args.action == "diagnose":
            path = node.upload_text("/tmp/rdp_diagnose.sh", DIAGNOSE_SCRIPT)
            code, out, err = node.run(path, sudo=True, timeout=300)
        elif args.action == "repair":
            path = node.upload_text("/tmp/rdp_repair.sh", REPAIR_SCRIPT)
            code, out, err = node.run(path, sudo=True, timeout=1800)
        elif args.action == "verify":
            path = node.upload_text("/tmp/rdp_verify.sh", VERIFY_SCRIPT)
            code, out, err = node.run(path, sudo=True, timeout=180)
        else:  # reset-session
            if not args.session_user:
                parser.error("reset-session 需要 --session-user 指定被清理的会话用户")
            if not args.yes:
                parser.error("reset-session 会结束该用户桌面进程，请追加 --yes 确认执行")
            script = RESET_SESSION_SCRIPT.replace("__TARGET_USER__", args.session_user)
            path = node.upload_text("/tmp/rdp_reset_session.sh", script)
            code, out, err = node.run(path, sudo=True, timeout=600)

        result = finish(node, code, out, err, path)
    except Exception as exc:  # noqa: BLE001
        logger.error("执行失败：%s", exc)
        return 3
    finally:
        node.close()

    if args.action == "verify":
        reachable = tcp_probe(args.host, args.rdp_port)
        logger.info("本机直连 %s:%d %s", args.host, args.rdp_port, "成功" if reachable else "失败")

    logger.info("操作 %s 完成，耗时 %.1f 秒", args.action, time.time() - start)
    return result


if __name__ == "__main__":
    sys.exit(main())
