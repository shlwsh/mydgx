# Chrome WebGL 不可用（xrdp 软件渲染器被 Chromium 屏蔽）处理记录

- 主机：`cube-0137`（Ubuntu 24.04.3，aarch64，xrdp + X11）
- 日期：2026-12-20
- 现象：Google Chrome 157.0.8103.38 中页面提示「此浏览器的 WebGL 功能不可用。请尝试重新启动浏览器或使用其他浏览器」；`canvas.getContext('webgl')` / `webgl2` 均返回 `null`
- 结论：X11 会话由 xrdp 的 Xorg 提供，没有硬件 GL，Chrome 的 GPU 进程实际走 Mesa `llvmpipe`（OpenGL 4.5）软件渲染；Chrome 默认把 `llvmpipe` 列入 GPU 黑名单并屏蔽 WebGL1/WebGL2。启动参数加 `--ignore-gpu-blocklist` 即可恢复 WebGL（走 llvmpipe），无需改系统或驱动

## 一、定位

1. 查看 Chrome GPU 进程日志可见直接原因：

   ```text
   ContextResult::kFatalFailure: WebGL2 blocklisted
   ContextResult::kFatalFailure: WebGL1 blocklisted
   ```

2. 图形会话是 xrdp 启动的 `/usr/lib/xorg/Xorg :10 -config xrdp/xorg.conf`，`nvidia-smi` 显示 `Disp.A Off`，`/dev/dri` 虽存在但 Chrome 未能用上硬件 GL，日志中实际渲染器为 `ANGLE (Mesa, llvmpipe (LLVM 20.1.2 128 bits), OpenGL 4.5)`。
3. 用全新临时 profile 启动 Chrome 并在 about:blank 上检查 `getContext('webgl2')`，结果同样为 `null`，说明不是某个扩展或单次会话异常。

## 二、验证修复参数

用临时 profile 和远程调试端口分别验证：

```bash
google-chrome --user-data-dir=/tmp/opencode/chrometest --no-first-run \
  --remote-debugging-port=9229 --window-size=400,300 --ignore-gpu-blocklist about:blank
```

通过 CDP 在页面执行 WebGL 检测，返回：

```json
{"has":true,"renderer":"ANGLE (Mesa, llvmpipe (LLVM 20.1.2 128 bits), OpenGL 4.5)","version":"WebGL 2.0 (OpenGL ES 3.0 Chromium)"}
```

备选参数 `--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader` 也能恢复 WebGL（SwiftShader 软件渲染），但 llvmpipe 已验证可用且无需额外关闭软件渲染安全限制，优先用 `--ignore-gpu-blocklist`。

## 三、持久化与重启

1. 用户级桌面项覆盖（不改 `/usr/share/applications/` 包文件）：

   ```bash
   cp /usr/share/applications/google-chrome.desktop ~/.local/share/applications/google-chrome.desktop
   sed -i 's|^Exec=/usr/bin/google-chrome-stable %U$|Exec=/usr/bin/google-chrome-stable --ignore-gpu-blocklist %U|; s|^Exec=/usr/bin/google-chrome-stable$|Exec=/usr/bin/google-chrome-stable --ignore-gpu-blocklist|; s|^Exec=/usr/bin/google-chrome-stable --incognito$|Exec=/usr/bin/google-chrome-stable --ignore-gpu-blocklist --incognito|' ~/.local/share/applications/google-chrome.desktop
   update-desktop-database ~/.local/share/applications
   ```

   之后从 Dock / 应用面板启动 Chrome 都会自动带参数。终端手动启动时同样要加 `--ignore-gpu-blocklist`。

2. 重启已有 Chrome 时必须找命令行**完全等于** `/opt/google/chrome/chrome` 的主进程，不能按 `pgrep -x chrome | head -1` 取（子进程 comm 也叫 `chrome`，会误杀 renderer 且旧浏览器仍占着会话）：

   ```bash
   main=""
   for p in $(pgrep -u "$USER" -x chrome); do
     cmd=$(tr '\0' ' ' </proc/$p/cmdline 2>/dev/null)
     [ "$cmd" = "/opt/google/chrome/chrome " ] && main=$p
   done
   kill -TERM "$main"
   ```

   等全部 Chrome 进程退出后，带参数和会话恢复启动：

   ```bash
   nohup google-chrome-stable --ignore-gpu-blocklist --restore-last-session \
     >/tmp/opencode/chrome_relaunch.log 2>&1 &
   ```

   重启前可先把 `~/.config/google-chrome/Default/Sessions` 备份到 `temp/` 或 `/tmp/opencode/`。

## 四、验收

- `pgrep -a -u "$USER" -x chrome | grep -v -- '--type='` 中主进程命令行含 `--ignore-gpu-blocklist`。
- 页面内 WebGL 检测返回非空 context，`renderer` 为 `ANGLE (Mesa, llvmpipe ...)`。
- `python3 scripts/knowhow/knowhow.py check` 通过。
