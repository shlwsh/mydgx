# Orca 多 Agent IDE 安装与接入说明

- 版本：v1.0
- 日期：2026-12-21
- 适用主机：`cube-0137`（本机，Ubuntu 24.04 aarch64 / arm64，XRDP + X11 图形会话）
- 安装版本：`orca-ide` **1.4.316**（`stablyai/orca`，MIT，Linux arm64 `.deb`）
- 安装脚本：`scripts/workstation/install_orca_ide.py`

## 一、Orca 是什么、和系统里的 orca 有什么区别

| 名称 | 路径 | 用途 |
|---|---|---|
| **Orca（本文）** | `/opt/Orca/orca-ide`，命令 `orca-ide` | Stably AI 开源的多 Agent 桌面 IDE（Agent Development Environment）：每个任务独立 git worktree，并行运行 OpenCode / Codex / Antigravity / Cursor CLI 等编码代理，在一个窗口统一管理任务、终端、diff、浏览器和提交 |
| GNOME Orca | `/usr/bin/orca` | Ubuntu 自带屏幕阅读器（无障碍工具），**与 Orca IDE 无关**，不要卸载或覆盖 |

Linux 下 Orca IDE 的包名和 CLI 命令都叫 **`orca-ide`**，不要创建覆盖 `/usr/bin/orca` 的软链；在 Orca 自己的终端内才可用短命令 `orca`。

## 二、快速使用

```bash
cd ~/work/mydgx

# 0) 检查安装、进程与已发现的 Agent（只读）
python3 scripts/workstation/install_orca_ide.py check

# 1) 预演并安装最新版（默认跳过已下载的包；会从 GitHub Releases 取 arm64/amd64 deb）
python3 scripts/workstation/install_orca_ide.py install --dry-run
python3 scripts/workstation/install_orca_ide.py install

# 2) 指定本地 deb 或指定版本
python3 scripts/workstation/install_orca_ide.py install --deb ~/Downloads/orca-ide_1.4.316_arm64.deb
python3 scripts/workstation/install_orca_ide.py install --tag v1.4.316

# 3) 在当前 XRDP 会话启动（后台运行并等待 runtime 就绪）
DISPLAY=:10 python3 scripts/workstation/install_orca_ide.py launch
# 或直接使用官方 CLI
DISPLAY=:10 orca-ide open
```

也可以从应用菜单点击 **Orca**（系统桌面项 `/usr/share/applications/orca-ide.desktop`，图标 `orca-ide`）。

## 三、本机安装记录（2026-12-21）

1. 使用 `gh release download --repo stablyai/orca --pattern 'orca-ide_*_arm64.deb'` 取最新版 `orca-ide_1.4.316_arm64.deb`（约 203 MB），缓存位置 `temp/orca-dl/`。
2. 首次 `apt-get install ./deb` 报缺少 `xdotool`、`xclip`；原因是当时 `/var/lib/apt/lists` 为空（只有 ChatGPT 官方源元数据）。执行 `apt-get -o Acquire::ForceIPv4=true update` 后重新安装成功，自动补装 `libxdo3`、`xdotool`、`xclip`。
3. 安装后核对：
   - `dpkg -l orca-ide` → `1.4.316 arm64`；
   - `/usr/bin/orca-ide -> /opt/Orca/resources/bin/orca-ide`，`orca-ide --version` 输出 `1.4.316`；
   - 主程序 `/opt/Orca/orca-ide`、桌面项与 8 档 hicolor 图标齐全。
4. 在 `DISPLAY=:10` 执行 `orca-ide open` 启动成功：主进程 PID 正常、X11 窗口标题 `Orca`（class `orca-ide`），`orca-ide status` 显示 `appRunning: true`、`runtimeReachable: true`、`graphState: ready`。
5. 启动后首次运行自动在 `~/orca/projects/Home` 注册了默认 `Home` 项目目录，配置文件在 `~/.config/orca/`，不要与其他 Agent 的配置目录混淆。

## 四、已发现的 AI 工具与统一管理方式

`orca-ide agent installed --json` 在本机识别到以下 CLI：

| Agent | `--agent` ID | 说明 |
|---|---|---|
| OpenCode | `opencode` | `/home/his_test/.local/bin/opencode`，接入仓库内现网 LiteLLM 网关的 coding 别名 |
| OpenCode 2 | `opencode2` | 同上，OpenCode 2 兼容入口 |
| Hermes | `hermes` | `/home/his_test/.local/bin/hermes` |
| Antigravity | `antigravity` | `/usr/local/bin/antigravity`（桌面/CLI 入口） |

> 本机 `~/.config/Codex`、`~/.config/Cursor` 有桌面应用数据，但 `codex`、`cursor-agent`、`claude` 不在当前 PATH，Orca 不会列为已安装；需要时先安装对应 CLI，再在 **Settings → Agents** 刷新或填写完整可执行文件路径。

在 Orca 中统一管理任务：

1. 侧边栏 **Add repo / project** 添加仓库（如 `~/work/mydgx`）或通过 `orca-ide repo add <路径>`；每个任务会自动创建独立 git worktree，互不干扰。
2. 在 Agent 选择框中选择 OpenCode / Antigravity / Hermes，或直接终端模式；同一任务可开多个 worktree 并行比较结果。
3. 用 `orca-ide worktree list`、`orca-ide terminal list`、`orca-ide agent list`、`orca-ide agent read` 等 CLI 查询/控制任务；在 Orca 终端内短命令为 `orca`。
4. **权限提醒**：Orca 新建会话默认会给 Agent 传跳过权限确认的参数（如 `--yolo` 类），worktree 不是安全沙箱；不放心时在 **Settings → Agents → Agent Permissions** 改为 **Manual**。
5. Orca 默认会检查更新并可选上报匿名遥测；不需要可在 **Settings** 里关闭。Linux `.deb` 不自动覆盖安装，更新时按提示复制命令：退出 Orca 后再执行 `sudo apt-get install -y <新 deb>`，最后重新 `orca-ide open`。

## 五、排障

| 现象 | 处理 |
|---|---|
| `orca-ide` 提示找不到命令 | 确认安装包已装：`dpkg -l orca-ide`；命令入口在 `/usr/bin/orca-ide` |
| 启动后没有窗口 | 确认 `DISPLAY` 指向当前图形会话（本机 XRDP 为 `:10`）；`orca-ide status` 看 runtime 是否 ready；日志在 `temp/orca-open.log`（用脚本 `launch` 时） |
| 安装 deb 报 `xdotool` / `xclip` 未满足 | 先 `sudo apt-get -o Acquire::ForceIPv4=true update` 刷新索引再装；脚本 `install` 已处理空索引重试 |
| 下载慢或失败 | 本机通过 Clash 代理（`http_proxy=http://127.0.0.1:7897`），`sudo -E` 保留代理；脚本会优先用已登录的 `gh` |
| 误把 `/usr/bin/orca` 当成 Orca IDE | 那是 GNOME 屏幕阅读器，IDE 命令是 `orca-ide`；不要删除或覆盖它 |

## 六、回滚 / 卸载

```bash
# 先退出 Orca 主进程，再卸载
pkill -f '/opt/Orca/orca-ide' || true
sudo -E apt-get remove -y orca-ide
# 保留 ~/.config/orca 和 ~/orca/projects 下数据；需要彻底清理时再手动删除
```
