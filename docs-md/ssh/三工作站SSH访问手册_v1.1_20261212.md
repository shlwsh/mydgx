# 三工作站 SSH 访问手册

- 版本：v1.1
- 日期：2026-12-12
- 取代：`docs-md/archive/docs-md/ssh/Node123-SSH连接说明.md`
- 本次变更：在原 Node123 单机说明上扩展为 Node70 / Node159 / Node123 三节点统一入口；补充管理网、Tailscale、高速口与账号分工。

本文说明本机通过 SSH 访问三台工作站的方式。登录口令、私钥内容不写入仓库，一律从项目根目录 `.env` 或本机 `~/.ssh` 读取。

> 反向访问（节点访问本机 Windows SSH）见 `docs-md/ssh/48节点-shl-work-SSH访问说明_v1.0_20261128.md`。  
> 远程桌面（RDP）见 `docs-md/remote-desktop/工作站远程桌面连接与运维使用手册_v4.4_20261217.md`；残留会话修复见 `docs-md/remote-desktop/Node123远程桌面修复技巧手册_v1.2_20261216.md`。本文只覆盖 SSH。

## 1. 节点对照

日常口头名与脚本别名对照如下。口令键名指向 `.env`，不要把真实口令抄进命令或文档。

| 口头名 | 脚本 / 常用别名 | 主机名 | 管理 IP | Tailscale IP | 高速口 IP | SSH 默认账号 | `.env` 口令键 | 推荐认证 |
|---|---|---|---|---|---|---|---|---|
| Node70 / Node0 | `node70` / `node0` | `cube-f22b` | `172.19.50.70` | `100.67.107.19` | `192.168.100.10` | `winbot` | `SSH_NODE0_PASS` | 口令；有密钥则优先密钥 |
| Node159 / Node1 | `node159` / `node1` | `cube-0137` | `172.19.49.159` | `100.103.250.108` | `192.168.100.11` | 运维 `dgxdeploy` | `SSH_OPS_PASS` | 私钥 `SSH_OPS_KEY_PATH`（默认 `~/.ssh/dgx_deepseek_v4_ed25519`） |
| Node123 | `node123` | `cube-fe5e` | `172.19.51.123` | `100.79.120.65` | — | `bot` | `SSH_NODE123_PASS` | 私钥 `~/.ssh/node123_ed25519` |

补充说明：

- Node159 的远程桌面默认账号是 `his_test`（`.env`：`NODE1_RDP_USER` / `SSH_NODE1_PASS`），与运维 SSH 账号 `dgxdeploy` 不同。需要 sudo 运维优先走 `dgxdeploy` + 运维私钥。
- Node123 的 SSH 口令与 RDP 口令是两套凭据（`SSH_NODE123_PASS` / `NODE123_RDP_PASS`），不可混用。
- 高速口 `192.168.100.0/24` 仅 Node70↔Node159 直连；普通管理机通常无该网卡，需经 Node70 跳板，见第 4 节。

## 2. 通道优先级

| 优先级 | 通道 | 适用 |
|---|---|---|
| 1 | 管理网 `172.19.48.0/22` | 人在 `WN-Office` 同一办公网 |
| 2 | Tailscale `100.x` | 离开办公网，或管理网漂移 / 掉线 |
| 3 | 高速口（经 Node70 跳板） | 仅 Node159；管理网与 Tailscale 都不可达时兜底 |

人在办公网时优先管理网，少一跳。离开办公网时用 Tailscale 别名（下文 `node70-ts` / `node159-ts` / `node123-ts`）。

## 3. 本机 SSH 配置

私钥与 `~/.ssh/config` 只留在本机用户目录，不要复制进项目或提交 Git。Windows 路径一般为 `%USERPROFILE%\.ssh\`。

推荐写入用户级 `~/.ssh/config`（口令不写在此文件）：

```sshconfig
Host node70 node0
    HostName 172.19.50.70
    User winbot
    ServerAliveInterval 30
    ServerAliveCountMax 6

Host node70-ts node0-ts
    HostName 100.67.107.19
    User winbot
    ServerAliveInterval 30
    ServerAliveCountMax 6

Host node159 node1
    HostName 172.19.49.159
    User dgxdeploy
    IdentityFile ~/.ssh/dgx_deepseek_v4_ed25519
    IdentitiesOnly yes
    ServerAliveInterval 30
    ServerAliveCountMax 6

Host node159-ts node1-ts
    HostName 100.103.250.108
    User dgxdeploy
    IdentityFile ~/.ssh/dgx_deepseek_v4_ed25519
    IdentitiesOnly yes
    ServerAliveInterval 30
    ServerAliveCountMax 6

Host node123
    HostName 172.19.51.123
    User bot
    IdentityFile ~/.ssh/node123_ed25519
    IdentitiesOnly yes
    ServerAliveInterval 30
    ServerAliveCountMax 6

Host node123-ts
    HostName 100.79.120.65
    User bot
    IdentityFile ~/.ssh/node123_ed25519
    IdentitiesOnly yes
    ServerAliveInterval 30
    ServerAliveCountMax 6
```

若 Node70 也改用密钥登录，在对应 `Host` 段增加 `IdentityFile`，并把公钥写入远端 `winbot` 的 `~/.ssh/authorized_keys`。

## 4. 日常连接

### 4.1 一键别名

```powershell
ssh node70
ssh node159
ssh node123
```

离开办公网：

```powershell
ssh node70-ts
ssh node159-ts
ssh node123-ts
```

### 4.2 显式地址（不依赖别名）

```powershell
# Node70
ssh winbot@172.19.50.70
ssh winbot@100.67.107.19

# Node159（运维账号 + 私钥）
ssh -i $env:USERPROFILE\.ssh\dgx_deepseek_v4_ed25519 dgxdeploy@172.19.49.159
ssh -i $env:USERPROFILE\.ssh\dgx_deepseek_v4_ed25519 dgxdeploy@100.103.250.108

# Node123
ssh -i $env:USERPROFILE\.ssh\node123_ed25519 bot@172.19.51.123
ssh -i $env:USERPROFILE\.ssh\node123_ed25519 bot@100.79.120.65
```

### 4.3 非交互检查

```powershell
ssh -o BatchMode=yes -o ConnectTimeout=8 node70 "hostname"
ssh -o BatchMode=yes -o ConnectTimeout=8 node159 "hostname"
ssh -o BatchMode=yes -o ConnectTimeout=8 node123 "hostname"
```

成功时主机名应分别为 `cube-f22b`、`cube-0137`、`cube-fe5e`。

### 4.4 经 Node70 跳板到 Node159 高速口

管理网与 Tailscale 都不可达，且本机无 `192.168.100.0/24` 网卡时：

```powershell
ssh -J winbot@172.19.50.70 -i $env:USERPROFILE\.ssh\dgx_deepseek_v4_ed25519 dgxdeploy@192.168.100.11
```

或在 `~/.ssh/config` 为 `node159-fabric` 配置 `ProxyJump node70`。

## 5. Cursor / Remote-SSH

1. 本机 Cursor 设置中指定 OpenSSH 路径（Windows 常见为 `C:\Windows\System32\OpenSSH\ssh.exe`），否则会出现 `'ssh' is not recognized`。
2. `Ctrl+Shift+P` → **Remote-SSH: Connect to Host** → 选 `node70` / `node159` / `node123`（或对应 `-ts` 别名）。
3. 远端平台按 Linux 配置；Node 均为 `aarch64`。
4. 第一次连接会在远端下载 Cursor Server，需等待完成。

平台映射示例（用户设置，勿提交仓库）：

```json
{
  "remote.SSH.path": "C:\\Windows\\System32\\OpenSSH\\ssh.exe",
  "remote.SSH.remotePlatform": {
    "node70": "linux",
    "node159": "linux",
    "node123": "linux",
    "node70-ts": "linux",
    "node159-ts": "linux",
    "node123-ts": "linux"
  }
}
```

## 6. 密钥安全

- 私钥只保存在本机 `~/.ssh`；不要提交、上传或通过聊天发送。
- 只有公钥写入远端 `~/.ssh/authorized_keys`。
- 登录口令不写入本说明、命令行历史可避免处、仓库文件或截图。
- 在另一台客户端使用密钥认证时，由管理员把该客户端新公钥加入远端；不要复制本机私钥。

## 7. 排错

确认别名实际解析：

```powershell
ssh -G node70 | Select-String '^(hostname|user|identityfile|port) '
ssh -G node159 | Select-String '^(hostname|user|identityfile|port) '
ssh -G node123 | Select-String '^(hostname|user|identityfile|port) '
```

详细握手：

```powershell
ssh -vvv node159
```

| 现象 | 处理 |
|---|---|
| `Permission denied (publickey)` | 核对 `IdentityFile`、用户名、远端 `authorized_keys`；Node159 运维账号是 `dgxdeploy` 不是 `his_test` |
| 连接超时 | 先 ping / 探测 `:22`；确认仍在 `WN-Office`（`172.19.48.0/22`），未漂到访客网；改试 `-ts` 别名 |
| `'ssh' is not recognized` | Cursor / 终端未找到 OpenSSH；补 PATH 或设置 `remote.SSH.path` |
| 管理网通但 Tailscale 慢 | 人在办公网时用管理网别名，不要默认走 DERP 中继 |
| 高速口本机直连失败 | 预期行为；改用 `ProxyJump` 经 Node70 |

项目内连通性巡检（含 RDP，可选）：

```powershell
.\.venv\Scripts\python.exe scripts\rdp_connect.py --node all --check
```
