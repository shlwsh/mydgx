# 本机 MP4 播放器（VLC）安装说明

- 版本：v1.0
- 日期：2026-12-25
- 主机：`cube-fe5e`（Node123，Ubuntu 24.04.4 LTS，aarch64，XRDP + GNOME on X11）

## 一、背景与结论

- 本机已预装 GNOME Videos（`totem 43.0`），但缺少 `gstreamer1.0-libav` 等 H.264 解码插件，`video/mp4` 默认关联到 totem 时无法正常播放常见 H.264 MP4。
- 安装 **VLC 3.0.20**（`vlc 3.0.20-3ubuntu0.1~esm2`，来自 Ubuntu ESM 源），自带 libavcodec 解码插件，支持 H.264/H.265 MP4；保留 totem 不卸载。
- 将 `video/mp4` 默认应用切换为 `vlc.desktop`，双击 MP4 即用 VLC 打开。

## 二、一键脚本

```bash
python3 scripts/workstation/install_mp4_player.py check          # 只读检查
python3 scripts/workstation/install_mp4_player.py apply --dry-run # 预演
python3 scripts/workstation/install_mp4_player.py apply          # 安装 VLC + 设默认关联
python3 scripts/workstation/install_mp4_player.py verify         # 版本、插件、默认关联、样本解码
python3 scripts/workstation/install_mp4_player.py rollback --remove-package
```

脚本说明：

- sudo 口令按 `LOCAL_SUDO_PASS` → `NODE123_RDP_PASS` → `SSH_NODE123_PASS` 从环境变量 / 根目录 `.env` 读取，不写死在代码里。
- `apply` 遇 APT 索引过期（404 / Failed to fetch）会自动 `apt-get update` 后重试（本次首次安装即触发）。
- `verify` 默认用 `~/Downloads/Mori-Demo.mp4` 做无界面解码测试（可用 `--sample` 指定其他 MP4）。

## 三、本次执行结果

- 安装版本：`3.0.20-3ubuntu0.1~esm2`；`/usr/bin/vlc` 可用。
- 解码插件：`/usr/lib/aarch64-linux-gnu/vlc/plugins/codec/` 下 libavcodec 插件存在。
- 默认关联：`xdg-mime query default video/mp4` 返回 `vlc.desktop`；`gio mime video/mp4` 默认应用为 `vlc.desktop`，totem 保留为可选项。
- 样本解码：`cvlc -I dummy --vout=dummy --aout=dummy --play-and-exit --run-time=2 /home/bot/Downloads/Mori-Demo.mp4` 返回 0，验收通过。

## 四、手工步骤与回滚

```bash
# 安装（ESM 源 404 时先 apt-get update 再装）
sudo apt-get update
sudo apt-get install -y vlc
vlc --version
xdg-mime default vlc.desktop video/mp4
gio mime video/mp4 vlc.desktop
xdg-mime query default video/mp4      # 期望 vlc.desktop

# 回滚到 GNOME Videos（totem 仍在）
xdg-mime default org.gnome.Totem.desktop video/mp4
gio mime video/mp4 org.gnome.Totem.desktop
# 可选卸载 VLC
sudo apt-get remove -y vlc
```

## 五、注意点

- 本机 APT 的 `ubuntu-esm-*` 源索引偶发过期，装包报 404 / Failed to fetch 时先 `apt-get update`，不要急着禁用源。
- 只改用户级 `~/.config/mimeapps.list`（`xdg-mime default` / `gio mime` 写入），无需动系统级配置；不影响 totem 及其他播放器保留。
- 与播放器无关的网络/代理与图标自愈见 `docs-md/workstation/故障处理记录_20261217_cube-fe5e_无线频繁漫游与Clash-fake-ip段冲突.md`。
