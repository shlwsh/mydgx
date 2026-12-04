# 本机截图工具（Flameshot）部署说明 v1.0

- 部署主机：`cube-fe5e`（NODE123，Ubuntu 24.04.4 LTS，aarch64，GNOME 46.0，XRDP 远程 X11 会话 `:10`）
- 部署日期：2026-12-04
- 目标：提供可**手工框选/全屏截图、标注后另存为文件**的桌面应用，并支持全局快捷键
- 当前屏幕分辨率：1600×833（随 XRDP 客户端连接变化，部署时曾为 1864×829）

## 一、结论速览

| 项目 | 方案 | 说明 |
|---|---|---|
| 截图应用 | **Flameshot 12.1.0**（`noble/universe`，来自清华归档源） | 支持框选、标注、保存/另存为、复制 |
| 启动入口 | 用户级 desktop 覆盖项 | 默认启动项是“驻留托盘”，本机看不到托盘图标，改为点击即框选 |
| 全局快捷键 | `Ctrl+Alt+S` → `flameshot gui` | 写入 GNOME 自定义快捷键（dconf），重启会话仍有效 |
| 放弃的方案 | `gnome-screenshot` 41.0 | GNOME 46 拒绝其 Shell 截图 D-Bus 调用，图形界面点“Take Screenshot”后静默退出 |

系统自带的 `PrtScr`（GNOME Shell 内建截图，保存到 `~/Pictures/Screenshots`）未做改动，与 Flameshot 并存。

## 二、环境与前置检查

```bash
cat /etc/os-release          # Ubuntu 24.04.4 LTS
uname -m                     # aarch64
echo $XDG_SESSION_TYPE       # x11
echo $DISPLAY                # :10.0（XRDP 会话）
xdpyinfo | grep dimensions   # 确认 X 会话可访问、拿到当前分辨率
```

前置盘点结论：

- 本机无 `flameshot`、`gnome-screenshot`、`scrot`、`maim`；
- 已有 `xfce4-screenshooter`，但其界面与 GNOME 46 集成一般，不作为主方案；
- 桌面为 XRDP + GNOME on X11，**不是 Wayland**，第三方抓屏工具可直接走 X11 截屏。

## 三、部署步骤

### 3.1 安装 Flameshot

```bash
sudo apt-get install -y flameshot
# 校验
flameshot --version     # Flameshot v12.1.0 (Debian 12.1.0-2build2)
```

本机 apt 源已配置清华镜像（`mirrors.tuna.tsinghua.edu.cn/ubuntu-ports`），安装包来自 `noble/universe`。

**安装中遇阻：ESM 源里的 Qt5 包 404**

`ubuntu-esm-apps` 源（`https://esm.ubuntu.com/apps/ubuntu`）给出的候选版本为 `5.15.13+dfsg-1ubuntu1+esm1`，但该文件在服务端已不存在，报错类似：

```text
E: Failed to fetch https://esm.ubuntu.com/apps/ubuntu/pool/main/q/qtbase-opensource-src/libqt5gui5t64_5.15.13+dfsg-1ubuntu1+esm1_arm64.deb  404  Not Found
```

处理方式：临时禁用该源，改从归档源装同一版本的 Qt5，装完**立即恢复**源文件：

```bash
sudo mv /etc/apt/sources.list.d/ubuntu-esm-apps.sources /tmp/ubuntu-esm-apps.sources.bak
sudo apt-get install -y flameshot
sudo mv /tmp/ubuntu-esm-apps.sources.bak /etc/apt/sources.list.d/ubuntu-esm-apps.sources
```

> 注意：这是 apt 源维护状态问题，与 Flameshot 本身无关；恢复源后不要再全量 `apt upgrade` 拉到该 404 版本即可。

### 3.2 命令行验证截图是否可用

```bash
flameshot full --path /tmp/test_full.png
file /tmp/test_full.png     # PNG image data, 1864 x 829（当时分辨率）
```

全屏直存成功，说明应用对当前 X 会话的抓屏正常。

再验证“框选 + 另存为”整条链路：

1. `flameshot gui` 启动框选界面；
2. 拖动选择区域后出现标注工具栏；
3. `Ctrl+S` 弹出 Qt 保存对话框（默认目录 `~/Pictures`，默认文件名带时间戳）；
4. 确认保存后文件落盘，尺寸与所选区域一致（实测 601×451）。

### 3.3 修正桌面启动入口

Flameshot 自带的主桌面项 `Exec=flameshot`，作用是**驻留系统托盘**（图标的快捷菜单里才有“进行截图”）。本机 GNOME 46 默认未启用 AppIndicator 托盘扩展：

```bash
gnome-extensions list --enabled | grep -i indicator   # 无输出
```

因此从应用面板启动只会留下一个看不见的托盘进程，用户会以为应用没反应。处理方式：写**用户级覆盖项**（同名 ID 覆盖 `/usr/share/applications/org.flameshot.Flameshot.desktop`，且不受软件包升级影响），让点击图标直接进入框选界面：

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

```bash
BASE=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/flameshot/
gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "['$BASE']"
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE name 'Flameshot 截图'
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE command 'flameshot gui'
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE binding '<Primary><Alt>s'
```

读回确认：

```bash
gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings
# ['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/flameshot/']
gsettings get org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$BASE binding
# '<Primary><Alt>s'
```

### 3.5 部署后验证

| 验证项 | 方法 | 结果 |
|---|---|---|
| 全屏截屏 | `flameshot full --path /tmp/a.png` | 成功，尺寸等于屏幕分辨率 |
| 框选 + 另存为 | `flameshot gui` → 拖选 → `Ctrl+S` → 保存 | 成功，实测 601×451，内容与选区一致 |
| 应用入口 | 应用面板点「截图（Flameshot）」 | 直接进入框选界面（全屏覆盖窗口） |
| 快捷键 | 模拟按下 `Ctrl+Alt+S` | `flameshot gui` 被拉起，覆盖窗口与屏幕同尺寸，`Esc` 正常退出 |
| 退出清理 | 框选界面按 `Esc` | 进程正常退出，无残留 |

## 四、遇到的问题与处理

### 4.1 gnome-screenshot 图形界面静默退出（已弃用）

GNOME 46 对 `org.gnome.Shell.Screenshot` D-Bus 调用做了限制，第三方进程调用会被拒绝：

```bash
gdbus call --session --dest org.gnome.Shell.Screenshot --object-path /org/gnome/Shell/Screenshot \
  --method org.gnome.Shell.Screenshot.Screenshot true false /tmp/x.png
# Error: GDBus.Error:org.freedesktop.DBus.Error.AccessDenied: Screenshot is not allowed
```

表现：`gnome-screenshot -i` 能弹出对话框，但点「Take Screenshot」后进程直接退出、无预览、无文件。命令行 `gnome-screenshot -f <file>` 仍能直存，但已无必要。

结论：卸载 `gnome-screenshot`，避免应用面板里留一个“点了没反应”的入口。GNOME 自带的 `PrtScr` 属于 Shell 内部调用，不受此限制。

### 4.2 快捷键配置后不生效

现象：设置后按键无反应，日志报：

```text
gsd-media-keys: Failed to grab accelerator for keybinding custom:/org/.../flameshot/
```

根因：自定义快捷键的 `binding` 必须是 **GTK 加速器格式**，`Ctrl+Alt+S` 这种写法解析失败（等同于无效绑定），必须写成 `<Primary><Alt>s`。改成该格式后立即生效，日志也不再报错。

排查时可用系统自带绑定反向验证抓键机制是否正常：

```bash
gsettings get org.gnome.settings-daemon.plugins.media-keys terminal   # ['<Primary><Alt>t']
```

### 4.3 托盘图标不可见

本机未启用 AppIndicator 扩展，任何依赖 StatusNotifier 的托盘应用都不会显示图标。因此**不要**从托盘角度使用 Flameshot，统一走 3.3 的桌面项覆盖 + 3.4 的快捷键。

### 4.4 运维操作提醒

清理进程时不要用 `pkill -f "flameshot gui"` 这类模式：`-f` 匹配整条命令行，会命中执行该命令的 shell 自身（本次部署中曾导致 shell 被 `SIGTERM`）。应使用精确进程名：

```bash
pkill -x flameshot
```

## 五、日常使用

| 操作 | 方式 |
|---|---|
| 框选截图 | `Ctrl+Alt+S`，或应用面板「截图（Flameshot）」 |
| 全屏截图 | 右键应用图标 →「全屏截图」，或 `flameshot full` |
| 保存文件 | 框选后工具栏按 `Ctrl+S`，弹出“另存为”对话框（默认 `~/Pictures`） |
| 复制到剪贴板 | 框选后按 `Ctrl+C` |
| 取消 | `Esc` |
| 标注 | 框选后工具栏提供画笔、箭头、矩形、圆形、文字、马赛克、序号等 |

命令行直存示例：

```bash
flameshot full --path ~/Pictures/full.png
flameshot screen --path ~/Pictures/screen.png
```

如需修改默认保存目录：应用面板「首选项」→ General → 保存路径。

## 六、回滚

```bash
# 删除快捷键
BASE=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/flameshot/
gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "[]"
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
| dconf：`org.gnome.settings-daemon.plugins.media-keys` | 修改 | 新增自定义快捷键项 `.../custom-keybindings/flameshot/` |
| `/etc/apt/sources.list.d/ubuntu-esm-apps.sources` | 临时移动后恢复 | 安装期间规避 ESM 404，现为原状 |
| `gnome-screenshot` 软件包 | 安装后卸载 | 因 GNOME 46 限制不可用，避免误导入口 |
