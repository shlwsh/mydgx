# 本机截图工具（Flameshot）部署说明 v1.2

- 版本：v1.2
- 日期：2026-12-08
- 取代：`docs-md/archive/docs-md/workstation/本机截图工具Flameshot部署说明_v1.1_20261208.md`
- 本次变更：补充 `cube-0137` 复用记录；注明脚本 `apply` 遇 ESM 源 404 会先自动刷新 apt 索引再重试，无需人工插入 `apt-get update`。

部署主机与日期：

| 主机 | 日期 | 说明 |
|---|---|---|
| `cube-fe5e`（NODE123） | 2026-12-04 | 首次部署，Ubuntu 24.04.4，aarch64，GNOME 46.0，XRDP `:10`，当时 1600×833 |
| `cube-f22b` | 2026-12-08 | 按本说明复用，Ubuntu 24.04.3，aarch64，GNOME 46，XRDP `:10`，1732×905 |
| `cube-0137` | 2026-12-08 | 脚本一键复用，Ubuntu 24.04.3，aarch64，GNOME 46，XRDP `:10`，1600×833；自带 `gnome-screenshot`、`scrot` 均保留 |

目标：提供可**手工框选/全屏截图、标注后另存为文件**的桌面应用，并支持全局快捷键。

## 一、结论速览

| 项目 | 方案 | 说明 |
|---|---|---|
| 截图应用 | **Flameshot 12.1.0**（`noble/universe`） | 支持框选、标注、保存/另存为、复制 |
| 复用脚本 | `scripts/workstation/install_flameshot.py` | `check` / `apply --dry-run` / `apply` / `verify` / `rollback`，幂等 |
| 启动入口 | 用户级 desktop 覆盖项 | 默认启动项是“驻留托盘”，改为点击即框选 |
| 全局快捷键 | `Ctrl+Alt+S` → `flameshot gui` | 写入 GNOME 自定义快捷键（dconf），重启会话仍有效 |
| 放弃的方案 | `gnome-screenshot` 41.0 | GNOME 46 拒绝其 Shell 截图 D-Bus 调用，界面点“Take Screenshot”后静默退出 |

系统自带的 `PrtScr`（GNOME Shell 内建截图，保存到 `~/Pictures/Screenshots`）**不做改动**，与 Flameshot 并存。不要为了给 Flameshot 腾按键去清空 `org.gnome.shell.keybindings` 的 `show-screenshot-ui` / `screenshot`。

## 二、环境与前置检查

```bash
cat /etc/os-release          # Ubuntu 24.04.x LTS
uname -m                     # aarch64
echo $XDG_SESSION_TYPE       # x11
echo $DISPLAY                # :10.0（XRDP 会话）
xdpyinfo | grep dimensions   # 确认 X 会话可访问、拿到当前分辨率
apt-cache rdepends --installed gnome-screenshot   # 卸载前必查，见 4.1
```

已盘点过的差异：

- `cube-fe5e`：无 `flameshot`、`gnome-screenshot`、`scrot`；有 `xfce4-screenshooter`。
- `cube-f22b`：自带 `gnome-screenshot`、`scrot`；`scrot` 被仓库内多个 `scripts/test_*.py` 使用，必须保留。
- 两台都是 XRDP + GNOME on X11，**不是 Wayland**，第三方抓屏工具可直接走 X11 截屏。

## 三、部署步骤

### 3.0 一键脚本（推荐）

```bash
python3 scripts/workstation/install_flameshot.py check          # 只读看现状
python3 scripts/workstation/install_flameshot.py apply --dry-run # 预演
python3 scripts/workstation/install_flameshot.py apply          # 装包 + 桌面项 + 快捷键 + 参数 + 自检
python3 scripts/workstation/install_flameshot.py verify         # 单独实拍自检
python3 scripts/workstation/install_flameshot.py rollback --dry-run
```

脚本按 3.1 至 3.5 的顺序执行，已完成的步骤自动跳过；`--user/--home/--display` 指定目标会话，`--skip-desktop-entry`、`--skip-keybinding`、`--skip-config` 跳过对应步骤，`check --json` 输出机器可读状态。下面的手工步骤保留，用于脚本不可用或需要逐步核对时。

### 3.1 安装 Flameshot

```bash
sudo apt-get update          # 关键：先刷新索引，见下
sudo apt-get install -y flameshot
flameshot --version          # Flameshot v12.1.0 (Debian 12.1.0-2build2)
```

**安装中遇阻：ESM 源里的 Qt5 包 404**

`ubuntu-esm-apps` 源（`https://esm.ubuntu.com/apps/ubuntu`）的索引可能过期，候选版本指向服务端已删除的文件，报错类似：

```text
E: 无法下载 https://esm.ubuntu.com/apps/ubuntu/pool/main/q/qtbase-opensource-src/libqt5core5t64_5.15.13+dfsg-1ubuntu1+esm2_arm64.deb  404  Not Found
```

处理顺序：

1. **首选**：`sudo apt-get update` 刷新索引后重装。2026-12-08 在 `cube-f22b` 上即是如此解决，装到的 Qt5 版本为 `5.15.13+dfsg-1ubuntu1+esm3`，ESM 源保持启用、无需改动。用脚本时这一条会自动完成：`install_flameshot.py apply` 首次安装遇 404 会打 `首次安装遇到 404，刷新 apt 索引后重试` 并自动重试（2026-12-08 在 `cube-0137` 实测通过），手工执行时才需要自己先 `apt-get update`。
2. 若刷新后仍 404，再临时禁用该源，装完立即恢复：

```bash
sudo mv /etc/apt/sources.list.d/ubuntu-esm-apps.sources /tmp/ubuntu-esm-apps.sources.bak
sudo apt-get install -y flameshot
sudo mv /tmp/ubuntu-esm-apps.sources.bak /etc/apt/sources.list.d/ubuntu-esm-apps.sources
```

> 这是 apt 源维护状态问题，与 Flameshot 本身无关；恢复源后不要全量 `apt upgrade` 去拉那个 404 版本。

### 3.2 命令行验证截图是否可用

```bash
flameshot full --path /tmp/test_full.png
file /tmp/test_full.png     # PNG image data, 1732 x 905（尺寸应与当前分辨率一致）
```

全屏直存成功，说明应用对当前 X 会话的抓屏正常。

再验证“框选 + 另存为”整条链路：

1. `flameshot gui` 启动框选界面；
2. 拖动选择区域后出现标注工具栏；
3. `Ctrl+S` 弹出 Qt 保存对话框（默认目录 `~/Pictures`，默认文件名带时间戳）；
4. 确认保存后文件落盘，尺寸与所选区域一致（`cube-fe5e` 实测 601×451）。

### 3.3 修正桌面启动入口

Flameshot 自带的主桌面项 `Exec=flameshot`，作用是**驻留系统托盘**（图标的快捷菜单里才有“进行截图”）。是否看得到托盘取决于 AppIndicator 扩展：

```bash
gnome-extensions list --enabled | grep -i indicator
```

- `cube-fe5e`：无输出，托盘图标不可见，不改入口就等于“点了没反应”。
- `cube-f22b`：`ubuntu-appindicators@ubuntu.com` 已启用，能看到托盘；仍建议写覆盖项，让点击图标直接进入框选。

写**用户级覆盖项**（同名 ID 覆盖 `/usr/share/applications/org.flameshot.Flameshot.desktop`，且不受软件包升级影响）：

```bash
cat > ~/.local/share/applications/org.flameshot.Flameshot.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=截图（Flameshot）
GenericName=截图工具
Comment=手工框选截图，可标注并另存为文件
Exec=flameshot gui
Icon=org.flameshot.Flameshot
Terminal=false
Categories=Graphics;
Keywords=screenshot;capture;snip;截图;截屏;
StartupNotify=false
Actions=full;config;

[Desktop Action full]
Name=全屏截图
Exec=flameshot full

[Desktop Action config]
Name=首选项
Exec=flameshot config
EOF

desktop-file-validate ~/.local/share/applications/org.flameshot.Flameshot.desktop
update-desktop-database ~/.local/share/applications
```

校验通过后，应用面板入口为「截图（Flameshot）」，右键还带「全屏截图」「首选项」。

### 3.4 配置全局快捷键

`custom-keybindings` 是**列表**，直接 `set` 成单元素数组会清掉用户已有的自定义快捷键。先读、合并、再写：

```bash
BASE=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/flameshot/
python3 - "$BASE" <<'PY'
import ast, subprocess, sys
base = sys.argv[1]
key = 'org.gnome.settings-daemon.plugins.media-keys'
cur = ast.literal_eval(subprocess.run(['gsettings', 'get', key, 'custom-keybindings'],
                                      capture_output=True, text=True).stdout.strip())
if base not in cur:
    cur.append(base)
subprocess.run(['gsettings', 'set', key, 'custom-keybindings', str(cur)])
PY

gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE name 'Flameshot 截图'
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE command 'flameshot gui'
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE binding '<Primary><Alt>s'
```

读回确认：

```bash
gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings
gsettings get org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE binding
# '<Primary><Alt>s'
gsettings get org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE command
# 'flameshot gui'
```

`binding` 必须是 GTK 加速器格式（`<Primary><Alt>s`），写成 `Ctrl+Alt+S` 会被判为无效绑定，见 4.2。

### 3.5 部署后验证

| 验证项 | 方法 | 结果 |
|---|---|---|
| 全屏截屏 | `flameshot full --path /tmp/a.png` | 成功，尺寸等于屏幕分辨率 |
| 框选 + 另存为 | `flameshot gui` → 拖选 → `Ctrl+S` → 保存 | 成功，尺寸与选区一致 |
| 应用入口 | 应用面板点「截图（Flameshot）」 | 直接进入框选界面（全屏覆盖窗口） |
| 快捷键 | 按下 `Ctrl+Alt+S` | `flameshot gui` 被拉起，覆盖窗口与屏幕同尺寸，`Esc` 正常退出 |
| 快捷键抓取 | `journalctl --user -b \| grep -i "Failed to grab accelerator"` | 无输出 |
| 退出清理 | 框选界面按 `Esc` | 进程正常退出，无残留 |

## 四、遇到的问题与处理

### 4.1 gnome-screenshot 图形界面静默退出（不要一律卸载）

GNOME 46 对 `org.gnome.Shell.Screenshot` D-Bus 调用做了限制，第三方进程调用会被拒绝：

```bash
gdbus call --session --dest org.gnome.Shell.Screenshot --object-path /org/gnome/Shell/Screenshot \
  --method org.gnome.Shell.Screenshot.Screenshot true false /tmp/x.png
# Error: GDBus.Error:org.freedesktop.DBus.Error.AccessDenied: Screenshot is not allowed
```

表现：`gnome-screenshot -i` 能弹出对话框，但点「Take Screenshot」后进程直接退出、无预览、无文件。命令行 `gnome-screenshot -f <file>` 仍能直存。

卸载前先查反向依赖：

```bash
apt-cache rdepends --installed gnome-screenshot
```

`cube-f22b` 上输出包含 `nvidia-system-station` 与 `nvidia-system-station-apps`，`apt-get remove gnome-screenshot` 会连带卸载它们，**因此该机保留 `gnome-screenshot`**。`cube-fe5e` 无此依赖，才做了卸载。

结论：默认截图走 Flameshot；`gnome-screenshot` 是否卸载看本机反向依赖，不要照搬另一台的结论。

### 4.2 快捷键配置后不生效

现象：设置后按键无反应，日志报：

```text
gsd-media-keys: Failed to grab accelerator for keybinding custom:/org/.../flameshot/
```

根因：自定义快捷键的 `binding` 必须是 **GTK 加速器格式**，`Ctrl+Alt+S` 这种写法解析失败（等同于无效绑定），必须写成 `<Primary><Alt>s`。

另一个坑：`gsettings set ... custom-keybindings "['$BASE']"` 覆盖列表会清掉用户已有快捷键；按 3.4 的合并写法处理。

排查时可用系统自带绑定反向验证抓键机制是否正常：

```bash
gsettings get org.gnome.settings-daemon.plugins.media-keys terminal   # ['<Primary><Alt>t']
```

### 4.3 托盘图标不可见

未启用 AppIndicator 扩展时，任何依赖 StatusNotifier 的托盘应用都不会显示图标（`cube-fe5e` 即如此）。这种情况**不要**从托盘角度使用 Flameshot，统一走 3.3 的桌面项覆盖 + 3.4 的快捷键。`cube-f22b` 已启用扩展，托盘可用，但入口仍保持覆盖项，两台操作一致。

### 4.4 运维操作提醒

清理进程时不要用 `pkill -f "flameshot gui"` 这类模式：`-f` 匹配整条命令行，会命中执行该命令的 shell 自身（首次部署时曾导致 shell 被 `SIGTERM`）。应使用精确进程名：

```bash
pkill -x flameshot
```

### 4.5 默认保存与复制参数

需要固定保存目录、复制后自动关闭等行为时，可直接写 `~/.config/flameshot/flameshot.ini`（`cube-f22b` 使用了以下取值，效果与图形「首选项」一致）：

```ini
[General]
savePath=/home/<用户>/Pictures
saveAsFileExtension=png
saveAfterCopy=true
showStartupLaunchMessage=false
```

注意两点：

- `savePath` 是**绝对路径**，换用户或换目录时同步改，不要写死别人的家目录。
- **不要设置 `copyPath`**。Flameshot 12.1 下写入该键后，启动会报 `flameshot: error: Unrecognized setting: 'copyPath'`，且 `flameshot full` 会卡住不返回（2026-12-08 在 `cube-f22b` 实测）；删掉该键即恢复。复制到剪贴板用框选界面的 `Ctrl+C`。

排查方法：先看 `~/.config/flameshot/flameshot.ini` 有没有 `copyPath`，有就删除；也可直接跑 `python3 scripts/workstation/install_flameshot.py apply`，脚本会自动清理并给出提示。注意 Flameshot 会把这句错误写进剪贴板，容易被误当成外部告警。

## 五、日常使用

| 操作 | 方式 |
|---|---|
| 框选截图 | `Ctrl+Alt+S`，或应用面板「截图（Flameshot）」 |
| 全屏截图 | 右键应用图标 →「全屏截图」，或 `flameshot full` |
| 保存文件 | 框选后工具栏按 `Ctrl+S`，弹出“另存为”对话框（默认 `~/Pictures`） |
| 复制到剪贴板 | 框选后按 `Ctrl+C` |
| 取消 | `Esc` |
| 标注 | 框选后工具栏提供画笔、箭头、矩形、圆形、文字、马赛克、序号等 |
| 系统自带 | `PrtScr` 仍由 GNOME Shell 处理，存 `~/Pictures/Screenshots` |

命令行直存示例：

```bash
flameshot full --path ~/Pictures/full.png
flameshot screen --path ~/Pictures/screen.png
```

如需修改默认保存目录：应用面板「首选项」→ General → 保存路径。

## 六、回滚

优先用脚本预演并执行，手工步骤在其后：

```bash
python3 scripts/workstation/install_flameshot.py rollback --dry-run
python3 scripts/workstation/install_flameshot.py rollback                    # 撤销快捷键与桌面项
python3 scripts/workstation/install_flameshot.py rollback --remove-package --autoremove --purge-config
```

手工回滚：

```bash
# 删除快捷键（只摘掉 flameshot 这一条，保留其他自定义快捷键）
BASE=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/flameshot/
python3 - "$BASE" <<'PY'
import ast, subprocess, sys
base = sys.argv[1]
key = 'org.gnome.settings-daemon.plugins.media-keys'
cur = ast.literal_eval(subprocess.run(['gsettings', 'get', key, 'custom-keybindings'],
                                      capture_output=True, text=True).stdout.strip())
cur = [p for p in cur if p != base]
subprocess.run(['gsettings', 'set', key, 'custom-keybindings', str(cur)])
PY
gsettings reset-recursively org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE

# 删除用户级桌面项
rm -f ~/.local/share/applications/org.flameshot.Flameshot.desktop
update-desktop-database ~/.local/share/applications

# 卸载应用
sudo apt-get remove -y flameshot
sudo apt-get autoremove -y    # 清理随之安装的 Qt5 依赖
```

## 七、变更文件清单

| 路径 | 类型 | 说明 |
|---|---|---|
| `/usr/bin/flameshot` | 新增（apt） | Flameshot 12.1.0 主程序 |
| `~/.local/share/applications/org.flameshot.Flameshot.desktop` | 新增 | 用户级桌面项覆盖，点击即框选，附带动作 |
| dconf：`org.gnome.settings-daemon.plugins.media-keys` | 修改 | 自定义快捷键列表**新增** `.../custom-keybindings/flameshot/`，原有条目保留 |
| `~/.config/flameshot/flameshot.ini` | 新增（可选） | 保存路径、复制路径、复制后保存等默认项 |
| `/etc/apt/sources.list.d/ubuntu-esm-apps.sources` | 未改动 | `cube-f22b` 仅靠 `apt-get update` 解决 404；若曾临时移动须恢复原状 |
| `gnome-screenshot` 软件包 | 按机处理 | `cube-f22b` 因 `nvidia-system-station(-apps)` 依赖而保留；`cube-fe5e` 已卸载 |
