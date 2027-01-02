# 故障处理记录：cube-fe5e 无线频繁漫游导致断网 / RDP 断线，并修复 Clash fake-ip 段冲突

- 主机：`cube-fe5e`（Node123，`172.19.51.123` / Tailscale `100.79.120.65`）
- 日期：2026-12-17
- 现象：本机网络时断时续，远程桌面（xrdp）频繁卡顿/断线重连；IPv4 直连外网站点失败
- 结论：两个独立问题叠加——
  1. `WN-Office` 无线被 NetworkManager 的激进 `bgscan` 与 AP 的 802.11v BTM 驱动反复切 AP，每次漫游都重启 DHCP，打断 RDP TCP；
  2. 本机 Clash `fake-ip-range` 仍是 `198.18.0.1/16`，与云枢占用的 `198.18/16` 及本机 `br-c0ec086ac0fc`（`198.18.0.0/24`，linkdown）冲突，IPv4 fake-ip 解析结果不可达。

> 本文不写口令、Token。`.env`、netplan 无线凭据、云枢身份信息均不抄录。

## 一、问题 1：无线频繁漫游导致网络与 RDP 周期性中断

### 1.1 现场证据

- `wlP9s9` 连接 `WN-Office`，信号约 `-70 dBm`，当前 BSSID `88:c2:27:0d:84:80`（5GHz，ch60），周边同一 SSID 有 17 个 BSSID，信号多在 `-66 ~ -80 dBm`。
- 近 24 小时统计（`scripts/fix_wifi_roam.py check`）：
  - 内核 `disconnect from AP`：**367 次**
  - wpa `CTRL-EVENT-CONNECTED`：**631 次**
  - AP 下发 `WNM: Disassociation Imminent`：**155 次**
- `journalctl -u NetworkManager` 显示每次切 AP 都触发 `ip:dhcp4: restarting` → `state changed no lease` → 重新获取 `172.19.51.123` 租约。
- `wpa_supplicant` 日志呈规律性切换：
  - 每 5 分钟收到 `WNM: Disassociation Imminent - Disassociation Timer 0` / `Preferred List Available`，随后 `SME: Trying to authenticate with ...` 切到另一个 BSSID；
  - 弱信号下约每 30～34 秒就重新认证一次（`BGSCAN: 30s` 周期），例如 06:38:24 → 06:38:57 → 06:39:14 → 06:39:47 连续在不同 BSSID 间跳动。
- `wpa_cli get_network 0 bgscan` 为 `"simple:30:-65:300"`，`wpa_cli get disable_btm` 为 `0`：
  - `NetworkManager 1.46` 对多 BSSID 的 `WN-Office` 连接下发激进 `bgscan`，信号低于 `-65 dBm` 时每 30 秒扫描并漫游；
  - `disable_btm=0` 时 `wpa_supplicant` 会响应 AP 的 802.11v BSS Transition Management（BTM）请求主动切 AP。
- `xrdp` 服务端本身正常：
  - `xrdp` / `xrdp-sesman` 均 `active`、`enabled`，`NRestarts=0`，`3389` 在监听；
  - `KillDisconnected=false`，`xrdp.ini` 的 `tcp_nodelay=true`、`tcp_keepalive=true`、`max_bpp=24`；
  - 客户端 `172.19.48.48`（SHL-WORK）在 `07:34:29` 自动重连成功，`sesman` 记录 `reconnected session`。
  - `xrdp.log` 的 `SSL_write: I/O error` / `DisconnectProviderUltimatum failed` 与网络中断时间对应，不是 xrdp 进程崩溃。
- 期间同网段 `ping 172.19.51.254` 与 `ping 172.19.48.48` 在稳定期均为 0% 丢包；说明不是网关或对端主机长期不可达，而是本机无线周期性离网。

### 1.2 根因链

```text
WN-Office 多 BSSID + 本机信号 -70 dBm
  ├─ NM 下发 bgscan=simple:30:-65:300 → 每 30s 扫描并切到略好的 AP
  └─ AP 下发 BTM Disassociation Imminent → wpa disable_btm=0 配合切 AP
        ↓
每次切换：SME 重新认证 + WPA 密钥协商 + NM 重启 DHCP
        ↓
秒级断网/路由与 ARP 更新 → RDP TCP 卡顿、重传、超时断开重连
```

### 1.3 处置：持久化稳定无线

新增脚本 `scripts/fix_wifi_roam.py`（Python，支持 `check` / `apply` / `rollback`，需 `sudo`）：

```bash
# 1) 只读诊断
sudo .venv/bin/python scripts/fix_wifi_roam.py check

# 2) 安装持久化钩子并立即生效
sudo .venv/bin/python scripts/fix_wifi_roam.py apply

# 3) 验证
sudo .venv/bin/python scripts/fix_wifi_roam.py check
```

`apply` 做两件事：

1. 写入 `/etc/NetworkManager/dispatcher.d/50-wifi-stabilize`（root:root 0755，Python 钩子）。每次 `wlP9s9` 的 `up` / `dhcp4-change` / `reapply` 事件时自动执行：
   - `wpa_cli -i wlP9s9 set disable_btm 1`：忽略 AP 的 BTM 漫游驱动；
   - `wpa_cli -i wlP9s9 set_network <当前网络id> bgscan '"simple:30:-85:86400"'`：信号低于 `-85 dBm` 才用 30 秒短扫描，否则 24 小时长周期，避免弱信号下 30 秒一次切 AP。
2. 立即调用一次钩子让当前连接生效，并把钩子运行日志写到 `/var/log/wifi-stabilize.log`。

手动验证命令：

```bash
iw dev wlP9s9 link | head -8
sudo wpa_cli -i wlP9s9 get disable_btm             # 期望 1
sudo wpa_cli -i wlP9s9 get_network 0 bgscan        # 期望 "simple:30:-85:86400"
journalctl -u wpa_supplicant --since '2026-12-17 07:40' --no-pager | grep -E 'SME:|WNM|CONNECTED'
```

> 坑位：`wpa_cli set_network 0 bgscan simple:30:-85:86400` 不带引号会被 wpa_supplicant 拒绝并报
> `Line 0: failed to parse bgscan`；必须把**带双引号的字符串**作为参数传入（脚本与钩子已处理）。
> `disable_btm` 是 wpa 全局运行变量，可通过 `wpa_cli set disable_btm 1` 立即设置；重启后由 dispatcher 钩子再次下发。

### 1.4 验证结果

`2026-12-17 07:40:17` 安装钩子后：

- `disable_btm=1`，`network[0].bgscan="simple:30:-85:86400"`；
- 钩子安装后内核切 AP 次数为 **0**，wpa 重新认证次数为 **0**，BSSID 稳定在 `88:c2:27:0d:84:80`；
- 当前 RDP 会话保持 `ESTAB`（`172.19.48.48:59447 ↔ 172.19.51.123:3389`），无新增断线；
- `sudo .venv/bin/python scripts/fix_wifi_roam.py check` 输出 `PASS`。

回滚：

```bash
sudo .venv/bin/python scripts/fix_wifi_roam.py rollback
```

## 二、问题 2：Clash fake-ip 段与云枢 / Docker 网桥冲突

### 2.1 现场证据

- Clash Verge Rev 运行态配置 `/var/lib/clash-verge-service/users/1000/runtime/config.yaml` 中：
  - `fake-ip-range: 198.18.0.1/16`（仍是默认值）
  - `fake-ip-range6: 2001:2::0/64`
- 本机同时运行云枢（`yunshu-daemon` 的 `tun0` 使用 `198.18/16` 语义），且 Docker 留有 linkdown 网桥 `br-c0ec086ac0fc: 198.18.0.0/24`。
- 解析与直连实测：
  - `dig @223.5.5.5 www.baidu.com` 返回 `198.18.0.127`；
  - `ip route get 198.18.0.127` 命中 `dev br-c0ec086ac0fc ... linkdown`；
  - `curl -4 --noproxy '*' https://www.baidu.com` 3 秒后 `Couldn't connect to server`；
  - IPv6 `curl -6` 走 `2001:2::7d`（Clash Meta）可通，代理 `curl` 也正常，容易误判为“网络没问题”。
- 该问题与 `docs-md/workstation/故障处理记录_20261208_cube-f22b_Chrome外网访问失败_云枢DNS与Clash冲突_v1.1_20261222.md` 同源：Clash fake-ip 应避开云枢占用的 `198.18/16`、`198.19/16`。

### 2.2 处置

当前 profile 在 `profiles.yaml` 中为 `R5ZVBHZARFcJ`（Kitty Network），其 merge 增强项为 `mcDRUveJkZLa`。修改两处并保持运行态同步：

```bash
D="$HOME/.local/share/io.github.clash-verge-rev.clash-verge-rev"

# 1) 当前 profile 的 merge 覆盖项（订阅更新不会被冲掉）
cp "$D/profiles/mcDRUveJkZLa.yaml" "$D/profiles/mcDRUveJkZLa.yaml.bak.20261217"
cat >> "$D/profiles/mcDRUveJkZLa.yaml" <<'EOF'

dns:
  fake-ip-range: 198.20.0.0/16
EOF

# 2) 运行态配置 + 备份 + 重启核心（clash-verge-service 会自动拉起）
sudo cp /var/lib/clash-verge-service/users/1000/runtime/config.yaml /root/clash-runtime-config.bak.20261217
sudo sed -i 's#^  fake-ip-range: 198\.18\.0\.1/16#  fake-ip-range: 198.20.0.0/16#' \
  /var/lib/clash-verge-service/users/1000/runtime/config.yaml
sudo pkill -x verge-mihomo
sudo resolvectl flush-caches
```

验证：

```bash
ip rule | grep 198.20                          # 9000: from all to 198.20.0.0/30 lookup 2022
ip route show table 2022                       # default via 198.20.0.1 dev Meta
ip -br addr show Meta                          # 198.20.0.0/30
dig +short @223.5.5.5 www.baidu.com            # 198.20.0.8（新 fake-ip 段）
getent ahostsv4 www.baidu.com                  # 198.20.0.8
curl -4 --noproxy '*' -o /dev/null -w '%{http_code}\n' https://www.baidu.com   # 200
curl -4 --noproxy '*' -o /dev/null -w '%{http_code}\n' https://www.google.com  # 200
```

处置后实测：

| 检查项 | 结果 |
|---|---|
| `ip rule` / 路由表 2022 | `to 198.20.0.0/30 lookup 2022`，`default via 198.20.0.1 dev Meta` |
| `dig @223.5.5.5 www.baidu.com` | `198.20.0.8` |
| `getent ahostsv4 www.baidu.com` | `198.20.0.8` |
| `curl -4 --noproxy '*' https://www.baidu.com` | `200`（0.10s） |
| `curl -4 --noproxy '*' https://www.google.com` | `200` |
| Clash 核心 | `verge-mihomo` 由 `clash-verge-service` 自动重启成功 |

### 2.3 回滚

```bash
D="$HOME/.local/share/io.github.clash-verge-rev.clash-verge-rev"
cp "$D/profiles/mcDRUveJkZLa.yaml.bak.20261217" "$D/profiles/mcDRUveJkZLa.yaml"
sudo cp /root/clash-runtime-config.bak.20261217 /var/lib/clash-verge-service/users/1000/runtime/config.yaml
sudo pkill -x verge-mihomo
sudo resolvectl flush-caches
```

### 2.4 附带现象：无线连接图标出现问号

**结论**：不是无线硬件/驱动或“没网”，而是 Clash fake-ip 冲突导致 NetworkManager 连通性检查失败后留下的全局 `LIMITED` 状态；修复 fake-ip 后重新触发一次连通性检查即恢复，GNOME 顶部 Wi-Fi 图标已从问号恢复为正常信号格。

**GNOME 判定逻辑（已从 `/usr/lib/gnome-shell/libshell-14.so` 的 `network.js` 核对）**：

- 无线设备项 `icon_name` 在已连接时调用 `_canReachInternet()`；
- `_canReachInternet()` 判断 `this._client.connectivity === NM.ConnectivityState.FULL`；
- 非 `FULL` 时返回 `network-wireless-no-route-symbolic`（带问号的无线图标），即“连上了 Wi-Fi 但无法访问互联网/无有效路由”的提示；
- 它监听 NM 的 `notify::connectivity` 信号，状态恢复 `FULL` 后图标会自动刷新，无需重启 `gnome-shell`。

**现场证据**：

```bash
$ nmcli -f STATE,CONNECTIVITY general status
STATE      CONNECTIVITY
connected (site only)  limited      # 修复前
# 修复后：
STATE      CONNECTIVITY
connected  full
$ busctl get-property org.freedesktop.NetworkManager /org/freedesktop/NetworkManager \
    org.freedesktop.NetworkManager Connectivity
u 3    # 修复前 LIMITED
u 4    # 修复后 FULL
```

- NM 使用的检测地址来自 `/usr/lib/NetworkManager/conf.d/20-connectivity-ubuntu.conf`：
  `uri=http://connectivity-check.ubuntu.com./`（注意主机名末尾的点）。
- 修复前该域名被 Clash 解析成 `198.18.0.x` fake-ip，路由命中 linkdown 的 Docker 网桥，检查失败；
  `21:52:30` NM 从 `CONNECTED_GLOBAL` 降级为 `CONNECTED_SITE`（`journalctl -u NetworkManager`），随后一直停留在 `LIMITED`。
- 修复 fake-ip 后手工执行一次检查：

  ```bash
  nmcli networking connectivity check
  # 输出 full；NM 日志出现：
  # manager: NetworkManager state is now CONNECTED_GLOBAL
  ```

  `2026-12-17 08:38:11` 恢复 `CONNECTED_GLOBAL`；截图核对顶部栏 Wi-Fi 图标已为正常满格信号图标。
- 额外核对：NM 调试日志（`CONCHECK` 域）显示 `Meta`（Clash TUN）的 IPv4/IPv6 检查为
  `FULL; status header found`；而 `wlP9s9` 等物理/桥接设备因 NM 用 `SO_BINDDEVICE` 逐设备直连检测返回
  `LIMITED; check failed: (7) Couldn't connect to server`，所以 `nmcli -t -f GENERAL.IP4-CONNECTIVITY dev show wlP9s9`
  可能仍显示 `3 (limited)`。这是 TUN 代理环境的正常现象，**全局 `Connectivity` 为 `full` 时 GNOME 图标正常**，不影响实际联网。

**2026-12-22 复发与持久化自愈**：

- 现象：本机运行 5 天未重启，12 月 22 日早顶部无线图标再次变为问号；`nmcli -f STATE,CONNECTIVITY general status` 为 `connected (site only) / limited`，`Connectivity` 为 `u 3`；但 Clash 配置仍为 `fake-ip-range: 198.20.0.0/16`，`curl` 探测返回 `204`。
- 根因：Clash 核心/运行时重载导致 `Meta` TUN 设备重建（接口 `fe80` 地址变化、Clash 服务日志 `Staged a runtime generation`）；NetworkManager 将新 `Meta` 设备视为 `UNKNOWN`。本机环境下 `wlP9s9` 经 `SO_BINDDEVICE` 的逐设备直连探测始终为 `LIMITED`（公司网直连 HTTP 超时），全局 `Connectivity` 依赖非托管 `Meta` 的探测结果，而 NM 不会因 `Meta` 重建自动刷新，于是全局停在 `LIMITED`，GNOME 显示问号。
- 临时恢复：执行一次 `nmcli networking connectivity check`，Debug 日志确认 `Meta` IPv4/IPv6 均为 `FULL; status header found`，全局回到 `full`，图标立即恢复（已截图核对）。
- 持久修复：新增 `scripts/fix_nm_connectivity_icon.py`，安装 60 秒周期的 `nm-connectivity-guard.timer`，仅在全局 `Connectivity != full` 时执行一次 `nmcli networking connectivity check`，让 `Meta` 重建/代理重启后的图标问号在一分钟内自愈。

```bash
# 安装自愈守卫并立即重检（当前已安装）
sudo .venv/bin/python scripts/fix_nm_connectivity_icon.py apply
.venv/bin/python scripts/fix_nm_connectivity_icon.py check   # 期望 PASS

# 手动排查/回滚
nmcli -f STATE,CONNECTIVITY general status
busctl get-property org.freedesktop.NetworkManager /org/freedesktop/NetworkManager \
  org.freedesktop.NetworkManager Connectivity        # 期望 u 4
curl -sS -m 5 -o /dev/null -w '%{http_code}\n' http://connectivity-check.ubuntu.com./  # 期望 204
nmcli networking connectivity check                 # 修好网络后强制重检
sudo .venv/bin/python scripts/fix_nm_connectivity_icon.py rollback
```

> 排查坑位：临时开启 NM 调试日志 `nmcli general logging level DEBUG domains CONCHECK` 后，恢复要执行
> `sudo nmcli general logging level INFO domains ALL`；若仍写 `domains CONCHECK`，NM 只保留 CONCHECK 域日志，
> 其他状态变更日志会被抑制，后续难以追溯。
>
> 若 `nmcli networking connectivity check` 仍报 `limited`，先按 §二 检查 `fake-ip-range`、`ip rule` 与
> `ip route show table 2022`，再检查 `curl` 的 204 响应；不要通过关闭 NetworkManager 连通性检查来“消除问号”。

**2026-12-24 再次复发与根治（profile 切换导致 fake-ip 修复失效）**：

- 现象：顶部无线图标再次变问号，同时 IPv4 直连站点超时；`getent ahostsv4 www.baidu.com` 又返回 `198.18.0.x`，`ip route get` 命中 linkdown 的 `br-c0ec086ac0fc`。
- 根因：Clash Verge 当前 profile 已切换为 `REYDvia2MyST`（`ClashR` 订阅），而 12-17 的 fake-ip 修复只写在该 profile 专属的 `option.merge`（`mcDRUveJkZLa.yaml`，属于 `R5ZVBHZARFcJ`）；当前 profile 的 merge `mS85qGaLPWsJ.yaml` 为空，于是 `fake-ip-range` 回退为订阅默认的 `198.18.0.1/16`。另外订阅的 `自动选择` url-test 健康检查 `interval: 86400`、`tolerance: 300`，出口节点失效后最长要等 24 小时才重测，导致偶发 `git` TLS 握手失败。
- 根治：把约束放到**全局增强项**，不再依赖某个 profile 的专属 merge：
  - `profiles/Merge.yaml` 增加 `dns.fake-ip-range: 198.20.0.0/16`（全局 Merge，对当前及以后所有 profile 生效）；
  - 当前 profile 的 `option.merge`（`mS85qGaLPWsJ.yaml`）同步增加同值；
  - `profiles/Script.js` 全局兜底强制 `config.dns["fake-ip-range"] = "198.20.0.0/16"`，并把 `url-test` / `fallback` 组的 `interval` 收紧到 `300`、`url-test` 的 `tolerance` 收紧到 `100`（死节点最多 5 分钟被摘除，避免长时间卡在失效节点）。
- 生效方式：重启 Clash Verge 应用（`clash-verge` 会按 Merge + Script 重新生成 `clash-verge.yaml` 并拉起核心）；本次重启后核对：
  - `tun.inet4-address = 198.20.0.0/30`，`ip rule` / 路由表 2022 指向 `198.20.0.0/30`；
  - `getent ahostsv4 www.baidu.com = 198.20.0.7`，`curl -4 --noproxy '*' https://www.baidu.com` 与 `https://www.google.com` 均返回 200；
  - `git ls-remote origin HEAD` 连续成功，`自动选择` 组保留选中；
  - TUN 重建后全局 `Connectivity` 短暂为 `limited`，执行 `nmcli networking connectivity check` 或等待 `nm-connectivity-guard.timer` 一分钟内恢复 `full`。
- 关键教训：**改 fake-ip 不要只改单个 profile 的 merge**；必须落到全局 `Merge.yaml` + 全局 `Script.js` 兜底，并在切换 profile 后核对 `clash-verge.yaml` 的 `fake-ip-range`。备份文件后缀 `.bak.20261224` 可在 `~/.local/share/io.github.clash-verge-rev.clash-verge-rev/profiles/` 找到。

## 三、可复用经验

1. **RDP 经常断线先查本机无线是否在切 AP**：不要只看 `xrdp` 服务 active 或端口连通；看内核 `disconnect from AP`、`journalctl -u wpa_supplicant` 的 `SME: Trying to authenticate` / `WNM: Disassociation Imminent`、`wpa_cli get_network 0 bgscan` 与 `get disable_btm`。
2. **NetworkManager 的 `bgscan=simple:30:-65:300` 在弱信号多 AP 环境会放大问题**：当信号长期低于 -65 dBm 时每 30 秒扫描切 AP，每次切换都会重启 DHCP；用 dispatcher 钩子把 `bgscan` 调到 `simple:30:-85:86400` 并关闭 BTM 可稳定驻留一个 AP。
3. **`wpa_cli set_network ... bgscan` 的值需要带双引号**；`set disable_btm 1` 是运行期全局设置，重启后靠 dispatcher 钩子重新下发。
4. **RDP 断线不一定在 xrdp 侧**：先确认 xrdp/sesman 稳定、`KillDisconnected=false`、`tcp_keepalive=true`，再用 `ss -tin '( sport = :3389 )'` 看 RDP TCP 重传/RTO 与无线事件时间是否对应。
5. **Clash fake-ip 与云枢/Docker 冲突时不要改 `/etc/resolv.conf`**：云枢会覆盖；把当前 profile 的 merge 增强项与运行态 `fake-ip-range` 一起改到 `198.20.0.0/16`，重启 `verge-mihomo` 后验证 `ip rule`、`getent` 与 IPv4 直连。
6. **Clash Verge 的 merge 增强项是 `profiles.yaml` 中 profile 的 `option.merge` 指向的独立文件**，不要直接改订阅正文（更新会被覆盖）。

## 四、本次修复经验总结与复现步骤

### 4.1 现象与根因对照

| 本次现象 | 根因 | 处置 |
|---|---|---|
| RDP 频繁卡顿 / 断线重连 | 无线频繁切 AP：NM `bgscan="simple:30:-65:300"` + AP 802.11v BTM（`disable_btm=0`），每次切 AP 重启 DHCP | `scripts/fix_wifi_roam.py apply`（dispatcher 钩子持久化 `disable_btm=1`、`bgscan="simple:30:-85:86400"`） |
| 本机网络时断时续 | 同上 | 同上 |
| IPv4 直连外网站点失败 | Clash `fake-ip-range: 198.18.0.1/16` 与云枢 `198.18/16` 及 linkdown Docker 网桥冲突，fake-ip 不可达 | 当前 profile 的 merge 增强项 + 运行态改为 `198.20.0.0/16`，重启 `verge-mihomo`，清 DNS 缓存 |
| 顶部无线图标显示问号 | Clash fake-ip 冲突或 Meta TUN 重建使 NM 全局 Connectivity 停在 `limited`；GNOME 显示 `network-wireless-no-route-symbolic` | 修复 fake-ip 后 `nmcli networking connectivity check` 回到 `full`；用 `scripts/fix_nm_connectivity_icon.py apply` 安装 60s 自愈 timer 防复发 |

> 一句话总结：**三项症状、两个底层根因**（无线漫游、Clash fake-ip 冲突），问号是 fake-ip 冲突/TUN 重建的下游表现；xrdp 服务端本身正常，未改任何 xrdp 配置。

### 4.2 标准修复顺序（先只读、后处置、再验收）

```bash
# 1) 只读定位：xrdp 服务端是否健康
systemctl is-active xrdp xrdp-sesman
ss -tln | grep -E ':(3389|3350)\b'
grep -E '^\s*KillDisconnected\s*=' /etc/xrdp/sesman.ini
ss -tin state established '( sport = :3389 )' | head -5

# 2) 无线漫游查找与止血
sudo .venv/bin/python scripts/fix_wifi_roam.py check      # 看 24h 切 AP 次数、bgscan、disable_btm
sudo .venv/bin/python scripts/fix_wifi_roam.py apply      # 安装 dispatcher 钩子并立即生效
sudo .venv/bin/python scripts/fix_wifi_roam.py check      # 期望 PASS，切 AP 次数在阈值内（约每天 <=2 次正常重认证）

# 3) 核对并修复 Clash fake-ip 冲突
nmcli -f STATE,CONNECTIVITY general status
dig +short @223.5.5.5 www.baidu.com                      # 期望 198.20.x.x，而不是 198.18.x.x
ip rule | grep 198.20
ip route show table 2022                                 # 期望 default via 198.20.0.1 dev Meta
curl -4 --noproxy '*' -sS -m 5 -o /dev/null -w '%{http_code}\n' https://www.baidu.com   # 期望 200

# 4) 刷新 NetworkManager 连通性状态（消除图标问号）
curl -sS -m 5 -o /dev/null -w '%{http_code}\n' http://connectivity-check.ubuntu.com./   # 期望 204
nmcli networking connectivity check                      # 期望 full
nmcli -f STATE,CONNECTIVITY general status               # 期望 connected / full

# 5) 安装 60s 连通性自愈守卫，避免 Clash TUN 重建后图标再次问号
sudo .venv/bin/python scripts/fix_nm_connectivity_icon.py apply
.venv/bin/python scripts/fix_nm_connectivity_icon.py check   # 期望 PASS
```

### 4.3 验收门禁

- `fix_wifi_roam.py check` 返回 `PASS`，`iw dev wlP9s9 link` 的 BSSID 不再跳变；
- `wpa_cli get disable_btm` 为 `1`，`get_network 0 bgscan` 为 `"simple:30:-85:86400"`；
- RDP 会话保持 `ESTAB`，修复后 `ss -tin` 不再出现新的重传增长，`/var/log/xrdp.log` 无新的断线错误；
- `dig` / `getent ahostsv4` 返回 `198.20.x.x`，`curl -4 --noproxy '*'` 国内外站点均能返回 200；
- `nmcli -f STATE,CONNECTIVITY general status` 为 `connected / full`；顶部栏无线图标为正常信号格；
- `fix_nm_connectivity_icon.py check` 返回 `PASS`，`nm-connectivity-guard.timer` 为 `active/enabled`（60 秒周期仅在非 full 时重检）；
- 重启后无需手工操作：dispatcher 钩子随 `wlP9s9` 的 `up` 事件自动下发无线参数；
- Clash 重启/TUN 重建后若图标短暂变问号，守卫 timer 一分钟内自动重检恢复；仍异常则先确认 `fake-ip` 与 `ip rule`，再手动 `nmcli networking connectivity check`。

### 4.4 迁移到其他节点时的注意点

- 脚本默认网卡 `wlP9s9`，可用 `--iface` 覆盖；dispatcher 钩子路径为 `/etc/NetworkManager/dispatcher.d/50-wifi-stabilize`。
- Clash Verge 的当前 profile 与 merge 增强项 UID 各节点可能不同：先读 `profiles.yaml` 的 `current` 与对应 `option.merge`，不要照抄 `mcDRUveJkZLa`。
- 不要直接改订阅正文；不要把 fake-ip 改回 `198.18/16`；不要手改 `/etc/resolv.conf`；不要为了消除问号关闭 NM 连通性检查。
- 问号自愈守卫文件：`/usr/local/bin/nm-connectivity-guard.py`、`/etc/systemd/system/nm-connectivity-guard.service`、`/etc/systemd/system/nm-connectivity-guard.timer`；由 `scripts/fix_nm_connectivity_icon.py apply/rollback` 管理。
- RDP 断线问题仍遵循 `Node123远程桌面修复技巧手册_v1.3_20261225.md`：不得跑会改 `KillDisconnected` 的 `rdp_service_repair.py repair`；不要与本机 `xrdp` 同时启用 `gnome-remote-desktop`。

## 五、相关文档

- `docs-md/remote-desktop/工作站远程桌面连接与运维使用手册_v4.4_20261217.md`（§4.8、§6 故障速查）
- `docs-md/remote-desktop/Node123远程桌面修复技巧手册_v1.3_20261225.md`
- `docs-md/workstation/故障处理记录_20261208_cube-f22b_Chrome外网访问失败_云枢DNS与Clash冲突_v1.1_20261222.md`
- `scripts/fix_wifi_roam.py`、`scripts/fix_nm_connectivity_icon.py`、`scripts/脚本说明.md`
