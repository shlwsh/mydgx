# ChatGPT 桌面应用升级说明

- 版本：v1.2
- 日期：2026-12-13
- 取代：`docs-md/archive/docs-md/workstation/ChatGPT桌面应用升级说明_v1.1_20261213.md`
- 本次变更：并入 `cube-fe5e` 的实测做法——升级命令带 `-E` 继承代理、用 `scripts/fix_chatgpt_app.py` 重启（顺带清理单实例锁并重设 GNOME 系统代理）、用 `check` 与截图双重验证；补充 `cube-fe5e` 26.1103 → 26.1209 记录。

## 1. 适用场景

本机（Ubuntu + XRDP 图形会话）的 ChatGPT 桌面应用由 OpenAI 官方 apt 源提供，安装包名 `chatgpt`。需要升级、核对版本或升级后界面仍显示旧版时按本文处理。

该应用与网页版 ChatGPT、`codex` CLI 是不同入口；本文只处理桌面应用本体。

## 2. 源的现状

| 项 | 值 |
|---|---|
| 源文件 | `/etc/apt/sources.list.d/chatgpt.sources`（安装时自动写入） |
| 地址 | `https://persistent.oaistatic.com/codex-app-prod/linux/deb` |
| 套件 / 组件 | `stable` / `main` |
| 架构 | 只声明 `arm64` |
| 签名 | `/usr/share/keyrings/chatgpt-archive-keyring.gpg` |
| 包名 / 维护者 | `chatgpt` / OpenAI `<support@openai.com>` |

源文件带 ``### THIS FILE IS AUTOMATICALLY CONFIGURED ###`` 注释。删除该文件即退出官方自动配置的更新通道；不要手工改地址和签名段。

## 3. 升级前检查

先只刷新官方源的元数据，再比较版本：

```bash
set -a; . ./.env; set +a
printf '%s\n' "$LOCAL_SUDO_PASS" | sudo -S -E -p '' \
  apt-get update \
  -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/chatgpt.sources \
  -o Dir::Etc::sourceparts=-
apt-cache policy chatgpt
chatgpt --version
pgrep -af '^/usr/lib/chatgpt/ChatGPT$'
```

`-E` 保留当前 shell 的 `http_proxy`/`https_proxy`。`cube-fe5e` 直连公网必须靠它，否则 `apt-get update` 卡在 `persistent.oaistatic.com`。

- `已安装` 与 `候选` 不同才需要升级；候选版本就是官方源当前最新版。
- 2026-12-13 实测：前一天装完 `26.1201.41126` 后直接查 `policy`，候选仍等于已安装；单独执行上面的 `apt-get update` 后才出现 `26.1209.32027`。所以不能只看旧缓存下结论。
- 走公网的那台（`cube-fe5e`，外网经 Clash `127.0.0.1:7890`）root 环境没有代理变量，`apt-get update` / 下载必须带 `-E` 继承当前 shell 的 `http_proxy`/`https_proxy`，否则 `persistent.oaistatic.com` 直接超时；本机 sudo 已免密，直接 `sudo -E …` 即可。
- 记下当前版本号，便于回滚时核对。
- 若应用正在运行，先确认窗口里没有未完成的操作；升级本身不会关闭旧进程。

## 4. 备份安装包（建议先做）

apt 仓库只保留当前候选版本，旧版 deb 不会一直可下载；`/var/cache/apt/archives/` 也不一定有旧包。升级前把当前版本留一份：

```bash
dpkg-repack chatgpt        # 需先安装 dpkg-repack；产出当前已安装版本
# 或
ls /var/cache/apt/archives/chatgpt*.deb
```

同时把新版下载到 `temp/`（不纳入 Git）：

```bash
mkdir -p temp/chatgpt-upgrade
cd temp/chatgpt-upgrade
apt-get download chatgpt
```

2026-12-12 实测新版 `chatgpt_26.1201.41126_arm64.deb` 为 458 MB，下载约 8 分钟（带宽约 858 kB/s）；2026-12-13 的 `26.1209.32027` 为 515 MB，37 秒（约 14 MB/s）。把旧版 deb 留在 `temp/chatgpt-upgrade/` 就能覆盖「源里不再提供旧版」的回滚场景。

## 5. 安装升级

sudo 口令按项目约定从根目录 `.env` 的 `LOCAL_SUDO_PASS` 读取，不写进命令历史：

```bash
set -a; . ./.env; set +a
printf '%s\n' "$LOCAL_SUDO_PASS" | sudo -S -p '' \
  apt-get install -y ./temp/chatgpt-upgrade/chatgpt_26.1201.41126_arm64.deb
```

也可以直接走源升级：`sudo apt-get install --only-upgrade -y chatgpt`。apt 会处理好依赖和菜单缓存刷新。

`cube-fe5e` 上实测走源升级（2026-12-12）：包体 515 MB，带 `-E` 继承代理后约 24 秒下完（约 22 MB/s），装完回收约 190 MB 旧文件：

```bash
cd /home/winbot/work/mydgx
sudo -E apt-get update
sudo -E DEBIAN_FRONTEND=noninteractive apt-get install --only-upgrade -y chatgpt
```

安装末尾若提示 `User sessions running outdated binaries: ... ChatGPT[...]`，属于正常现象，说明旧进程还在跑旧二进制。

## 6. 升级后重启应用

只升级包不会替换正在运行的进程；不重启就一直显示旧版。ChatGPT 进程的 `/proc/<pid>/environ` 可能是空的，先从同桌面的其他进程取图形会话参数：

```bash
for p in $(pgrep -u "$USER" -f gnome-shell); do
  tr '\0' '\n' < /proc/$p/environ | grep -E '^(DISPLAY|DBUS_SESSION_BUS_ADDRESS|XDG_RUNTIME_DIR)='
done
```

`cube-0137` 的 XRDP 会话实测为 `DISPLAY=:10.0`、`XDG_RUNTIME_DIR=/run/user/1000`、`DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`。按取到的值平滑重启：

```bash
kill -TERM "$(pgrep -f '^/usr/lib/chatgpt/ChatGPT$')"
setsid -f env DISPLAY=:10.0 XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
  /usr/bin/chatgpt >"$HOME/.cache/chatgpt-launch.log" 2>&1 < /dev/null
```

`kill -TERM` 让应用正常退出；`setsid -f` 脱离当前终端，避免 SSH/opencode 会话结束后窗口消失。启动日志留在 `~/.cache/chatgpt-launch.log`。

### 6.1 用仓库脚本重启（`cube-fe5e`）

本机桌面项已被改成 `Exec=/home/winbot/work/mydgx/scripts/fix_chatgpt_app.py launch %U`。该脚本比裸 `setsid chatgpt` 多两件事：清掉指向已死 PID 的 Chromium 单实例锁，并把 GNOME 系统代理重设为 `127.0.0.1:7890`（Electron 只认系统代理，不读 shell 的 `http_proxy`，不设会白屏或 `ERR_NAME_NOT_RESOLVED`）。升级后重启走它更稳：

```bash
cd /home/winbot/work/mydgx
pgrep -af "/usr/lib/chatgpt/ChatGPT$"        # 取主进程 PID
kill -TERM <主进程PID>
for i in $(seq 1 20); do pgrep -x ChatGPT >/dev/null || break; sleep 0.5; done
DISPLAY=:10.0 python3 scripts/fix_chatgpt_app.py launch
```

- `DISPLAY` 用当前图形会话的值，否则进程起来也没窗口。
- 本机当前没有项目 `.venv`，用系统 `python3`；脚本会自动探测 `.venv` 并优先切换。
- 子进程（zygote、gpu-process）会随主进程退出，不必逐个杀。

## 7. 验证

```bash
chatgpt --version                          # 应输出新版本号
dpkg -s chatgpt | grep -E '^(Status|Version)'
pgrep -af '^/usr/lib/chatgpt/ChatGPT$'     # 新 PID
apt-cache policy chatgpt                   # 已安装 = 候选

# 启动环境自检：代理模式、代理连通性、单实例锁
DISPLAY=:10.0 python3 scripts/fix_chatgpt_app.py check

# 界面是否真的加载出来（不是白屏）
mkdir -p temp && DISPLAY=:10.0 flameshot full -p temp/shot_chatgpt.png
```

`fix_chatgpt_app.py check` 正常时输出形如：

```text
应用进程     : 运行中
GNOME 代理模式: 'manual'
GNOME HTTP 代理: '127.0.0.1':7890
代理连通性   : 可达
单实例锁     : 指向存活进程 -> cube-f22b-<PID>
结论         : 正常
```

2026-12-12 结果：`26.1103.32239` → `26.1201.41126`，安装后 `已安装` 与 `候选` 均为 `26.1201.41126`，重启后新进程正常加载，窗口可交互。

2026-12-13 结果：`26.1201.41126` → `26.1209.32027`，重启后应用 About 显示 `Powered by Codex & OWL` / `Version 26.1209.32027`，与 `dpkg` 版本一致；启动日志中的 `SSL handshake failed` 为代理链路瞬时错误，不影响窗口加载。

2026-12-12 `cube-fe5e` 结果：`26.1103.32239` → `26.1209.32027`（内置 Chromium `157.0.8103.39` → `159.0.8154.59`，看 `/usr/lib/chatgpt/version`），`check` 结论正常，截图确认界面已加载。该机启动日志里同样有 `SSL handshake failed ... net_error -100`，属噪声。

## 8. 回滚

1. 有旧版 deb 时：`sudo apt-get install -y ./chatgpt_<旧版本>_arm64.deb`，再按第 6 节重启。
2. 没有旧版 deb 时，官方源通常不再提供历史版本，只能等后续版本修复问题；这也是第 4 节要先留存旧包的原因。
3. 回滚同样需要重启应用，`dpkg` 回退不会影响 `~/.config/Codex` 下的登录态和会话数据。

## 9. 已确认的细节

- `chatgpt --version` 输出的就是包版本号，可直接和 `dpkg -s` 对齐。
- 应用 About 面板的 `Version` 与包版本一致；2026-12-13 为 `Powered by Codex & OWL` / `Version 26.1209.32027`。
- 包自带 `/etc/apparmor.d/chatgpt`（conffile）；登录态和会话数据在 `~/.config/Codex`，升级和重启都不动这个目录。
- 本机为 arm64，官方源只声明 arm64；换机器前先看 `dpkg --print-architecture`。
- 下载的 deb 放在 `temp/chatgpt-upgrade/`，属于临时文件，不提交 Git。
- Chromium 单实例锁在 `~/.config/Codex/SingletonLock`，是指向 `hostname-pid` 的符号链接；PID 已死即为残留，异常退出后不清会误判“已有实例”。`fix_chatgpt_app.py` 的 `apply`/`launch` 都会自动处理，手工删时连 `SingletonSocket`、`SingletonCookie` 一起看。
- `cube-fe5e` 的用户级桌面项 `~/.local/share/applications/chatgpt.desktop` 覆盖系统项，`Exec` 指向 `scripts/fix_chatgpt_app.py launch %U`；升级 deb 不会改这两个文件。
