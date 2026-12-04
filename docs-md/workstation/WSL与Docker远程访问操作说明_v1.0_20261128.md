# 本机 WSL 与 Docker 远程访问及操作说明（v1.0）

> 适用主机：`shl-work`（集群 48 节点，Windows 11 专业版 10.0.26300）
> 编写日期：2026-11-28
> 相关文档：《48节点-shl-work-SSH访问说明_v1.0_20261128.md》（位于项目 `docs-md/ssh/`）

## 1. 架构与现状

```text
远程客户端（Node0 / Node1 / Node123 / Tailscale 设备）
        │  SSH 22（Windows OpenSSH，账号 bot）
        ▼
Windows 侧 docker CLI  D:\Docker\bin\docker.exe (29.10.1)
        │  docker context: wsl-engine
        ▼  tcp://localhost:2375（Windows → WSL2 本地转发）
WSL2 Ubuntu-24.04 内 dockerd (29.1.3, systemd, cgroup v2)
        └── 数据盘：D:\wsl\Ubuntu-24.04\ext4.vhdx
```

| 组件 | 当前配置 |
| --- | --- |
| WSL | 2.7.3.0，Ubuntu 24.04.5 LTS，systemd 已启用 |
| WSL 安装位置 | `D:\wsl\Ubuntu-24.04\ext4.vhdx`（默认用户 `bot`） |
| Docker Engine | `docker.io 29.1.3`（Ubuntu 系统包），overlayfs，`systemctl is-enabled docker` = enabled |
| Docker API | `127.0.0.1:2375`（仅 WSL 回环，经 WSL localhost 转发供 Windows 使用） |
| Windows CLI | `D:\Docker\bin\docker.exe`（29.10.1），已写入系统 PATH |
| Compose | `docker compose v5.8.1`（`%USERPROFILE%\.docker\cli-plugins\docker-compose.exe`） |
| 默认 context | `wsl-engine`（`C:\Users\<用户>\.docker\config.json`，每个 Windows 账号独立） |
| 镜像加速 | `docker.m.daocloud.io`、`docker.1ms.run`、`dockerproxy.net` |
| 启动方式 | 用户 `13403` 登录启动项 → `D:\Docker\start-wsl-docker.vbs` → `/usr/local/bin/wsl-docker-start.sh`（拉起 docker 并保持 WSL 常驻） |
| Windows SSH | OpenSSH_9.5p2，端口 22，运维账号 `bot`（管理员，口令见项目 `.env` 的 `LOCAL_SSH_PASS`） |

## 2. 远程接入方式对比

| 方式 | 是否已配置 | 能力 | 适用场景 |
| --- | --- | --- | --- |
| A. SSH 到 Windows 后操作 Docker | ✅ 已配置并实测 | 完整 Docker 管理（ps/run/compose/logs…） | **推荐**，日常远程运维 |
| B. SSH 端口转发 2375 | ✅ 可直接使用 | 同上，且不在 Windows 上留命令历史 | 客户端已有本地 docker CLI |
| C. 远程管理 WSL 发行版 | ⚠️ 仅限 Windows 账号 `13403` | `wsl` 发行版启停、进入 Shell | 需要改 WSL 系统内部 |
| D. 直接暴露 2375 到网络 | ❌ 未配置，不推荐 | 任意客户端直连 Docker API | 禁止（无认证） |
| E. WSL 内独立 sshd | ❌ 未配置（可选） | 直接登录 Linux | 需要原生 Linux SSH 时评估 |

## 3. 方式 A：SSH 到 Windows 操作 Docker（推荐）

### 3.1 连接

```bash
# 管理网
ssh bot@172.19.48.48

# Tailscale（跨网段首选）
ssh bot@100.100.194.125
```

口令见项目根目录 `.env` 的 `LOCAL_SSH_PASS`，不写入本文档。

### 3.2 直接执行 Docker 命令

`bot` 账号的 PATH 与默认 context 已配好，新 SSH 会话可直接使用：

```bash
ssh bot@100.100.194.125 "docker version"
ssh bot@100.100.194.125 "docker ps"
ssh bot@100.100.194.125 "docker images"
```

或交互式登录后操作：

```bash
ssh bot@100.100.194.125
docker ps
docker run --rm hello-world
```

### 3.3 常用操作示例

```bash
# 查看资源占用
docker stats --no-stream

# 运行并映射端口（容器端口发布在 Windows 侧同样可用）
docker run -d --name web -p 8080:80 nginx:alpine
# 浏览器访问 http://172.19.48.48:8080

# 查看日志 / 进入容器
docker logs -f web
docker exec -it web sh

# Compose 项目
docker compose -f C:/path/to/docker-compose.yml up -d
docker compose -f C:/path/to/docker-compose.yml ps
docker compose -f C:/path/to/docker-compose.yml down

# 清理
docker system df
docker system prune -af
```

### 3.4 限制

`bot` 账号**看不到本机的 WSL 发行版**（WSL 按 Windows 用户注册，`Ubuntu-24.04` 属于 `13403`）：

```text
ssh bot@...  "wsl -l -q"   ->  输出为空
```

因此通过 `bot` 只能操作 Docker，不能执行 `wsl -d Ubuntu-24.04 ...`、不能启停该发行版。需要管理 WSL 本身时见第 5 节。

## 4. 方式 B：SSH 端口转发（不依赖 bot 的 context）

在客户端建立到 Windows 的隧道，本地 2375 即指向本机 dockerd：

```bash
ssh -N -L 2375:localhost:2375 bot@100.100.194.125
```

另开终端，用本地 docker 客户端连接：

```bash
export DOCKER_HOST=tcp://127.0.0.1:2375
docker ps
docker version
```

Windows 客户端同理：

```powershell
ssh -N -L 2375:localhost:2375 bot@172.19.48.48
# 另一个 PowerShell
$env:DOCKER_HOST = "tcp://127.0.0.1:2375"
docker ps
```

> 隧道内的流量经过 SSH 加密，适合不可信网络；用完关闭隧道即可。

## 5. 管理 WSL 发行版本身

WSL 发行版按 Windows 用户注册，只有安装它的账号（`13403`）可见。远程管理 WSL 需以该账号登录 Windows（SSH、RDP 或控制台）：

```powershell
wsl -l -v                          # 查看状态
wsl -d Ubuntu-24.04                # 进入（默认用户 bot）
wsl -d Ubuntu-24.04 -u root        # 以 root 进入
wsl --terminate Ubuntu-24.04       # 停止
wsl --shutdown                     # 停止整个 WSL（会中断 Docker）
```

Docker 的可用性依赖 `13403` 会话中的常驻进程：

- 正常情况下，`13403` 登录后启动项会自动拉起 WSL 与 dockerd，并保持 WSL 常驻；
- 若执行过 `wsl --shutdown`，或机器重启后无人登录 `13403`，则 dockerd 不在线，远程 `docker` 命令会报连接拒绝；
- 恢复方式（需 `13403` 会话）：

```powershell
wscript.exe "D:\Docker\start-wsl-docker.vbs"
# 或
wsl -d Ubuntu-24.04 -u root -e /usr/local/bin/wsl-docker-start.sh
```

> 若需要“无用户登录也能提供 Docker”，需由管理员把启动逻辑做成服务/计划任务（需保存 `13403` 凭据），当前未启用。

## 6. 可选：让 WSL 直接对外提供 SSH（未配置）

如确实需要从其它节点直接登录 Linux（而不是先进 Windows），可评估以下方案，**当前未实施、未验证**：

1. 在 WSL 内安装并启用 sshd（改端口为 2222，避免与 Windows 的 22 冲突）；
2. 在 `%USERPROFILE%\.wslconfig` 开启镜像网络：

```ini
[wsl2]
networkingMode=mirrored
```

3. 重启 WSL，并在 Windows 防火墙放行 TCP/2222；
4. 客户端执行 `ssh -p 2222 <WSL用户>@172.19.48.48`。

风险提示：

- 会新增一个对外 SSH 入口，必须使用密钥登录并限制来源网段；
- `networkingMode=mirrored` 会改变 WSL 网络行为，可能影响现有端口转发与代理配置；
- 变更前保留可用的 Windows SSH 通道，避免失联。

## 7. 端口与地址

| 地址 / 端口 | 用途 | 可达范围 |
| --- | --- | --- |
| `172.19.48.48:22` | Windows OpenSSH（bot） | 管理网 `172.19.48.0/22` |
| `100.100.194.125:22` | Windows OpenSSH（bot） | Tailscale `100.64.0.0/10` |
| `127.0.0.1:2375` | Docker API（WSL 内监听） | 仅本机；Windows 经 WSL 转发访问 |
| 容器发布端口（如 8080） | 容器服务 | 随 Windows 防火墙策略，默认需放行 |
| `2222`（可选） | WSL 内 sshd | 未配置 |

## 8. 安全基线

1. 不要把 `2375` 改为 `0.0.0.0`：该端口无 TLS、无认证，暴露即等于交出管理员权限；
2. 远程跨网段优先 Tailscale，或使用第 4 节的 SSH 隧道；
3. `bot` 是 Windows 管理员且可控制 Docker，口令需改为强口令，后续建议改用公钥登录；
4. 容器发布端口按需最小化，避免把数据库等内部服务直接暴露；
5. 定期检查镜像与容器：`docker ps -a`、`docker images`、`docker system df`；
6. 不要在文档、脚本或命令行中明文传递口令，统一使用 `.env`。

## 9. 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `dial tcp 127.0.0.1:2375: connectex: 拒绝连接` | WSL 未运行或 dockerd 未启动 | 以 `13403` 登录后运行 `wscript.exe "D:\Docker\start-wsl-docker.vbs"` |
| `docker: unknown command: docker compose` | Compose 插件缺失 | 确认 `%USERPROFILE%\.docker\cli-plugins\docker-compose.exe` 存在 |
| `permission denied while trying to connect`（WSL 内） | 用户不在 docker 组 | `sudo usermod -aG docker bot` 后重新登录 |
| 拉取镜像超时 / `connection refused` | Docker Hub 直连被阻断 | 已配置镜像加速；必要时在 `daemon.json` 增加可用镜像源 |
| `wsl -l` 输出为空（SSH 为 bot） | WSL 按用户注册，bot 无该发行版 | 用 `13403` 账号操作 WSL，Docker 命令不受影响 |
| SSH 会话里 `docker` 找不到 | PATH 未生效 | 新开 SSH 会话；或使用完整路径 `D:\Docker\bin\docker.exe` |
| 执行 `wsl --shutdown` 后 Docker 全断 | WSL 整体停止 | 重新执行启动脚本恢复 |

## 10. 验证记录（2026-11-28）

| 检查项 | 方式 | 结果 |
| --- | --- | --- |
| Engine 状态 | `systemctl is-active docker` | active |
| 引擎版本 | `docker version` | Server 29.1.3 |
| Windows CLI | `docker version` | Client 29.10.1 |
| Storage / Cgroup | `docker info` | overlayfs / cgroup v2 |
| 容器运行 | `docker run --rm hello-world` | 成功 |
| Compose | `docker compose version` | v5.8.1 |
| WSL 内普通用户 | `wsl -u bot docker version` | 成功（免 sudo） |
| bot 通过 SSH 使用 Docker | `ssh bot@127.0.0.1 "docker version"` | client/server 正常，context=wsl-engine |
| 跨节点（Tailscale） | Node123 → `100.100.194.125` 执行 `docker version` | server=29.1.3 |
| 跨节点（管理网） | Node123 → `172.19.48.48` 执行 `docker ps` | 正常 |
| WSL 可见性 | bot 执行 `wsl -l -q` | 空（符合按用户注册机制） |
| 冷启动恢复 | `wsl --shutdown` 后运行启动脚本 | 10 秒内恢复，75 秒后仍在线 |

## 11. 变更记录

| 日期 | 版本 | 变更 |
| --- | --- | --- |
| 2026-11-28 | v1.0 | 记录 WSL Ubuntu 24.04 重装、Docker Engine 与 Windows CLI 配置、远程接入方式与验证结果 |
