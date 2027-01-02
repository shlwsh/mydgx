# Clash Verge 打开后没有主界面（WebKit 渲染进程缺失）处理记录

- 主机：`cube-0137`（Ubuntu 24.04，aarch64，xrdp + X11，`DISPLAY=:10.0`）
- 日期：2026-12-22
- 软件：Clash Verge Rev 2.5.8（`/usr/bin/clash-verge`，Tauri + WebKitGTK）
- 现象：点击桌面图标后看不到 Clash Verge 主界面；进程仍在，托盘图标也在，代理核心 `verge-mihomo` 正常运行
- 结论：GUI 主进程长期驻留（本次自 12 月 10 日起），其 `WebKitWebProcess` 渲染子进程已不存在，只剩 `WebKitNetworkProcess`，窗口虽被映射但内容为空。结束 GUI 主进程后重新拉起即可恢复，**不要改配置、不要动 root 的 `clash-verge-service` 和核心**

## 一、定位

1. 看进程树。正常时 `clash-verge` 下面应同时有 `WebKitNetworkProcess` 和 `WebKitWebProcess`；故障时只有前者：

   ```text
   his_test 35712 ... /usr/bin/clash-verge
   his_test 37341 35712 ... /usr/lib/aarch64-linux-gnu/webkit2gtk-4.1/WebKitNetworkProcess
   # 无 WebKitWebProcess
   ```

2. 看窗口状态。`xdotool search --class clash-verge` 能找到窗口，`xwininfo` 显示 `Map State: IsViewable`，`_NET_WM_STATE` 为最大化，说明不是最小化、隐藏到托盘或跑到其它工作区；日志里点击图标也记录了 `[Window] 窗口激活成功`，但截图里只有桌面背景，没有界面内容。
3. 干扰项：日志里 `Silent updater` 下载 v2.6.0 失败（`Invalid encoding in minisign data`）与主界面不显示无关，不要把它当根因。

## 二、修复步骤

以当前桌面用户（`his_test`）执行，不要加 `sudo`，也不要杀 `clash-verge-service` 或 `verge-mihomo`：

```bash
# 1. 确认故障进程 PID（此时只有 GUI 进程和 root 的 service/核心）
pgrep -af 'clash-verge|verge-mihomo'
ps --ppid <clash-verge PID> -o pid,stat,cmd   # 确认缺少 WebKitWebProcess

# 2. 结束 GUI 主进程
kill -TERM <clash-verge PID>

# 3. 以桌面会话环境重新拉起（放后台，脱离当前 shell）
cd /home/his_test
setsid nohup env DISPLAY=:10.0 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
  XDG_RUNTIME_DIR=/run/user/1000 \
  /usr/bin/clash-verge >/tmp/opencode/clash-verge-relaunch.log 2>&1 < /dev/null &
```

说明：结束 GUI 后 `clash-verge-service` 会停止当前核心（日志提示 `Service no longer tracks a core for this owner`），所以第 3 步要尽快执行；新 GUI 会重新让服务拉起核心，代理端口随之恢复。

## 三、验证

1. 新 GUI 进程下有 `WebKitWebProcess` 与 `WebKitNetworkProcess` 两个子进程，核心 `verge-mihomo` 已重新启动，`7890` 端口在监听。
2. 桌面截图中已能看到 Clash Verge 侧栏（首页、代理、订阅、连接、规则、日志、测试、设置）和首页打点/规则卡片。
3. 代理与核心接口正常：

   ```bash
   curl -s --max-time 8 -x http://127.0.0.1:7890 -o /dev/null -w '%{http_code}\n' https://www.google.com/generate_204
   # 204
   curl -s --unix-socket /run/clash-verge-service/users/1000/verge-mihomo.sock http://localhost/version
   # {"meta":true,"version":"v1.19.32"}
   ```

4. 若仍看不到窗口，再点击一次桌面图标或托盘图标；新进程启动时可能先进入轻量模式，点击后日志会出现 `正在退出轻量模式` / `新窗口创建成功`。

## 四、经验

- “打开应用没界面”先看 WebKit 子进程是否齐全，再判断窗口是否被隐藏；进程在、窗口 `IsViewable`、日志说激活成功，但缺少 `WebKitWebProcess`，就是渲染器早已退出，重启 GUI 即可。
- 只杀用户态 `/usr/bin/clash-verge`，不要用会连带匹配 root 服务的 `pkill -f clash`；root 的 `clash-verge-service` 是独立服务。
- 重启后无需重新登录系统，也不需要删除 `singleton-instance.lock`、`window_state.json` 或 `WebKitCache`。
