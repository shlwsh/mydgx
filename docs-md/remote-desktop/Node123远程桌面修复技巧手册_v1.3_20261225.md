# Node123 远程桌面修复技巧手册（残留会话 / 半死连接）

- 版本：v1.3
- 日期：2026-12-25
- 取代：`docs-md/archive/docs-md/remote-desktop/Node123远程桌面修复技巧手册_v1.2_20261216.md`
- 本次变更：补充 2026-12-25 同因复发实修摘要；明确 `verify_xrdp_real_login.py` 会清理当前用户全部图形进程，有活跃 RDP 连接时不要用它做验收。
- 适用主机：`cube-fe5e`（NODE123 / 别名 `node123`）；同类 xrdp+GNOME 节点可参照流程，账号与 IP 以 `.env` 为准。

> 凭证只从项目根目录 `.env` 读取（`SSH_NODE123_*` / `NODE123_RDP_*`），本文不写密码。临时输出放 `temp/`。

## 〇、标准修复流程（优先照此执行）

### 0.1 适用现象

满足任一条即可进入本流程：

- RDP 能连上登录窗，但登录后黑屏、立刻断开，或桌面卡住无响应
- `3389` 通、`xrdp` 为 `active`，客户端仍异常
- `ss` 上已有 `ESTAB` 的 RDP，但 RTT 很高、重传多（半死连接）
- 日志出现 `Session manager already running!` 或 `Window manager ... exited quickly`

### 0.2 只读诊断（先别杀进程）

在运维机（如 `cube-f22b`）执行：

```bash
# 1) 端口与远端巡检
.venv/bin/python scripts/rdp_connect.py --node node123 --check

# 2) SSH 进 node123 后（别名或 bot@管理IP / Tailscale）
loginctl list-sessions --no-legend
for sid in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
  echo "--- $sid"
  loginctl show-session "$sid" -p Id -p Name -p Type -p Display -p Service -p Leader -p Active -p State
done
systemctl is-active xrdp xrdp-sesman
systemctl --user is-active graphical-session.target gnome-remote-desktop.service 2>&1 || true
ss -tin state established '( sport = :3389 )' | head -40
ps -eo pid,ppid,user,etime,cmd | grep -E 'xrdp-sesman|Xorg :|gnome-session|gnome-shell|gnome-remote-desktop' | grep -v grep
grep -E '^\s*KillDisconnected\s*=' /etc/xrdp/sesman.ini
tail -n 40 /var/log/xrdp-sesman.log
```

判定要点：

| 信号 | 含义 |
|---|---|
| 存在 `Type=x11` 且 `Service=xrdp-sesman` 的旧会话 | 残留 / 可重连旧桌面；`gnome-shell` 仍在时 `rdp_session_reset.py` **可能扫不到** |
| `xrdp-sesman` 的 PPID=1 且与当前 `systemctl` MainPID 关系异常 | 服务重启后的孤儿会话链 |
| `ESTAB` 但 `rtt` 数秒、`retrans` 高 | 半死 TCP，客户端会卡住 |
| `gnome-remote-desktop` 为 `active` / RDP enabled | 与现行 xrdp 冲突风险，即使绑不上 3389 也要禁掉 |
| 管理网 ARP `FAILED`/`INCOMPLETE`、SSH 时通时断 | 先换 Tailscale `100.79.120.65`，通了再修 |

### 0.3 处置顺序（有写权限后再做）

```bash
# A. 终止所有 xrdp/X11 残留会话（不要 terminate SSH 会话）
for sid in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
  typ=$(loginctl show-session "$sid" -p Type --value)
  svc=$(loginctl show-session "$sid" -p Service --value)
  if [ "$typ" = x11 ] || [ "$svc" = xrdp-sesman ]; then
    sudo loginctl terminate-session "$sid" || true
  fi
done
sleep 2

# B. 兜底清理（仅确认无正常桌面需求后）
UID_BOT=$(id -u bot)   # 其他主机改成对应用户
sudo pkill -9 -u "$UID_BOT" -f 'gnome-session' 2>/dev/null || true
sudo pkill -9 -u "$UID_BOT" -x gnome-shell 2>/dev/null || true
sudo pkill -9 -u "$UID_BOT" -f 'Xorg :' 2>/dev/null || true
sudo pkill -9 -u "$UID_BOT" -f 'xrdp-chansrv' 2>/dev/null || true
for d in $(seq 10 30); do
  sudo rm -f "/tmp/.X${d}-lock" "/tmp/.X11-unix/X${d}"
done
sudo rm -rf /run/xrdp/sockdir/*
sudo mkdir -p /run/xrdp/sockdir
sudo chown -R xrdp:xrdp /run/xrdp

# C. 永久禁止用户级 GNOME RDP（现行只用 xrdp）
grdctl rdp disable 2>/dev/null || true
systemctl --user stop gnome-remote-desktop.service 2>/dev/null || true
systemctl --user disable gnome-remote-desktop.service 2>/dev/null || true
systemctl --user mask gnome-remote-desktop.service
systemctl --user daemon-reload

# D. 重启 xrdp（不要改 KillDisconnected）
sudo systemctl reset-failed xrdp xrdp-sesman
sudo systemctl restart xrdp-sesman
sleep 1
sudo systemctl restart xrdp
sleep 2
```

脚本等价入口（需能 sudo；**不要**用 `repair`）：

```bash
# 可选：清理指定用户桌面残留
.venv/bin/python scripts/rdp_service_repair.py reset-session \
  --host "$NODE123_MGMT_IP" --user "$SSH_NODE123_USER" \
  --password "$SSH_NODE123_PASS" --session-user bot --yes
```

### 0.4 验证门禁

> 注意：`verify_xrdp_real_login.py` 的远端脚本会在开始和结束时强制结束当前用户的 `gnome-session`、`gnome-shell` 和 `Xorg`，会中断正在使用的 RDP 桌面。只有确认无人连接时才能执行；若已有活跃的 `3389` 连接或用户刚重连，改用 `rdp_connect.py --check`、`loginctl`、`ss -tin` 和 `xrdp-sesman.log` 做只读验收，不要为验收打断用户。

全部满足再让用户重连：

```bash
systemctl is-active xrdp xrdp-sesman          # 均为 active
ss -tln | grep -E ':(3389|3350)\b'           # 3389 在听
loginctl list-sessions --no-legend           # 无 Type=x11 的 bot 会话
systemctl --user is-enabled gnome-remote-desktop.service  # masked
grep -E '^\s*KillDisconnected\s*=' /etc/xrdp/sesman.ini # 仍为 false

# 运维机
.venv/bin/python scripts/rdp_connect.py --node node123 --check
# 期望：3389 PASS；xrdp=active | sesman=active | listen=1 | sessions=

PYTHONIOENCODING=utf-8 .venv/bin/python scripts/verify_xrdp_real_login.py \
  --host "$NODE123_MGMT_IP" --user "$SSH_NODE123_USER" --password "$SSH_NODE123_PASS"
# 期望：gnome-shell 启动，XDG_CURRENT_DESKTOP=ubuntu:GNOME，XDG_SESSION_TYPE=x11
```

### 0.5 禁止事项

| 禁止 | 原因 |
|---|---|
| 只看 `3389` / `systemctl is-active xrdp` 就结案 | 残留会话与半死 TCP 时端口仍可能 PASS |
| 只跑 `rdp_session_reset.py` / `bun run rdp:reset` 当作唯一手段 | 旧 `gnome-shell` 仍存活时不会命中 |
| 跑 `rdp_service_repair.py repair` | 会把 `KillDisconnected` 改成 `true`，破坏现行断线重连策略 |
| 为清孤儿会话改 `sesman.ini` 的 `KillDisconnected=true` | 同上 |
| 与 xrdp 同时启用用户级 / 系统级 `gnome-remote-desktop` | 抢 3389、双栈混乱 |
| 管理网抖动时死等 | 改走 Tailscale；通了立刻做完 A–D |

### 0.6 2026-12-16 实修摘要

| 项目 | 结论 |
|---|---|
| 现场 | 旧会话 `c2`（`:10`，约 5 天）；`172.19.48.48` 半死 TCP；`gnome-remote-desktop` 曾被桌面再次拉起 |
| 处置 | 按 0.3 的 A→D；`KillDisconnected` 保持 `false` |
| 验证 | `rdp_connect.py --check` PASS；`verify_xrdp_real_login.py` 拉起 GNOME 成功 |
| 持久变更 | 仅 `mask` 用户级 `gnome-remote-desktop`；未改 xrdp 配置 |

### 0.7 2026-12-25 复发实修摘要

| 项目 | 结论 |
|---|---|
| 现场 | `3389` 可连，`xrdp` / `xrdp-sesman` 均为 `active`；存在 12-24 遗留的孤儿会话 `c2`（`:10`，leader 9779 PPID=1，旧 `gnome-shell` 仍存活），新 RDP 登录在 `:11` 上 0–1 秒内因窗口管理器退出而结束 |
| 只读诊断 | `rdp_connect.py --node node123 --check` 显示 `sessions=X10`；`loginctl` 有 `Type=x11 / Service=xrdp-sesman` 的旧会话，同时存在两个 `xrdp-sesman`（当前服务 MainPID 与 PPID=1 的旧会话 leader） |
| 处置 | 按 §0.3 A→D：终止 `c2` → 清理 bot 残留图形进程与 X 锁 → 重启 `xrdp-sesman`、`xrdp`；`KillDisconnected=false` 与 `gnome-remote-desktop masked` 保持不变 |
| 验证 | 机器于 18:53 重启后，18:54 用户经 `3389` 成功建立活跃会话 `c2`（`:10`）；`gnome-shell`、`Xorg`、`xrdp-chansrv` 进程齐全，`ss -tin` 显示 TCP 连接正常且无重传 |
| 提醒 | 用户可能在我们操作期间或重启后立即重连；此时不要运行会清理所有 bot 图形进程的 `verify_xrdp_real_login.py`，以实时 `ss`、`loginctl`、`xrdp-sesman.log` 为准 |

---

## 一、结论速览

| 项目 | 结论 |
|---|---|
| 直接原因 | 旧 X11 会话 `c2`（显示 `:10`）在 `xrdp-sesman` 重启后变成孤儿会话，旧 `gnome-session` 仍占用用户级图形会话 |
| 触发日志 | `gnome-session-binary: WARNING: Session manager already running!` |
| 处理方式 | 终止旧 logind 会话 → 清理残留 X11 进程与锁 → 重启 `xrdp-sesman`、`xrdp` |
| 当前状态（2026-12-16） | `xrdp` / `xrdp-sesman` 均为 `active`，`3389` 正常监听，无残留 X11 会话；用户级 `gnome-remote-desktop` 已 `mask` |
| 是否改持久配置 | 未改 xrdp / `KillDisconnected`；已 `mask` 用户级 `gnome-remote-desktop`；本机 `.env` 按需补齐 `NODE123_*` |
| 数据影响 | 旧会话中的窗口和未保存内容随会话终止而结束，新连接会重建桌面 |

> 本文不记录任何密码、Token 或私钥。操作时统一从项目根目录 `.env` 读取 `SSH_NODE123_PASS` / `NODE123_RDP_PASS`。

## 二、故障现象与根因

### 2.1 现象

- 客户端能建立到 `172.19.51.123:3389` 的连接，也能完成用户认证；
- 登录后看不到桌面，连接很快被服务端关闭；
- `xrdp`、`xrdp-sesman` 服务本身均为 `active`，`3389` 也在监听，因此容易被误判为客户端或网络问题。

本次故障发生前后的关键日志：

```text
xrdp-sesman[1511061]: [INFO ] ++ created session (access granted): username bot, display :11.0
xrdp-sesman[1512877]: [INFO ] Session started successfully for user bot on display 11
xrdp-sesman[1512879]: [WARN ] Window manager (pid 1512879, display 11) exited with non-zero exit code 1
xrdp-sesman[1512877]: [WARN ] Window manager (pid 1512879, display 11) exited quickly (0 secs)
gnome-session-binary[1512879]: WARNING: Session manager already running!
```

### 2.2 现场证据

排查时确认了两组会话：

```text
$ loginctl list-sessions --no-legend
4965 1000 bot - - active no -
  c2 1000 bot - - active no -

$ loginctl session-status c2
c2 - bot (1000)
  Since: Tue 2026-12-01 08:42:21 HKT; 3 days ago
  State: active
 Leader: 5447 (xrdp-sesman)
Display: :10
Service: xrdp-sesman
   Type: x11
```

旧会话的进程树和 cgroup：

```text
5447 root  3-01:03:00 /usr/sbin/xrdp-sesman
5449 bot   3-01:03:00 /usr/libexec/gnome-session-binary --session=ubuntu
5451 bot   3-01:03:00 /usr/lib/xorg/Xorg :10 -auth .Xauthority ...
5706 bot   3-01:02:59 /usr/bin/gnome-shell

/proc/5447/cgroup:
0::/user.slice/user-1000.slice/session-c2.scope
```

同时，用户级 systemd 中仍保留旧的图形会话单元：

```text
gnome-session-manager@ubuntu.service   active running  MainPID=5666
org.gnome.Shell@x11.service            active running  MainPID=5706
graphical-session.target               active
```

### 2.3 根因链

1. `xrdp-sesman` 的会话子进程由 PAM/logind 放入独立的 `session-*.scope`，不在 `xrdp-sesman.service` 的 cgroup 内。
2. 服务在 09:41 前后重启时，旧会话子进程（PID 5447）没有被一起杀掉，父进程变成 PID 1，成为孤儿。
3. 旧会话中的 `gnome-session`、`gnome-shell` 仍在运行，并且仍占着当前用户的 systemd 图形会话单元和 D-Bus 总线名。
4. 新 RDP 登录在 `:11` 上启动新的 `gnome-session` 时，它检测到同一用户的会话管理器已存在，直接以退出码 1 结束。
5. `xrdp-sesman` 把“窗口管理器退出”视为会话结束，随后关闭 X server 和 RDP 连接，表现为登录后立刻断开。

结论：这不是端口、证书或认证问题，而是**旧 X11 会话残留**导致新会话无法启动。

## 三、处置过程

### 3.1 确认旧会话

先只读确认，不直接杀进程：

```bash
loginctl list-sessions --no-legend
for sid in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
  echo "--- $sid"
  loginctl show-session "$sid" -p Id -p Name -p Type -p Class -p Display -p Service -p Leader -p Active
done

ps -eo pid,user,etime,cmd | grep -E 'xrdp-sesman|Xorg :|gnome-session|gnome-shell' | grep -v grep
systemctl --user is-active graphical-session.target gnome-session@ubuntu.target
```

判定要点：

- 存在 `Type=x11`、`Service=xrdp-sesman` 的历史会话；
- 会话 leader 的父进程是 1，说明原 `xrdp-sesman` 已退出；
- 当前 `xrdp-sesman.service` 的 MainPID 与该会话 leader 不是同一个进程；
- 新登录日志同时出现 `Session manager already running!`。

### 3.2 停止旧图形会话

先尝试停止用户级单元时会被 systemd 拒绝：

```text
Failed to stop gnome-session-manager@ubuntu.service: Operation refused,
unit gnome-session-manager@ubuntu.service may be requested by dependency only
```

这是单元策略（`RefuseManualStop=yes`）导致的，不是权限问题。实际有效的方式是终止对应的 logind 会话：

```bash
# 示例：本次旧会话 ID 为 c2，实际执行前请用上一步的输出替换
sudo loginctl terminate-session c2
```

随后检查残留进程和 X11 锁。只有在确认没有正常 RDP 用户会话时，才做兜底清理：

```bash
# 本次用户 UID 为 1000；其他主机请按 id bot 的结果替换
sudo pkill -9 -u 1000 -f 'gnome-session'  2>/dev/null || true
sudo pkill -9 -u 1000 -x gnome-shell      2>/dev/null || true
sudo pkill -9 -u 1000 -f 'Xorg :10'       2>/dev/null || true
sudo rm -f /tmp/.X10-lock /tmp/.X11-unix/X10
```

> `pkill -f` 匹配整条命令行，可能误伤执行命令的 shell 或同名进程。生产环境优先使用 `loginctl terminate-session`，兜底清理前先核对 PID。

### 3.3 重启 xrdp 服务

```bash
sudo systemctl reset-failed xrdp xrdp-sesman
sudo systemctl restart xrdp-sesman
sudo systemctl restart xrdp
sleep 2
systemctl is-active xrdp xrdp-sesman
ss -tlnp | grep -E ':(3389|3350)\b'
```

本次重启后 `xrdp-sesman` 与 `xrdp` 均恢复 `active`，`3389` 监听在 `0.0.0.0`，`3350` 监听在回环地址。

### 3.4 补齐本机 `.env` 运维变量

项目里的 `rdp_connect.py`、`rdp_session_reset.py` 等脚本按 `NODE123_*` / `SSH_NODE123_*` 读取 Node123 配置。本次修复前，本机 `.env` 只有 `XRDP_TARGET_*`，导致 `rdp_connect.py --node node123 --check` 的远端 SSH 巡检只尝试公钥认证并报 `Authentication failed`。

已在本地 `.env` 补充以下变量（值从 `.env` 读取，本文不记录）：

```dotenv
NODE123_MGMT_IP=...
NODE123_TAILSCALE_IP=...
SSH_NODE123_USER=...
SSH_NODE123_PASS=...
NODE123_RDP_USER=...
NODE123_RDP_PASS=...
```

补齐后，`rdp_connect.py --node node123 --check` 的 SSH 巡检恢复正常。

## 四、验证结果

### 4.1 服务与会话状态

```text
systemctl is-active xrdp xrdp-sesman   -> active / active
systemctl is-enabled xrdp xrdp-sesman  -> enabled / enabled
ss -tlnp | grep ':3389'                -> LISTEN 0.0.0.0:3389
loginctl list-sessions                 -> 仅剩 SSH 会话，无旧 X11 会话
systemctl --user is-active graphical-session.target gnome-session@ubuntu.target
                                      -> inactive / inactive
```

### 4.2 真实会话链路验证

使用项目脚本复刻 sesman 的会话创建流程（不使用 RDP 客户端，但走同一条 `startwm.sh → /etc/X11/Xsession → gnome-session` 链路）：

```bash
set -a; . ./.env; set +a
PYTHONIOENCODING=utf-8 .venv/bin/python scripts/verify_xrdp_real_login.py \
  --host "$NODE123_MGMT_IP" \
  --user "$SSH_NODE123_USER" \
  --password "$SSH_NODE123_PASS"
```

本次结果：

```text
✅ gnome-shell 已启动
gnome-shell 环境快照:
  DISPLAY=:20
  XDG_SESSION_TYPE=x11
  XDG_CURRENT_DESKTOP=ubuntu:GNOME
  DESKTOP_SESSION=ubuntu
✅ 无 XFCE 残留
```

说明新会话已经能够正常拉起 GNOME，不再出现 `Session manager already running!`。

### 4.3 连接脚本巡检

```bash
.venv/bin/python scripts/rdp_connect.py --node node123 --check
```

本次结果：

```text
[服务探测] 172.19.51.123:3389 -> [成功 PASS]
[远端巡检] xrdp=active | sesman=active | listen=1 | sessions=
```

其中 `sessions=` 表示当前没有残留的 X11 会话，下一次 RDP 登录会新建桌面。

> 补充：本次未在 Windows 侧自动打开并保留 `mstsc` 窗口做目视验收，服务端会话链路和 RDP 协议探测均已通过。客户端重连后如仍有异常，再按第六节排查。

## 五、可复用经验

1. **不要只看端口和服务状态**：`systemctl is-active xrdp` 为 `active`、`3389` 在监听，不代表桌面会话能启动。必须同时看 `loginctl list-sessions`、`systemctl --user is-active graphical-session.target` 和 xrdp 日志。
2. **`Session manager already running!` 优先查旧会话**：这通常不是新会话配置错误，而是同一用户的旧 `gnome-session` 还在。
3. **xrdp 会话子进程可能脱离服务 cgroup**：`xrdp-sesman` 重启后，旧会话可能留在 `session-*.scope` 中，父进程变成 1。`systemctl restart xrdp-sesman` 不一定能清掉它。
4. **`systemctl --user stop` 可能被拒绝**：GNOME 的 `gnome-session-manager@ubuntu.service`、`org.gnome.Shell@x11.service` 配置了 `RefuseManualStop`，直接停会被拒绝；用 `loginctl terminate-session` 终止对应会话更可靠。
5. **`rdp_session_reset.py` 的检测边界**：当前脚本只把“有 X11 socket 但没有 `gnome-shell`”判为僵死会话。本次旧会话的 `gnome-shell` 仍存活，所以 `bun run rdp:reset` 不会命中。后续如要自动化，应增加“孤儿 `xrdp-sesman` 会话”检测。
6. **Windows 控制台跑验证脚本要设 UTF-8**：`verify_xrdp_real_login.py` 会输出 `✅`，在 GBK 控制台直接运行可能报 `UnicodeEncodeError`。执行前设置 `PYTHONIOENCODING=utf-8`。
7. **不要为了清理孤儿会话改 `KillDisconnected`**：`sesman.ini` 中 `KillDisconnected=false` 是现行的断线重连策略，关闭客户端后桌面会保留，下次可接回。改成 `true` 会解决残留问题，但会牺牲重连能力，并可能让正常断线变成桌面被杀。因此不要对本机跑 `rdp_service_repair.py repair`（它会改成 `true`）。
8. **半死 RDP TCP 也要清会话**：`ss` 显示 `ESTAB` 但 RTT 数秒、大量重传时，客户端会卡住；清旧会话并重启 `xrdp` 比只杀客户端进程更有效。
9. **用户级 `gnome-remote-desktop` 必须禁掉**：现行方案只用 `xrdp`。GNOME RDP 即使 `Address already in use` 绑不上 `3389`，仍可能被图形会话再次拉起；应 `grdctl rdp disable` 后 `systemctl --user mask gnome-remote-desktop.service`。

## 六、后续排查入口

如果重连后仍异常，按顺序检查：

```bash
# 1. 是否还有旧 X11 会话
loginctl list-sessions --no-legend
for sid in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
  loginctl show-session "$sid" -p Id -p Type -p Display -p Service -p Leader -p Active
done

# 2. 是否还有旧图形单元
systemctl --user is-active graphical-session.target gnome-session@ubuntu.target

# 3. 最近的会话失败原因
journalctl -u xrdp -u xrdp-sesman --since 'today' --no-pager | tail -n 80
grep -n 'Session manager already running' /var/log/xrdp-sesman.log 2>/dev/null || true
tail -n 80 ~/.xsession-errors 2>/dev/null
```

处理原则：先清旧会话，再重启 xrdp；不要先重装 xrdp 或改客户端编码参数。

## 七、变更与回滚

| 项目 | 变更 | 说明 |
|---|---|---|
| 旧 X11 会话 `c2` / 显示 `:10` | 已终止 | 旧桌面中的进程随会话结束，无法恢复 |
| `/tmp/.X10-lock`、`/tmp/.X11-unix/X10` | 已清理 | 由旧会话遗留，重启后按需重建 |
| `xrdp` / `xrdp-sesman` | 已重启 | 仍为 `enabled`，开机自启未变 |
| 本机 `.env` | 按需补齐 `NODE123_*` / `SSH_NODE123_*` | 仅本地配置，已被 `.gitignore` 排除 |
| xrdp 配置文件 | 未改 | 未修改 `sesman.ini`、`xrdp.ini`、`startwm.sh`；`KillDisconnected` 仍为 `false` |
| 用户级 `gnome-remote-desktop` | 已 `mask`（2026-12-16） | 需要恢复时：`systemctl --user unmask gnome-remote-desktop.service`（不要与 xrdp 同时开 RDP） |

旧桌面进程状态不可恢复。若误 `mask` 了 GNOME RDP 且确实还要用它，先停 `xrdp` 再 `unmask`，避免双栈抢 `3389`。

## 八、关联文档

- `docs-md/remote-desktop/工作站远程桌面连接与运维使用手册_v4.4_20261217.md`：现行 RDP 架构、三通道、巡检与日常排障（§4.2 / §6 已链到本手册）
- `docs-md/archive/docs/故障处理记录_20260904_工作站远程桌面GNOME服务重启.md`：旧节点用户级 GNOME RDP 历史记录，勿与现行 xrdp 方案混用
- `scripts/rdp_service_repair.py`：xrdp 诊断、修复、验证
- `scripts/rdp_session_reset.py`：残留会话巡检与重置（注意第五节的检测边界）
- `scripts/verify_xrdp_real_login.py`：复刻 sesman 会话创建链路的验证工具
- `scripts/rdp_connect.py`：多通道 RDP 连接与巡检入口
