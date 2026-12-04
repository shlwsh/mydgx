# 48 节点（shl-work）SSH 访问说明（v1.0）

> 适用主机：`shl-work`（Windows 11 专业版，管理网地址 `172.19.48.48`）　编写日期：2026-11-28
> 关联脚本：`scripts/enable_ssh_bot_user.py`、`scripts/check_ssh_server.py`
> 关联文档：《Node123 SSH 连接说明》（本机访问 Node123 的方向相反）

## 1. 概述与当前结论

本机（集群内按管理网末段简称 **48 节点**）已作为 SSH 服务端对外提供远程运维入口，供集群其它节点及 Tailscale 客户端登录并执行管理员操作。

截至 2026-11-28 09:00 的实际状态：

| 项目 | 状态 |
| --- | --- |
| OpenSSH Server | 已安装，`OpenSSH_9.5p2 for Windows`（`C:\Windows\System32\OpenSSH\sshd.exe`） |
| `sshd` 服务 | Running / 启动类型 Automatic |
| 监听 | `0.0.0.0:22`、`[::]:22` |
| 运维账号 | `bot`（本地管理员，口令见项目根目录 `.env` 的 `LOCAL_SSH_PASS`） |
| 认证方式 | 口令认证 + 公钥认证均已开启 |
| 权限 | 远程会话获得**提权管理员令牌**，可执行系统级操作 |
| 防火墙 | 入站 TCP/22 已放行（Private + Any 配置文件） |
| SFTP | 可用（已实测读写） |
| 跨节点验证 | Node123（`172.19.51.123`）经管理网与 Tailscale 拨入均成功 |

> 登录口令不写入本文档，统一登记在项目根目录 `.env`（已被 `.gitignore` 排除）：
> `LOCAL_SSH_USER`、`LOCAL_SSH_PASS`、`LOCAL_SSH_LAN_IP`、`LOCAL_SSH_TAILSCALE_IP`。

## 2. 主机与接入地址

### 2.1 主机信息

| 项目 | 当前值 |
| --- | --- |
| 计算机名 | `shl-work` |
| 操作系统 | Windows 11 专业版，10.0.26300（AMD64） |
| SSH 服务端 | OpenSSH_for_Windows 9.5p2（文件版本 9.5.6.4） |
| 服务 | `sshd`（Running，Automatic） |
| 端口 | `22/tcp` |
| 默认 Shell | `cmd.exe`（未设置 `HKLM\SOFTWARE\OpenSSH\DefaultShell`） |
| 配置文件 | `C:\ProgramData\ssh\sshd_config` |
| 配置备份 | `C:\ProgramData\ssh\sshd_config.mydgx.bak` |
| 主机密钥 | `C:\ProgramData\ssh\ssh_host_{rsa,ecdsa,ed25519}_key`（仅管理员/SYSTEM 可读） |
| 日志 | 事件查看器 → `OpenSSH/Operational`、`OpenSSH/Admin` |

### 2.2 接入地址

| 地址 | 网卡 / 通道 | 适用场景 | 说明 |
| --- | --- | --- | --- |
| `127.0.0.1` | 回环 | 本机自检 | 仅验证服务本身 |
| **`172.19.48.48`** | WLAN（`172.19.48.0/22`） | 同管理网内的节点 | DHCP 地址，存在漂移可能；失联时先确认当前地址 |
| **`100.100.194.125`** | Tailscale | 跨网段、远程运维首选 | 不受 WLAN 地址变化影响，推荐写入客户端配置 |
| `172.28.192.1` | Hyper-V Default Switch | 仅本机虚拟化环境 | 不作为远程入口 |
| `169.254.x.x` | 未接入的网卡 | — | 链路本地地址，忽略 |

> 客户端优先使用 Tailscale 地址 `100.100.194.125`；同一管理网内可用 `172.19.48.48`。

### 2.3 集群节点对照

| 节点 | 主机名 | Tailscale 地址 | 管理网地址 |
| --- | --- | --- | --- |
| **本机（48 节点）** | `shl-work` | `100.100.194.125` | `172.19.48.48` |
| Node0 | `cube-f22b` | `100.67.107.19` | `172.19.50.70` |
| Node1 | `cube-0137` | `100.103.250.108` | `172.19.49.159` |
| Node123 | `cube-fe5e` | `100.79.120.65` | `172.19.51.123` |
| 另一台 Windows 工作站 | `desktop-mlq4p1s` | `100.120.170.99` | 见其专用手册 |

> 注意：`desktop-mlq4p1s` 与 `shl-work` 是**两台不同的 Windows 主机**，旧文档中的 `172.19.50.63` / `100.120.170.99` 不属于本机。

## 3. 账号与权限

### 3.1 账号

| 账号 | 类型 | 用途 | 备注 |
| --- | --- | --- | --- |
| `bot` | 本地管理员 | SSH 远程运维 | 已启用；密码永不过期；账号永不过期；已加入 `Administrators` |
| `13403` | 本地管理员 | 本机当前登录用户 | 日常桌面使用，不建议作为共享 SSH 账号 |

`bot` 的用户目录为 `C:\Users\bot`，属于 `Administrators`（SID `S-1-5-32-544`）。

### 3.2 权限实测

Windows OpenSSH 对管理员组账号默认创建**完整管理员令牌**（与远程桌面不同，不受 UAC 过滤限制）。实测结果：

```text
whoami                     -> shl-work\bot
whoami /groups             -> 包含 S-1-5-32-544（Administrators，已启用）
IsInRole(Administrator)    -> True
```

因此通过 SSH 登录 `bot` 后可直接执行系统级操作，例如 `Restart-Service`、修改注册表、安装软件等。

### 3.3 修改口令

在服务端管理员终端执行（按提示输入两次新口令）：

```powershell
net user bot *
```

或使用脚本重新下发（读 `.env`，幂等）：

```powershell
.\.venv\Scripts\python.exe scripts\enable_ssh_bot_user.py
```

> 当前口令强度不足（与用户名同源、长度较短），建议至少 16 位并包含大小写、数字与符号；改密后同步更新 `.env` 的 `LOCAL_SSH_PASS`。

## 4. 客户端接入

### 4.1 Linux 节点（Node0 / Node1 / Node123）

```bash
# Tailscale（推荐）
ssh bot@100.100.194.125

# 管理网
ssh bot@172.19.48.48

# 单条命令
ssh bot@100.100.194.125 "hostname"
```

首次连接会提示确认主机指纹，核对通过后再输入 `yes`。

### 4.2 Windows 客户端

```powershell
ssh bot@100.100.194.125
ssh bot@172.19.48.48
```

### 4.3 SSH 配置别名（推荐）

在客户端 `~/.ssh/config` 中加入：

```sshconfig
Host node48
    HostName 100.100.194.125
    User bot
    ServerAliveInterval 30
    ServerAliveCountMax 6

Host node48-lan
    HostName 172.19.48.48
    User bot
    ServerAliveInterval 30
    ServerAliveCountMax 6
```

之后可直接：

```bash
ssh node48
ssh node48-lan
ssh node48 "hostname"      # 返回 shl-work
```

### 4.4 主机指纹（首次连接核对）

服务端指纹（2026-11-28 采集）：

| 类型 | 指纹 |
| --- | --- |
| ED25519 | `SHA256:ymWLJP7PxOBAmY01pZzGtc/ODMLpC72VGW8yGgQBPhg` |
| RSA (3072) | `SHA256:D5meomRUBd+bxxRC2iXgnSbjF7ebaUYNzzu6iec5f28` |

在服务端核对：

```powershell
ssh-keyscan -t ed25519 127.0.0.1 | ssh-keygen -lf -
```

### 4.5 远程执行命令

默认 Shell 为 `cmd.exe`，命令按 cmd 语法书写：

```bash
ssh node48 "hostname"
ssh node48 "whoami"
ssh node48 "echo %USERPROFILE%"
ssh node48 "dir C:\Users\bot"
```

调用 PowerShell：

```bash
ssh node48 "powershell -NoProfile -Command Get-Date"
ssh node48 "powershell -NoProfile -Command Get-Service sshd"

# 含管道时，用外层单引号保护内层双引号
ssh node48 'powershell -NoProfile -Command "Get-ChildItem C:\Users\bot | Select-Object -First 10"'
```

> 中文乱码时先执行 `chcp 65001`，或统一使用 PowerShell 并设置 UTF-8 输出。

### 4.6 文件传输（SFTP / SCP）

```bash
# 交互式 SFTP
sftp node48

# 上传
scp ./file.txt node48:C:/Users/bot/

# 下载
scp node48:C:/Users/bot/file.txt ./
```

SFTP 常用命令：`pwd`、`ls`、`put`、`get`、`mkdir`、`rm`、`exit`。

> 建议文件放在 `C:\Users\bot` 下；向 `C:\ProgramData`、`C:\Windows` 写入仍受 UAC 约束，必要时通过提权方式操作。

### 4.7 部署公钥登录（推荐）

`bot` 属于管理员组，公钥必须写入**管理员公钥文件**，不是用户目录：

```powershell
# 服务端管理员 PowerShell
$file = 'C:\ProgramData\ssh\administrators_authorized_keys'
$key  = 'ssh-ed25519 AAAA...客户端公钥... cube-fe5e->shl-work'
Add-Content -Path $file -Value $key -Encoding ascii
icacls $file /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F"
```

验证：

```bash
ssh -i ~/.ssh/node48_ed25519 -o IdentitiesOnly=yes bot@100.100.194.125 "hostname"
```

> 修改公钥文件无需重启 `sshd`。`ssh-copy-id` 对 Windows 管理员账号通常无效，请按上述方式手工写入。

## 5. 服务端配置

### 5.1 sshd_config 受管配置块

`C:\ProgramData\ssh\sshd_config` 顶部由脚本写入了受管配置块（位于所有 `Match` 之前，确保全局生效）：

```text
# >>> mydgx remote ops (generated by scripts/enable_ssh_bot_user.py) >>>
# 允许远程口令登录（含管理员账号），并保留公钥认证
PasswordAuthentication yes
PubkeyAuthentication yes
# <<< mydgx remote ops <<<
```

其余关键项沿用 Windows 默认值：

| 配置项 | 值 | 说明 |
| --- | --- | --- |
| `Port` | `22` | 默认端口 |
| `ListenAddress` | 未显式设置 | 监听全部地址（`0.0.0.0:22`、`[::]:22`） |
| `AuthorizedKeysFile` | `.ssh/authorized_keys` | 普通用户公钥路径 |
| `Match Group administrators` | `AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys` | 管理员组集中公钥文件 |
| `Subsystem sftp` | `sftp-server.exe`（相对路径，与 `sshd.exe` 同目录） | 已实测可用 |
| `AllowTcpForwarding` | 默认 `yes` | 支持端口转发 |

修改流程（管理员 PowerShell，保留一个已登录会话兜底）：

```powershell
notepad C:\ProgramData\ssh\sshd_config
& C:\Windows\System32\OpenSSH\sshd.exe -t     # 语法校验
Restart-Service sshd
```

> `sshd -T` 需要管理员权限（要读取主机密钥），非管理员执行会报 `no hostkeys available`，这只代表权限不足，不代表配置错误。

### 5.2 服务管理

```powershell
Get-Service sshd
Start-Service sshd
Restart-Service sshd
Set-Service -Name sshd -StartupType Automatic
```

### 5.3 一键配置与巡检

```powershell
# 建号 / 改密 / 授权 / 写配置 / 放行防火墙 / 重启 / 验证（自动 UAC 提权，幂等）
.\.venv\Scripts\python.exe scripts\enable_ssh_bot_user.py

# 只读巡检：服务、监听、防火墙、配置、密钥、公钥、连通性
.\.venv\Scripts\python.exe scripts\check_ssh_server.py
```

`enable_ssh_bot_user.py` 的账号口令只从 `.env` 读取，不会出现在命令行；脚本会备份原配置并输出可用接入地址。

## 6. 防火墙

当前生效规则（`Get-NetFirewallRule`）：

| 名称 | 显示名 | 启用 | 方向 | 动作 | 配置文件 | 端口 |
| --- | --- | --- | --- | --- | --- | --- |
| `OpenSSH-Server-In-TCP` | OpenSSH SSH Server (sshd) | True | Inbound | Allow | Private | 22 |
| `{5192b758-...}` | OpenSSH SSH Server | True | Inbound | Allow | Any | 22 |
| `{5b81d941-...}` | OpenSSH SSH Server | True | Inbound | Allow | Any | 22 |

查看：

```powershell
Get-NetFirewallRule -DisplayName "*SSH*" |
  Select-Object Name,DisplayName,Enabled,Direction,Action,Profile
```

建议把来源收紧到管理网与 Tailscale（先确认不会把自己锁在外面）：

```powershell
Set-NetFirewallRule -DisplayName "OpenSSH SSH Server" `
  -RemoteAddress 172.19.48.0/22,100.64.0.0/10
```

## 7. 验证记录（2026-11-28）

| 检查项 | 方式 | 结果 |
| --- | --- | --- |
| 服务状态 | `Get-Service sshd` | Running / Automatic |
| 端口监听 | `Get-NetTCPConnection -LocalPort 22 -State Listen` | `0.0.0.0:22`、`[::]:22` |
| 防火墙 | `Get-NetFirewallRule` | 入站 TCP/22 放行（Private + Any） |
| 本机回环登录 | `bot` 口令登录 `127.0.0.1:22` | 成功 |
| 管理员组 | `whoami /groups` | 含 `S-1-5-32-544` |
| 提权令牌 | `IsInRole(Administrator)` | `True` |
| 跨节点端口（管理网） | Node123 → `172.19.48.48:22` | OPEN |
| 跨节点端口（Tailscale） | Node123 → `100.100.194.125:22` | OPEN |
| 跨节点登录 | Node123 以 `bot` 登录本机 | 返回 `shl-work\bot` |
| SFTP | 写入/读取/删除 `C:\Users\bot\ssh_write_test.txt` | 成功 |
| 巡检脚本 | `check_ssh_server.py` | 11 项通过，0 失败，2 项公钥告警（预期） |

## 8. 常见问题

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| `Connection refused` | 服务未运行 / 端口未监听 / 防火墙拦截 | `Get-Service sshd`；`Get-NetTCPConnection -LocalPort 22`；检查防火墙 |
| `Connection timed out` | 地址不可达、网段不通、Tailscale 离线 | `Test-NetConnection`；`tailscale status`；改用另一地址 |
| `Permission denied (password)` | 口令错误、账号禁用/锁定 | 核对 `.env`；`Get-LocalUser -Name bot` |
| `Permission denied (publickey)` | 公钥写错文件或 ACL 不正确 | 管理员检查 `administrators_authorized_keys` 与 ACL；`ssh -vvv` |
| 认证成功但会话立即断开 | 账号组归属异常、用户配置文件创建失败 | 确认账号已加入 `Administrators`/`Users`；`Restart-Service sshd` |
| 中文乱码 | 编码不一致 | `chcp 65001`，或改用 PowerShell + UTF-8 |
| 主机指纹告警 | 主机密钥变化或 `known_hosts` 过期 | 核对第 4.4 节指纹；确认后清理旧记录 |
| 配置改动后服务起不来 | `sshd_config` 语法错误 | `sshd -t` 查错；用 `.mydgx.bak` 回滚 |

详细调试：

```bash
ssh -vvv bot@100.100.194.125
```

服务端同步观察：

```powershell
Get-WinEvent -LogName 'OpenSSH/Operational' -MaxEvents 20 -Follow
```

## 9. 安全基线

1. **尽快更换 `bot` 弱口令**（当前为短口令，且账号具备管理员权限）。
2. 完成公钥部署后设置 `PasswordAuthentication no`，每台节点使用独立密钥。
3. 防火墙来源限制为 `172.19.48.0/22` 与 `100.64.0.0/10`，不要把 22 端口映射到公网。
4. 跨公网优先走 Tailscale，并在 Tailscale ACL 中限制可访问节点。
5. 定期审计 `C:\ProgramData\ssh\administrators_authorized_keys`，清理过期密钥。
6. 监控登录失败事件（安全日志 `4625`、`OpenSSH/Operational`），必要时启用账户锁定策略。
7. 主机私钥 `C:\ProgramData\ssh\ssh_host_*_key` 不得外传；更换会导致所有客户端指纹告警。
8. 口令、私钥只放在 `.env` 或凭据管理器中，不进入脚本、文档与 Git。

## 10. 停用与回滚

```powershell
# 临时停用
Stop-Service sshd

# 长期停用
Stop-Service sshd
Set-Service -Name sshd -StartupType Disabled
Disable-NetFirewallRule -DisplayName "OpenSSH SSH Server"

# 恢复
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd
Enable-NetFirewallRule -DisplayName "OpenSSH SSH Server"

# 配置回滚（管理员）
Copy-Item C:\ProgramData\ssh\sshd_config.mydgx.bak C:\ProgramData\ssh\sshd_config -Force
Restart-Service sshd

# 删除运维账号（确认仍有其它管理通道后再执行）
Remove-LocalUser -Name bot
```

## 11. 变更记录

| 日期 | 版本 | 变更内容 |
| --- | --- | --- |
| 2026-11-28 | v1.0 | 新建 `bot` 管理员账号并开通口令 SSH；显式开启口令/公钥认证；确认防火墙放行；完成本机、跨节点与 SFTP 验证；新增 `scripts/enable_ssh_bot_user.py`，补充本说明 |
