# Chrome 打不开外网站点（云枢 DNS 与 Clash 冲突）处理记录

- 主机：`cube-f22b`（Ubuntu 24.04.3，aarch64，GNOME 46 / X11，本机工作站）
- 日期：2026-12-08
- 现象：deb 版 Google Chrome（157.0.8103.38）打不开 Google 等外网站点；此前正常
- 结论：云枢准入客户端（`yunshu-daemon`，卫宁 SASE）把 `/etc/resolv.conf` 固定为它的 TUN 地址 `10.251.1.1`，该解析路径不返回 Clash 的 fake-ip，而是真实且可能被污染的地址；Chrome 先做本地解析，于是拿到错误 IP。命令行 `curl -x` 用 CONNECT 传域名、由代理端解析，所以看起来「代理没问题」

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

## 三、处置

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

`/etc/resolv.conf` 未保留修改（会被云枢覆盖），无需回滚。

## 七、变更文件

| 路径 | 类型 | 说明 |
|---|---|---|
| `/etc/opt/chrome/policies/managed/dns_over_https_off.json` | 新增 | `DnsOverHttpsMode=off`，与云枢禁用 DoH 的策略一致 |
| `~/.local/share/io.github.clash-verge-rev.clash-verge-rev/profiles/mnXR1rV6aUwf.yaml` | 修改 | merge 配置追加 `dns.fake-ip-range: 198.20.0.0/16`；备份 `.bak.20261208` |
| `/var/lib/clash-verge-service/users/1000/runtime/config.yaml` | 修改 | 运行态 `fake-ip-range` 改为 `198.20.0.0/16`；备份 `/root/clash-runtime-config.bak.20261208` |
| `/etc/resolv.conf` | 未保留修改 | 曾改为 `127.0.0.53`，被云枢 watcher 改回；现状由云枢决定 |
