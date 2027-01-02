# 云枢 DNS 冲突处理记录（Chrome 外网访问失败 / 云枢主界面空白）

- 版本：v1.1
- 日期：2026-12-22
- 取代：`docs-md/archive/docs-md/workstation/故障处理记录_20261208_cube-f22b_Chrome外网访问失败_云枢DNS与Clash冲突.md`
- 本次变更：保留 2026-12-08 云枢 DNS 与 Clash fake-ip 冲突处置；补充 2026-12-22 云枢主界面空白（Tailscale DNS 与云枢 DNS 环路）的根因、修复步骤、验证与注意事项。
- 主机：`cube-f22b`（Ubuntu 24.04.3，aarch64，GNOME 46 / X11，本机工作站）
- 现象：
  - 2026-12-08：deb 版 Google Chrome（157.0.8103.38）打不开 Google 等外网站点；此前正常。
  - 2026-12-22：云枢应用打开后主界面空白（仅侧栏、标题栏和底部卡片标题可见，中间横幅与常用服务/自助工具图标空白）。
- 结论：
  - 2026-12-08：云枢准入客户端（`yunshu-daemon`，卫宁 SASE）把 `/etc/resolv.conf` 固定为它的 TUN 地址 `10.251.1.1`，该解析路径不返回 Clash 的 fake-ip，而是真实且可能被污染的地址；Chrome 先做本地解析，于是拿到错误 IP。命令行 `curl -x` 用 CONNECT 传域名、由代理端解析，所以看起来「代理没问题」。
  - 2026-12-22：Tailscale 以 `--accept-dns=true` 向 `/etc/resolv.conf` 注入 `100.100.100.100` 等 MagicDNS 地址，云枢 DNS watcher 又把这些地址当成自己的上游；Tailscale 无默认上游时回退系统 DNS `10.251.1.1`，形成 `云枢 -> Tailscale -> 云枢` DNS 环路，云枢主进程请求 `sp.eagleyun.cn` 超时，界面只剩本地壳。处置为关闭 Tailscale DNS 接管（`sudo tailscale set --accept-dns=false`）、把 `/etc/resolv.conf` 恢复为只含 `10.251.1.1`，再重启云枢 UI 进程。

## 一、现象与影响面

| 项目 | 表现 |
|---|---|
| Chrome | 打开 `https://www.google.com` 转圈或报 `ERR_CONNECTION_CLOSED` / `ERR_NAME_NOT_RESOLVED`；国内站点正常 |
| 命令行 | `curl` / `openssl s_client` 经 `127.0.0.1:7890` 访问 Google 均 200，容易误判为系统网络正常 |
| 系统解析 | `getent hosts www.google.com` 返回 `157.240.7.20`、`104.244.42.197` 等与 Google 无关的地址 |

Chrome 到代理的链路是通的：`ss -tnp` 可见大量到 `127.0.0.1:7890` 的连接，网络日志里 `PROXY_RESOLUTION_SERVICE` 也解析为 `PROXY 127.0.0.1:7890`。问题在域名解析层，不在代理端口。

## 二、根因

### 2.1 云枢接管系统 DNS

`/etc/resolv.conf` 的首个 nameserver 是 `10.251.1.1`，这是云枢的 TUN 地址（`tun0`，`ip -brief addr show tun0`）。直接对比解析结果：

```bash
dig +short @10.251.1.1 www.google.com   # 104.244.42.197（被污染）
dig +short @10.251.1.1 www.github.com   # 20.6.7.17（真实 IP，不是 fake-ip）
dig +short @127.0.0.53 www.google.com   # 198.18.0.15（Clash fake-ip）
```

手工把 `/etc/resolv.conf` 改为只留 `127.0.0.53` 后，**几秒内就被改回**，说明文件由云枢的 DNS watcher 守护（二进制中含 `[DNS]watcher /etc/resolv.conf changed` 与 `resolv.conf` 备份路径）。同目录还留有 `/etc/resolv.conf.bak.yunshu.20261108224420`，可佐证写入方。

### 2.2 两套 fake-ip 段重叠

云枢服务端下发的配置里：

```json
"ia_fake_cidr": "198.18.0.0/16",
"pa_fake_cidr": "198.19.0.0/16",
"doh_browser_enabled": "disabled"
```

Clash 的 `fake-ip-range` 也是 `198.18.0.0/16`。两套客户端同时运行时声称同一网段，谁先建路由谁接管；云枢还按策略屏蔽浏览器 DoH（`doh_domains` / `doh_ips` 列表）。DNS 结果于是取决于哪套客户端最后写入，Chrome 这类自带解析器的程序首当其冲。

### 2.3 为什么命令行看起来正常

`curl -x http://127.0.0.1:7890 https://www.google.com` 的 CONNECT 请求带的是域名，由 Clash 按域名规则分流并在代理端解析，不经过本机 `/etc/resolv.conf`。用它验证只能证明代理可用，不能证明本机解析正确。

## 三、处置（2026-12-08）

### 3.1 不要直接改 `/etc/resolv.conf`

实测会被云枢改回，改了也没有持久效果。回滚备份里已有原始文件，不要重复操作。

### 3.2 已做的安全改动

1. Chrome 托管策略，关闭 Secure DNS，避免 Chrome 再直连 `8.8.8.8` / `dns.google`（云枢本身也在服务端禁用 DoH）：

   ```bash
   sudo mkdir -p /etc/opt/chrome/policies/managed
   printf '{\n  "DnsOverHttpsMode": "off"\n}\n' | sudo tee /etc/opt/chrome/policies/managed/dns_over_https_off.json
   ```

2. 重启 Chrome（或新开窗口）清掉旧的错误解析缓存与错误页。

处置后实测 Chrome 已能正常打开 `https://www.google.com/search?q=deepseek` 与 `https://www.bbc.com`，页面资源（图标、AI 概览）完整加载。

### 3.3 已执行：把 Clash fake-ip 段移到 `198.20.0.0/16`

2026-12-08 已执行，避开云枢占用的 `198.18/16` 与 `198.19/16`。

改动位置（两处，保持运行态与下次重载一致）：

```bash
D=~/.local/share/io.github.clash-verge-rev.clash-verge-rev
# 1) 当前 profile 的 merge 覆盖项，升级订阅不会被冲掉
cp $D/profiles/mnXR1rV6aUwf.yaml $D/profiles/mnXR1rV6aUwf.yaml.bak.20261208
cat >> $D/profiles/mnXR1rV6aUwf.yaml <<'EOF'

dns:
  fake-ip-range: 198.20.0.0/16
EOF

# 2) 运行态配置，立即生效
sudo cp /var/lib/clash-verge-service/users/1000/runtime/config.yaml /root/clash-runtime-config.bak.20261208
sudo sed -i 's#^  fake-ip-range: 198\.18\.0\.1/16#  fake-ip-range: 198.20.0.0/16#' \
  /var/lib/clash-verge-service/users/1000/runtime/config.yaml

# 3) 重启核心，服务会自动拉起
sudo pkill -x verge-mihomo
sudo resolvectl flush-caches
```

验证：

```bash
ip rule | grep 198.20                 # 9000: from all to 198.20.0.0/30 lookup 2022
ip route show table 2022              # default via 198.20.0.1 dev Meta
dig +short @223.5.5.5 www.google.com  # 198.20.0.4（新 fake-ip 段）
```

`sudo pkill -x` 用精确进程名，避免命中执行命令的 shell。

### 3.4 仍可选的后续项（本次未执行）

- 让云枢管理员关闭本机 DNS 接管或调整其 fake CIDR，使系统 DNS 走 `systemd-resolved`。这是让 `getent` 也返回 fake-ip 的唯一根治方式。
- 浏览器侧规避：给 Chrome 固定 `--proxy-server=http://127.0.0.1:7890`，让浏览请求完全不依赖本机解析。

> 注意：改完 Clash 段后，`getent hosts www.google.com` 仍会返回真实且被污染的 IP，因为 `/etc/resolv.conf` 首个 nameserver 还是云枢的 `10.251.1.1`。Chrome 浏览走代理 CONNECT，不受这条影响；本地直连类程序仍会受影响。

## 四、验证

| 验证项 | 方法 | 结果 |
|---|---|---|
| 代理链路 | `curl -x http://127.0.0.1:7890 -o /dev/null -w '%{http_code}' https://www.google.com` | 200 |
| Chrome 代理 | `ss -tnp \| grep chrome` | 连接指向 `127.0.0.1:7890` |
| 页面 | Chrome 打开 Google 搜索、BBC 首页 | 正常渲染 |
| fake-ip 段 | `dig +short @223.5.5.5 www.google.com` | `198.20.0.4`（已避开云枢的 `198.18/16`） |
| DNS 归属 | `ip -brief addr show tun0`、`dig +short @10.251.1.1 www.google.com` | `10.251.1.1` 是云枢 TUN；仍返回真实/污染地址 |

## 五、注意事项

- `10.251.1.1` 是**云枢**的 TUN 地址，不是 Clash 的；Clash 的 TUN 是 `Meta`（改段后为 `198.20.0.1/30`）。
- 判断本机解析是否正常，看 `dig @223.5.5.5` / `dig @127.0.0.53` 是否返回 `198.20.x.x`（新的 Clash fake-ip 段）；只看 `curl` 会误判。`getent` 受云枢 `10.251.1.1` 影响，仍可能是真实/污染地址。
- 云枢与 Clash 同时运行时，DNS 和 fake-ip 网段都会互相影响；排障先确认当前 `resolv.conf` 由谁写入，不要反复手改。
- 系统或云枢升级后，`/etc/resolv.conf` 的内容可能再次变化，复发现象时先复查首位 nameserver 归属。
- Tailscale 与云枢不能同时接管 DNS：本机 Tailscale 已设为 `--accept-dns=false`，`/etc/resolv.conf` 只保留云枢的 `nameserver 10.251.1.1`。不要重新打开 Tailscale 的 accept-dns，也不要手工把首个 nameserver 改成别的地址（会被云枢改回）。

## 六、回滚

```bash
# 恢复 Clash fake-ip 段
D=~/.local/share/io.github.clash-verge-rev.clash-verge-rev
cp $D/profiles/mnXR1rV6aUwf.yaml.bak.20261208 $D/profiles/mnXR1rV6aUwf.yaml
sudo cp /root/clash-runtime-config.bak.20261208 /var/lib/clash-verge-service/users/1000/runtime/config.yaml
sudo pkill -x verge-mihomo
sudo resolvectl flush-caches

# 删除 Chrome 策略（如不需要）
sudo rm -f /etc/opt/chrome/policies/managed/dns_over_https_off.json
```

2026-12-08 的 `/etc/resolv.conf` 改动未保留（会被云枢覆盖）；2026-12-22 的现行状态见第八节，不要回滚 Tailscale `accept-dns=false`，否则 DNS 环路会复发。

## 七、变更文件

| 路径 | 类型 | 说明 |
|---|---|---|
| `/etc/opt/chrome/policies/managed/dns_over_https_off.json` | 新增 | `DnsOverHttpsMode=off`，与云枢禁用 DoH 的策略一致 |
| `~/.local/share/io.github.clash-verge-rev.clash-verge-rev/profiles/mnXR1rV6aUwf.yaml` | 修改 | merge 配置追加 `dns.fake-ip-range: 198.20.0.0/16`；备份 `.bak.20261208` |
| `/var/lib/clash-verge-service/users/1000/runtime/config.yaml` | 修改 | 运行态 `fake-ip-range` 改为 `198.20.0.0/16`；备份 `/root/clash-runtime-config.bak.20261208` |
| `/etc/resolv.conf` | 修改（2026-12-22 保留） | 只保留 `nameserver 10.251.1.1`（云枢 TUN）；2026-12-08 曾改为 `127.0.0.53` 被云枢 watcher 改回 |
| Tailscale 偏好 | 修改 | `CorpDNS=false`（`sudo tailscale set --accept-dns=false`），不再向 resolv.conf 注入 `100.100.100.100` / `fd7a:115c:a1e0::53` |

## 八、2026-12-22 补充：云枢主界面空白（Tailscale DNS 与云枢 DNS 环路）

### 8.1 现象

云枢窗口外壳正常（侧栏、问候语、卡片标题），主内容区为空白：中间欢迎横幅、常用服务、自助工具均无内容，白字白底。`~/.config/YunshuCross/logs/main.log` 中 `configs/ui` 等 API 只有请求记录，没有成功返回；`journalctl --user` 可见 `FetchError ... getaddrinfo EAI_AGAIN sp.eagleyun.cn`。

### 8.2 根因

1. Tailscale `accept-dns=true`，向 `/etc/resolv.conf` 注入 `100.100.100.100` 与 `fd7a:115c:a1e0::53`，并加上 `search tailde3d40.ts.net`：

   ```text
   nameserver 10.251.1.1
   nameserver 100.100.100.100
   nameserver fd7a:115c:a1e0::53
   search tailde3d40.ts.net
   ```

2. 云枢 DNS watcher 检测到 `/etc/resolv.conf` 变化后，把这些非云枢地址设为上游：

   ```text
   [monitor] setDnsServers [{"interface-name":"tailscale0","server":"100.100.100.100"}, ...]
   ```

3. Tailscale 未配置默认解析器时，MagicDNS 又按系统 DNS 配置（`tailscaled` 日志 `Resolvercfg: Routes:{.:[10.251.1.1]}`）转发回云枢 `10.251.1.1`，形成环路：

   ```text
   应用 -> 10.251.1.1(云枢) -> 100.100.100.100(Tailscale) -> 10.251.1.1(云枢) -> ...
   ```

   结果：`dig @10.251.1.1 sp.eagleyun.cn` 超时、`getent ahostsv4 sp.eagleyun.cn` 失败，`tailscaled` 持续刷 `dns udp query: request queue full`，`yunshu-daemon` 日志大量 `Resolving timed out after 1000x milliseconds`。云枢主进程拉不到 UI 配置，界面只剩本地壳。

现场佐证：

```bash
cat /etc/resolv.conf
# 出现 100.100.100.100 / fd7a:115c:a1e0::53 即中招
tail -f /var/log/yunshu/daemon.log | grep setDnsServers
# 上游被设为 tailscale0 的 100.100.100.100
timeout 5 dig +short @10.251.1.1 sp.eagleyun.cn   # 超时
journalctl -u tailscaled --since '1 minute ago' | grep -c 'dns udp query'  # 大量
```

### 8.3 处置步骤

> 不要把 `/etc/resolv.conf` 改成别的 nameserver；这里仅清除 Tailscale 注入项，恢复为云枢自己的 `10.251.1.1`。

```bash
# 1) 关闭 Tailscale DNS 接管（持久生效，不影响 Tailscale 隧道本身）
sudo tailscale set --accept-dns=false
sudo tailscale debug prefs | grep CorpDNS   # 应为 false

# 2) 让 resolv.conf 只保留云枢 TUN 地址；Tailscale 已不再追加
printf 'nameserver 10.251.1.1\n' | sudo tee /etc/resolv.conf >/dev/null

# 3) 确认云枢 watcher 已把上游切回服务端下发的 DNS
tail -n 20 /var/log/yunshu/daemon.log | grep setDnsServers
# 期望看到 wlP9s9 的 172.19.51.254 / 223.5.5.5 / 119.29.29.29

# 4) 重启云枢 UI 主进程（只杀主进程，使其重新拉取 configs/ui）
pkill -TERM -f '^/opt/apps/yunshu/files/yunshu-cross --disable-http2'
sleep 3
DISPLAY=:10.0 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
  nohup /opt/apps/yunshu/files/yunshu-cross --disable-http2 > temp/yunshu_restart.log 2>&1 &
```

### 8.4 验证

| 验证项 | 方法 | 结果 |
|---|---|---|
| 系统解析 | `timeout 6 getent ahostsv4 sp.eagleyun.cn` | 返回 `47.97.219.70` 等地址 |
| 云枢 DNS | `timeout 6 dig +short @10.251.1.1 sp.eagleyun.cn` | 正常返回，不超时 |
| Tailscale 刷屏 | `journalctl -u tailscaled --since '30 seconds ago' \| grep -c 'dns udp query'` | `0` |
| 上游归属 | `/var/log/yunshu/daemon.log` 最新 `setDnsServers` | `wlP9s9` 的 `172.19.51.254 / 223.5.5.5 / 119.29.29.29` |
| 界面 | 抓取云枢 `APP` 窗口或目视 | 显示「成功连接内网」横幅及常用服务/自助工具图标 |

### 8.5 回滚与注意事项

- 不建议执行 `tailscale set --accept-dns=true` 回滚：会重新把 MagicDNS 地址写入 `resolv.conf` 并再次引发 DNS 环路。若确需 Tailscale MagicDNS，必须先停用云枢的 DNS 接管或由管理员调整策略。
- 改动后 `/etc/resolv.conf` 只应有一行 `nameserver 10.251.1.1`；若再次出现 `100.100.100.100`，先检查 Tailscale `CorpDNS` 是否被重置。
- 云枢主界面空白/白屏时，优先查 `getent ahostsv4 sp.eagleyun.cn` 与 `dig @10.251.1.1`，再查 Tailscale 的 DNS 注入，不要先重装云枢。
