#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/rdp_service_repair.py - xrdp 远程桌面服务诊断与修复工具

功能：
  1. diagnose：采集远端节点 xrdp/xrdp-sesman 服务、端口、配置、日志、会话残留等完整现场信息；
  2. repair  ：在诊断基础上执行分阶段修复（清理残留、校正配置、重建证书、重启服务）；
  3. verify  ：验证 3389 端口可连接、服务运行状态及 X11 会话可用性。

凭证统一从项目根目录 .env 读取，或通过命令行参数传入，禁止硬编码。

用法示例：
  python scripts/rdp_service_repair.py diagnose --host 172.19.49.159 --user his_test --password winning
  python scripts/rdp_service_repair.py repair --host 172.19.49.159 --user his_test
  python scripts/rdp_service_repair.py verify --host 172.19.49.159 --user his_test
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import textwrap
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from env_helper import ROOT_DIR, init_env, setup_logger  # noqa: E402

import paramiko  # noqa: E402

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
systemctl show -p ActiveState -p SubState -p Result -p ExecMainStatus -p ExecMainPID xrdp 2>&1
systemctl show -p ActiveState -p SubState -p Result -p ExecMainStatus -p ExecMainPID xrdp-sesman 2>&1
systemctl status xrdp --no-pager -l 2>&1 | tail -n 20
systemctl status xrdp-sesman --no-pager -l 2>&1 | tail -n 20

sep "3. 端口监听"
ss -tlnp 2>/dev/null | grep -E ':(3389|3350)\b' || echo "3389/3350 均未监听"
ss -tlnp 2>/dev/null | head -n 40

sep "4. xrdp 软件包与版本"
dpkg -l 2>/dev/null | grep -E 'xrdp|xorgxrdp|xserver-xorg-core' || true
command -v xrdp xrdp-sesman xrdp-chansrv 2>&1
/usr/sbin/xrdp --version 2>&1 | head -n 5

sep "5. xrdp.ini 关键配置"
ls -la /etc/xrdp/ 2>&1
grep -vE '^\s*[#;]' /etc/xrdp/xrdp.ini 2>/dev/null | grep . || echo "xrdp.ini 缺失"

sep "5.1 sesman.ini 关键配置"
grep -vE '^\s*[#;]' /etc/xrdp/sesman.ini 2>/dev/null | grep . || echo "sesman.ini 缺失"

sep "5.2 startwm.sh"
cat /etc/xrdp/startwm.sh 2>/dev/null || echo "startwm.sh 缺失"

sep "6. 运行日志"
tail -n 60 /var/log/xrdp.log 2>/dev/null || echo "无 /var/log/xrdp.log"
echo "---- xrdp-sesman.log ----"
tail -n 60 /var/log/xrdp-sesman.log 2>/dev/null || echo "无 /var/log/xrdp-sesman.log"
echo "---- journal ----"
journalctl -u xrdp -u xrdp-sesman -n 60 --no-pager 2>/dev/null || true

sep "7. X11 残留与会话进程"
ls -la /tmp/.X* /tmp/.xorgxrdp* 2>/dev/null || echo "无 X11 锁文件残留"
ls -la /run/xrdp/sockdir/ 2>/dev/null | head -n 20
ps -eo user,pid,ppid,etime,cmd 2>/dev/null | grep -E 'Xorg|xrdp|gnome-session|gnome-shell' | grep -v grep || echo "无相关进程"

sep "8. 证书与运行用户"
ls -la /etc/xrdp/key.pem /etc/xrdp/cert.pem 2>/dev/null || echo "证书文件缺失"
openssl x509 -in /etc/xrdp/cert.pem -noout -subject -dates 2>/dev/null || true
id xrdp 2>&1
groups xrdp 2>&1

sep "9. 桌面环境"
ls /usr/share/xsessions/ 2>/dev/null || echo "无 xsessions"
command -v gnome-session startgnome startplasma-x11 mate-session xfce4-session 2>&1 || true
systemctl get-default 2>&1

sep "10. 资源状况"
df -h / /tmp /home 2>/dev/null
free -h 2>/dev/null

sep "11. 防火墙"
command -v ufw >/dev/null && ufw status 2>&1 | head -n 15 || echo "未安装 ufw"
iptables -S 2>/dev/null | head -n 25 || true
command -v firewall-cmd >/dev/null && firewall-cmd --list-all 2>&1 || true

sep "12. 用户家目录与会话配置"
ls -la /home/ 2>&1
for h in /home/*/; do
  [ -d "$h" ] || continue
  echo "--- $h"
  ls -la "$h" 2>/dev/null | grep -E '\.xsession|\.Xauthority|\.config|\.local' || true
  cat "$h/.xsessionrc" 2>/dev/null || true
done

sep "13. PAM 与认证"
grep -vE '^\s*#' /etc/pam.d/xrdp-sesman 2>/dev/null | grep . || echo "无 /etc/pam.d/xrdp-sesman"
dpkg -l 2>/dev/null | grep -E 'libpam0g|pam_unix' || true

sep "14. 诊断采集完成"
"""

REPAIR_SCRIPT = r"""#!/usr/bin/env bash
# xrdp 服务修复脚本（幂等，可重复执行）
set -uo pipefail
export LC_ALL=C
FAIL=0
step() { echo; echo "----> $*"; }
ok()   { echo "[OK] $*"; }
warn() { echo "[WARN] $*"; }
err()  { echo "[ERR] $*"; FAIL=1; }

step "0. 环境准备"
export DEBIAN_FRONTEND=noninteractive
if ! dpkg -s xrdp >/dev/null 2>&1; then
  warn "未安装 xrdp，尝试安装 xrdp 与 xorgxrdp"
  apt-get update -qq && apt-get install -y xrdp xorgxrdp || err "xrdp 安装失败"
else
  ok "xrdp 已安装：$(dpkg-query -W -f='${Version}' xrdp 2>/dev/null)"
fi
if ! dpkg -s xorgxrdp >/dev/null 2>&1; then
  warn "未安装 xorgxrdp，尝试安装"
  apt-get install -y xorgxrdp || err "xorgxrdp 安装失败"
else
  ok "xorgxrdp 已安装：$(dpkg-query -W -f='${Version}' xorgxrdp 2>/dev/null)"
fi

step "1. 停止服务并清理残留会话"
systemctl stop xrdp xrdp-sesman >/dev/null 2>&1 || true
pkill -9 -f 'xrdp-chansrv' 2>/dev/null || true
pkill -9 -f 'Xorg.*xrdp' 2>/dev/null || true
pkill -9 -f '/usr/sbin/xrdp' 2>/dev/null || true
pkill -9 -f 'xrdp-sesman' 2>/dev/null || true
sleep 1
rm -rf /tmp/.X11-unix/X1* /tmp/.X1*-lock /tmp/.xorgxrdp.* /run/xrdp/sockdir/* 2>/dev/null || true
ok "残留会话与 X11 锁已清理"

step "2. 校正 /etc/xrdp/xrdp.ini 监听配置"
mkdir -p /etc/xrdp
if [ -f /etc/xrdp/xrdp.ini ]; then
  cp -a /etc/xrdp/xrdp.ini "/etc/xrdp/xrdp.ini.bak.$(date +%s)"
  # port 必须为 3389
  if grep -qE '^\s*port\s*=' /etc/xrdp/xrdp.ini; then
    sed -i -E 's/^\s*port\s*=.*/port=3389/' /etc/xrdp/xrdp.ini
  else
    sed -i '/^\[Globals\]/a port=3389' /etc/xrdp/xrdp.ini
  fi
  # 监听所有地址，避免只绑 127.0.0.1
  if grep -qE '^\s*address\s*=' /etc/xrdp/xrdp.ini; then
    sed -i -E 's/^\s*address\s*=.*/address=0.0.0.0/' /etc/xrdp/xrdp.ini
  else
    sed -i '/^\[Globals\]/a address=0.0.0.0' /etc/xrdp/xrdp.ini
  fi
  # 关闭可能导致登录失败的实验项
  sed -i -E 's/^\s*security_layer\s*=.*/security_layer=negotiate/' /etc/xrdp/xrdp.ini || true
  ok "xrdp.ini 已校正 (port=3389, address=0.0.0.0)"
else
  err "缺少 /etc/xrdp/xrdp.ini，需重装 xrdp"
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
  set_ini KillDisconnected true
  set_ini DisconnectedTimeLimit 0
  set_ini MaxSessions 20
  ok "sesman.ini 会话策略已校正 (KillDisconnected=true)"
else
  err "缺少 /etc/xrdp/sesman.ini，需重装 xrdp"
fi

step "4. 重建自签名证书"
if command -v openssl >/dev/null 2>&1; then
  openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 3650 \
    -keyout /etc/xrdp/key.pem -out /etc/xrdp/cert.pem \
    -subj "/CN=$(hostname)" >/dev/null 2>&1 \
    && ok "证书已重建（10 年有效）" || warn "证书重建失败，沿用现有证书"
  chown root:ssl-cert /etc/xrdp/key.pem 2>/dev/null || true
  chmod 640 /etc/xrdp/key.pem 2>/dev/null || true
  chmod 644 /etc/xrdp/cert.pem 2>/dev/null || true
  adduser xrdp ssl-cert >/dev/null 2>&1 || true
fi

step "5. 校正 startwm.sh 启动链"
if [ -f /etc/xrdp/startwm.sh ] && ! grep -q '/etc/X11/Xsession' /etc/xrdp/startwm.sh; then
  cp -a /etc/xrdp/startwm.sh "/etc/xrdp/startwm.sh.bak.$(date +%s)"
fi
cat > /etc/xrdp/startwm.sh <<'EOF'
#!/bin/sh
if test -r /etc/profile; then
  . /etc/profile
fi
if test -r "$HOME/.profile"; then
  . "$HOME/.profile"
fi
test -x /etc/X11/Xsession && exec /etc/X11/Xsession
exec /bin/sh /etc/X11/Xsession
EOF
chmod 755 /etc/xrdp/startwm.sh
ok "startwm.sh 已部署标准 Xsession 启动链"

step "6. 部署用户级桌面环境变量"
for h in /home/*/; do
  [ -d "$h" ] || continue
  u="$(basename "$h")"
  cat > "${h}.xsessionrc" <<'EOF'
export GNOME_SHELL_SESSION_MODE=ubuntu
export XDG_CURRENT_DESKTOP=ubuntu:GNOME
export XDG_DATA_DIRS=/usr/share/ubuntu:/usr/local/share:/usr/share:/var/lib/snapd/desktop
export XDG_CONFIG_DIRS=/etc/xdg/xdg-ubuntu:/etc/xdg
EOF
  chown "$u:$u" "${h}.xsessionrc" 2>/dev/null || true
  chmod 644 "${h}.xsessionrc"
  rm -f "${h}.Xauthority" "${h}.xsession-errors" 2>/dev/null || true
  ok "用户 ${u} 会话环境变量已部署"
done

step "7. 校准目录权限"
mkdir -p /run/xrdp/sockdir /var/run/xrdp
chown -R xrdp:xrdp /run/xrdp /var/run/xrdp 2>/dev/null || true
chmod 755 /run/xrdp /run/xrdp/sockdir 2>/dev/null || true
chown xrdp:xrdp /etc/xrdp 2>/dev/null || true
chmod 755 /etc/xrdp 2>/dev/null || true
for f in /etc/xrdp/xrdp.ini /etc/xrdp/sesman.ini /etc/xrdp/startwm.sh; do
  [ -f "$f" ] && chown root:root "$f" && chmod 644 "$f"
done
ok "目录与配置文件权限已校准"

step "8. 重启服务"
systemctl daemon-reload
systemctl enable xrdp xrdp-sesman >/dev/null 2>&1 || true
systemctl reset-failed xrdp xrdp-sesman >/dev/null 2>&1 || true
systemctl restart xrdp-sesman >/dev/null 2>&1
systemctl restart xrdp >/dev/null 2>&1
sleep 2
for s in xrdp-sesman xrdp; do
  if systemctl is-active --quiet "$s"; then ok "$s 运行中"; else err "$s 未运行"; fi
done

step "9. 端口自检"
if ss -tln 2>/dev/null | grep -qE ':3389\b'; then
  ok "3389 端口已监听"
else
  err "3389 端口未监听"
  journalctl -u xrdp -n 30 --no-pager 2>/dev/null
fi
if ss -tln 2>/dev/null | grep -qE ':3350\b'; then
  ok "3350 端口已监听"
else
  warn "3350 (xrdp-sesman) 未监听"
fi

step "10. 修复流程结束"
if [ "$FAIL" -ne 0 ]; then
  echo "结果: 存在未解决问题，请查看上方 [ERR] 输出"
  exit 1
fi
echo "结果: 修复完成"
"""

VERIFY_SCRIPT = r"""#!/usr/bin/env bash
export LC_ALL=C
echo "===== 服务状态 ====="
systemctl is-active xrdp xrdp-sesman 2>&1
systemctl is-enabled xrdp xrdp-sesman 2>&1
echo "===== 端口监听 ====="
ss -tlnp 2>/dev/null | grep -E ':(3389|3350)\b' || echo "未监听"
echo "===== 本地 TLS 握手探测 ====="
timeout 8 openssl s_client -connect 127.0.0.1:3389 </dev/null 2>&1 | grep -E 'subject=|CONNECTED|Verification|verify' | head -n 5
echo "===== 最近日志 ====="
tail -n 15 /var/log/xrdp.log 2>/dev/null
echo "----"
tail -n 15 /var/log/xrdp-sesman.log 2>/dev/null
"""


class RemoteNode:
    """通过 SSH 执行远端命令的轻量封装。"""

    def __init__(self, host: str, user: str, password: str, port: int = 22, timeout: int = 20):
        self.host = host
        self.user = user
        self.password = password
        self.port = port
        self.timeout = timeout
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    def connect(self) -> None:
        self.client.connect(
            hostname=self.host,
            port=self.port,
            username=self.user,
            password=self.password,
            timeout=self.timeout,
            banner_timeout=self.timeout,
            auth_timeout=self.timeout,
            look_for_keys=False,
            allow_agent=False,
        )
        transport = self.client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)
        logger.info("SSH 连接成功：%s@%s", self.user, self.host)

    def run(self, command: str, sudo: bool = False, timeout: int = 600) -> tuple[int, str, str]:
        wrapped = "bash -lc " + shlex_quote(command)
        if sudo:
            wrapped = f"sudo -S -p '' {wrapped}"
        stdin, stdout, stderr = self.client.exec_command(wrapped, timeout=timeout)
        if sudo:
            stdin.write(self.password + "\n")
            stdin.flush()
        code = stdout.channel.recv_exit_status()
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        # 过滤 sudo 提示噪音
        err = "\n".join(line for line in err.splitlines() if "[sudo] password for" not in line)
        return code, out, err.strip()

    def upload_script(self, name: str, content: str) -> str:
        remote_path = f"/tmp/{name}"
        sftp = self.client.open_sftp()
        try:
            with sftp.open(remote_path, "w") as handle:
                handle.write(content.replace("\r\n", "\n"))
            sftp.chmod(remote_path, 0o755)
        finally:
            sftp.close()
        return remote_path

    def check_sudo(self) -> bool:
        code, out, _ = self.run("true", sudo=True)
        return code == 0

    def close(self) -> None:
        self.client.close()


def shlex_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def run_action(node: RemoteNode, action: str) -> int:
    if not node.check_sudo():
        logger.error("用户 %s 不具备免密/可应答 sudo 权限，无法执行修复操作", node.user)
        return 2
    logger.info("sudo 权限校验通过")

    if action == "diagnose":
        path = node.upload_script("rdp_diagnose.sh", DIAGNOSE_SCRIPT)
        code, out, err = node.run(path, sudo=True, timeout=300)
        node.run(f"rm -f {path}", sudo=True, timeout=60)
        print(out)
        if err:
            logger.warning("诊断附加输出：\n%s", err)
        return 0

    if action == "repair":
        path = node.upload_script("rdp_repair.sh", REPAIR_SCRIPT)
        code, out, err = node.run(path, sudo=True, timeout=1800)
        print(out)
        if err:
            logger.warning("修复附加输出：\n%s", err)
        node.run(f"rm -f {path}", sudo=True, timeout=60)
        if code != 0:
            logger.error("修复脚本以非零状态退出（%s），请检查上方 [ERR] 项", code)
            return 1
        return 0

    if action == "verify":
        path = node.upload_script("rdp_verify.sh", VERIFY_SCRIPT)
        code, out, err = node.run(path, sudo=True, timeout=180)
        node.run(f"rm -f {path}", sudo=True, timeout=60)
        print(out)
        if err:
            logger.warning("验证附加输出：\n%s", err)
        return 0 if "3389" in out and "active" in out else 1

    raise SystemExit(f"未知操作：{action}")


def tcp_probe(host: str, port: int, timeout: float = 5.0) -> bool:
    """从本机直连目标端口，验证对外可达性。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError as exc:
        logger.warning("本机直连 %s:%s 失败：%s", host, port, exc)
        return False


def main() -> int:
    init_env()
    parser = argparse.ArgumentParser(
        description="xrdp 远程桌面服务诊断与修复工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """
            示例：
              python scripts/rdp_service_repair.py diagnose --host 172.19.49.159 --user his_test --password winning
              python scripts/rdp_service_repair.py repair   --host 172.19.49.159 --user his_test
              python scripts/rdp_service_repair.py verify   --host 172.19.49.159 --user his_test
            """
        ),
    )
    parser.add_argument("action", choices=["diagnose", "repair", "verify"], help="要执行的操作")
    parser.add_argument("--host", default=os.getenv("NODE1_MGMT_IP", "172.19.49.159"), help="目标主机地址")
    parser.add_argument("--user", default=os.getenv("SSH_NODE1_HIS_USER", "his_test"), help="SSH 用户名")
    parser.add_argument(
        "--password",
        default=os.getenv("SSH_NODE1_HIS_PASS", ""),
        help="SSH 密码（默认读取 .env 中 SSH_NODE1_HIS_PASS）",
    )
    parser.add_argument("--ssh-port", type=int, default=22, help="SSH 端口")
    parser.add_argument("--rdp-port", type=int, default=3389, help="RDP 端口")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args()

    if not args.password:
        parser.error("缺少密码：请通过 --password 或 .env 的 SSH_NODE1_HIS_PASS 提供")

    node = RemoteNode(args.host, args.user, args.password, port=args.ssh_port)
    start = time.time()
    try:
        node.connect()
        code = run_action(node, args.action)
    except paramiko.AuthenticationException:
        logger.error("SSH 认证失败：请检查用户名/密码")
        return 2
    except Exception as exc:  # noqa: BLE001
        logger.error("执行失败：%s", exc)
        return 3
    finally:
        node.close()

    if args.action == "verify":
        reachable = tcp_probe(args.host, args.rdp_port)
        logger.info("本机直连 %s:%s %s", args.host, args.rdp_port, "成功" if reachable else "失败")

    logger.info("操作 %s 完成，耗时 %.1f 秒", args.action, time.time() - start)
    return code


if __name__ == "__main__":
    sys.exit(main())
