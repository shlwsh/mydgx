# ChatGPT 桌面应用安装、升级与本地代理配置说明

- 版本：v1.0
- 日期：2026-12-12
- 本次变更：首版。记录官方 apt 源的升级方法、升级后必须重启，以及 Clash Verge 端口从 7890 漂移到 7897 导致应用连不上外网的处置。

适用主机：本机工作站 `cube-fe5e`（NODE123，aarch64）。应用来自 OpenAI 官方 apt 源，不是手工解包的 tar.gz。

## 一、现状

| 项目 | 内容 |
|---|---|
| 包名 | `chatgpt`（“ChatGPT by OpenAI”，即带 Codex 的桌面应用） |
| 安装位置 | `/usr/lib/chatgpt/`，命令入口 `/usr/bin/chatgpt` → `../lib/chatgpt/codex-launcher` |
| 用户数据 | `~/.config/Codex`（登录态、会话；升级不清理） |
| apt 源 | `https://persistent.oaistatic.com/codex-app-prod/linux/deb`，配置文件 `/etc/apt/sources.list.d/chatgpt.sources` |
| 签名 | `/usr/share/keyrings/chatgpt-archive-keyring.gpg` |
| 当前版本 | 26.1209.32027（2026-12-09 构建，2026-12-12 升级） |
| 运行时版本 | `/usr/lib/chatgpt/version` 为 Electron 版本（本次 `159.0.8154.59`），**不是**应用版本号 |

> 源里只保留最新构建，apt 不会列出旧版本；旧 deb 是否可回滚取决于本机缓存（见第六节）。

## 二、检查是否有新版本

```bash
# 只刷新 ChatGPT 源，避免整机更新
sudo apt-get update \
  -o Dir::Etc::sourcelist="sources.list.d/chatgpt.sources" \
  -o Dir::Etc::sourceparts="-" \
  -o APT::Get::List-Cleanup="0"

apt-cache policy chatgpt
```

输出里 `Candidate` 高于 `Installed` 即可升级。

> 本机 `/etc/apt/sources.list` 与 `/etc/apt/sources.list.d/ubuntu.sources` 内容重复，`apt-get update` 会刷大量 “configured multiple times” 警告，与 ChatGPT 无关，可忽略。

## 三、升级

```bash
sudo apt-get install --only-upgrade -y chatgpt
dpkg -l chatgpt | tail -1
```

apt 会提示 “User sessions running outdated binaries: ... ChatGPT[...]”。**升级只替换磁盘文件，正在运行的实例仍是旧进程**，必须退出应用再启动，否则看到的还是旧版本。

## 四、必须重启应用

```bash
# 1) 完全退出旧实例
pkill -x ChatGPT

# 2) 用修复脚本重新拉起（清残留单实例锁 + 写对系统代理）
cd /home/bot/work/mydgx
DISPLAY=:10 XAUTHORITY="$HOME/.Xauthority" \
  .venv/bin/python scripts/fix_chatgpt_app.py launch
```

`fix_chatgpt_app.py` 的职责与用法：

| 命令 | 作用 |
|---|---|
| `check` | 打印应用路径、进程、GNOME 代理模式/端口、代理连通性、单实例锁状态 |
| `apply` | 只修代理与残留锁，不启动应用 |
| `launch [URL]` | 修复后启动应用，日志写到 `~/.cache/chatgpt-launch.log` |

本机是 XRDP 会话，脚本不会自己带 `DISPLAY`；在终端里手动执行时需按上面的方式补 `DISPLAY=:10`。

## 五、本地代理：端口是 7897，不是 7890

本机外网代理由 Clash Verge 提供（`clash-verge` + `verge-mihomo` 服务），**混合端口为 7897**；旧版 FlClash 的 7890 已无监听。实际端口以监听状态为准：

```bash
ss -ltn | awk 'NR>1{print $4}' | grep -oE ':(789[0-9]|1080)$' | sort -u
# 例：:7897
curl -s -o /dev/null -w '%{http_code}\n' --max-time 10 \
  -x http://127.0.0.1:7897 https://www.gstatic.com/generate_204   # 期望 204
```

Electron 应用走 GNOME 系统代理；若系统代理为 `none` 或指向死端口，应用会白屏或报错：

```text
electron-message-handler ... errorCode=ERR_PROXY_CONNECTION_FAILED
routePattern=/accounts/check/{version} status=500
```

### 5.1 脚本的端口处理

`scripts/fix_chatgpt_app.py` 已改为自动探测：

1. 优先读环境变量 `CHATGPT_PROXY`；
2. 否则依次探测 `http://127.0.0.1:7897`、`http://127.0.0.1:7890`，取第一个可连通者；
3. 都不可达时回退 7897 并在日志里告警。

手动指定端口：

```bash
CHATGPT_PROXY=http://127.0.0.1:7897 .venv/bin/python scripts/fix_chatgpt_app.py apply
```

脚本会把 `org.gnome.system.proxy` 设为 `manual`，并写入 http/https 的 host 与 port，同时设置内网 `ignore-hosts`。

## 六、验证

```bash
# 应用版本（文件层面）
dpkg -l chatgpt | tail -1

# 进程与窗口
pgrep -x ChatGPT | wc -l
DISPLAY=:10 xwininfo -root -tree | grep '"ChatGPT"'

# 代理与单实例锁
.venv/bin/python scripts/fix_chatgpt_app.py check

# 启动日志里不应再出现代理/解析错误
grep -cE 'ERR_PROXY_CONNECTION_FAILED|ERR_NAME_NOT_RESOLVED' ~/.cache/chatgpt-launch.log
```

`check` 正常时输出类似：

```text
GNOME 代理模式: 'manual'
GNOME HTTP 代理: '127.0.0.1':7897
代理连通性   : 可达
单实例锁     : 指向存活进程 -> cube-fe5e-362197
结论         : 正常
```

## 七、回滚

apt 源不提供旧版本，回滚依赖本机缓存：

```bash
ls /var/cache/apt/archives/chatgpt_*.deb
pkill -x ChatGPT
sudo apt-get install --allow-downgrades -y \
  /var/cache/apt/archives/chatgpt_26.1117.31558_arm64.deb
```

本机保留了升级前的 `26.1117.31558` 与升级后的 `26.1209.32027` 两个 deb（各约 490 MB）。用户数据在 `~/.config/Codex`，降级一般不需改动；若新版本写过不兼容配置，先备份该目录再临时改名重建。

## 八、坑与注意事项

- **升级后不重启等于没升级**：dpkg 只换文件，旧进程继续用已删除的 inode；apt 的 “outdated binaries” 提示就是指这个。
- **端口会漂移**：Clash 系客户端的混合端口随版本/配置变化（本机由 7890 变 7897）。不要凭记忆写端口，先 `ss -ltn` 核实。脚本已支持自动探测，换端口时也可用 `CHATGPT_PROXY` 临时覆盖。
- **别用 Clash 的 TUN 判断替代系统代理**：本机 Electron 应用依赖 GNOME `manual` 代理；系统代理写错时浏览器可能仍能上网，但 ChatGPT 会报 `ERR_PROXY_CONNECTION_FAILED`。
- **单实例锁残留**：异常退出后 `~/.config/Codex/SingletonLock` 可能指向已死 PID，表现为点了没反应；`launch` 模式会自动清理。
- **应用版本与 Electron 版本分开看**：`/usr/lib/chatgpt/version` 是 Electron 版本，应用版本看 `dpkg -l chatgpt`。
- **源已配置自动更新**：`chatgpt.sources` 头部注明 “automatically configured”，若系统启用了 unattended-upgrades，可能自己升级；排查版本差异时先看 apt 历史 `/var/log/apt/history.log`。
