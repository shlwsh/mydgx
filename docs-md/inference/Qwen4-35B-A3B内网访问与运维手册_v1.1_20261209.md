# Qwen4-35B-A3B 内网访问与运维手册

**版本**：v1.1（含 2026-12-09 宿主机性能调优与通用视觉技能接入）  
**更新时间**：2026-12-09 06:46:00（Asia/Shanghai，UTC+8）  
**服务模型**：`qwen4:35b-a3b-q4_K_M`（`56.4B` MoE / `Q4_K_M` / `context_length=16384`）  
**宿主机**：`cube-0137`（`NVIDIA GB10` 119 GiB 统一内存 · Ubuntu ARM64 · Docker 容器化部署）  
**纳入本仓库**：2026-12-09 自 PPT 引擎项目迁入，作为 `cube-0137` 上 Qwen4 单机服务的现行运维手册；v1.0 说明手册未随迁，历史细节以本文为准。

---

## 1. 服务拓扑与接入地址

宿主机通过两层容器对外提供服务：推理容器 `qwen4-ollama` 仅监听本机回环 `127.0.0.1:11435`，前置反代容器 `qwen4-lan`（`nginx:1.30.8-alpine`，`--network host`）在两个内网接口监听 `11435` 端口并执行源 IP 白名单与路径级访问控制。

### 1.1 按客户端网段选择接入地址

| 客户端所在网络 | 允许来源网段 | OpenAI 兼容 Base URL | 原生 Ollama 地址 |
|---|---|---|---|
| Wi-Fi 内网 | `172.19.48.0/22` | `http://172.19.49.159:11435/v1` | `http://172.19.49.159:11435` |
| 有线内网 | `192.168.100.0/24` | `http://192.168.100.11:11435/v1` | `http://192.168.100.11:11435` |
| 宿主机本机 | `127.0.0.1` | `http://127.0.0.1:11435/v1` | `http://127.0.0.1:11435` |

> **代理直连提醒**：若客户端开启了全局或系统 HTTP/HTTPS 代理，必须将 `172.19.49.159`、`192.168.100.11` 与 `127.0.0.1` 加入 `NO_PROXY` 直连列表（或在脚本中显式禁用代理，如 `curl --noproxy` / Python `ProxyHandler({})`）。

### 1.2 内网已放行接口清单（`qwen4-lan`）

| HTTP 方法 | 允许路径 | 用途说明 |
|---|---|---|
| `GET` | `/v1/models` | OpenAI 兼容模型列表与服务探活 |
| `GET` | `/api/version`、`/api/tags` | Ollama 版本与已安装模型列表 |
| `GET` | `/api/ps` | **（v1.1 新增）** 查询当前热驻显存模型、显存占用与 `expires_at` 过期时间 |
| `POST` | `/v1/chat/completions` | OpenAI 兼容文本与多模态（图片）推理入口 |
| `POST` | `/api/chat`、`/api/generate` | Ollama 原生对话与生成接口 |

其余管理接口（模型拉取、删除、推送等）默认返回 `404`，仅允许在宿主机 `127.0.0.1` 内部执行。

---

## 2. 客户端快速访问与多模态解析指南

### 2.1 连通性与模型热驻状态验证

以 Wi-Fi 内网为例（有线内网将 IP 替换为 `192.168.100.11`）：

```bash
# 1. 验证模型列表可达
curl --noproxy 172.19.49.159 -fsS --max-time 10 \
  http://172.19.49.159:11435/v1/models

# 2. 验证模型处于永久热驻状态（关注 expires_at 应为远期年份 2319-...）
curl --noproxy 172.19.49.159 -fsS --max-time 10 \
  http://172.19.49.159:11435/api/ps
```

Windows PowerShell 使用 `curl.exe --noproxy 172.19.49.159 -fsS --max-time 10 "http://172.19.49.159:11435/v1/models"`。

### 2.2 OpenAI 兼容客户端通用配置

| 配置项 | 填写值 |
|---|---|
| 提供方 / Provider | OpenAI Compatible（自定义 OpenAI 接口） |
| Base URL | `http://172.19.49.159:11435/v1`（有线改为 `192.168.100.11`） |
| 模型 ID | `qwen4:35b-a3b-q4_K_M` |
| API Key | 任意非空占位值（推荐 `ollama`；服务端按源 IP 网段鉴权） |
| 推理建议参数 | `"reasoning_effort": "none"`（关闭冗余思维链，显著降低首字与整句耗时） |

### 2.3 发起一次文本请求

```bash
curl --noproxy 172.19.49.159 -fsS --max-time 180 \
  http://172.19.49.159:11435/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "qwen4:35b-a3b-q4_K_M",
    "messages": [{"role": "user", "content": "用一句中文说明统一内存的优势。"}],
    "reasoning_effort": "none",
    "stream": false
  }'
```

### 2.4 图片与视频解析（推荐方式）

#### 方式 A：使用独立可移植通用技能 `qwen4-media-vision`（推荐，跨项目通用）

项目已将图片、动图（GIF/WebP）与视频（MP4/MOV/MKV/WebM/AVI）解析封装为完全自包含的 Python 3 技能包：[`.agents/skills/qwen4-media-vision/`](../../.agents/skills/qwen4-media-vision/SKILL.md)（零项目依赖、自动绕过代理、自动探测三网段、SHA-256 磁盘缓存、漏逗号/截断 JSON 容错修复、`qaSummary` 异常标记）。可直接整目录拷贝到任意其他项目复用：

```bash
# 健康检查与自动网段探测
python3 .agents/skills/qwen4-media-vision/scripts/qwen4_media_vision.py --check --auto-endpoint

# 解析单张图片（二次调用 100% 命中 SHA-256 缓存）
python3 .agents/skills/qwen4-media-vision/scripts/qwen4_media_vision.py path/to/image.png --auto-endpoint

# 批量筛查图片/视频目录并导出结构化报告
python3 .agents/skills/qwen4-media-vision/scripts/qwen4_media_vision.py path/to/media_dir/ \
  --auto-endpoint --out ./temp/vision-report.json

# 解析视频（frames 逐帧+时间线汇总模式 / contact-sheet 单请求快速拼图模式）
python3 .agents/skills/qwen4-media-vision/scripts/qwen4_media_vision.py path/to/demo.mp4 \
  --video-mode frames --max-frames 6 --save-frames ./temp/frames/ --auto-endpoint
```

#### 方式 B：在 PPT 引擎项目内一键 QA + Qwen4 筛查

以下命令属于 PPT 引擎项目（如 `bdrmyy-ppt`），不在本仓库内运行，仅作接入示例：

```bash
cd win-ppt-engine
# 独立视觉探测或目录解析
pnpm ppt vision --check
pnpm ppt vision ../output/preview/<version>/ --out ../temp/vision-qa.json

# LibreOffice 渲染 + OpenXML 校验 + Qwen4 视觉筛查一键闭环
pnpm ppt qa ../output/preview/<version>/input/<deck>.pptx --engine libreoffice --vision
```

#### 方式 C：最小 Python 3 零依赖单图调用片段

```python
import base64, json, sys
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

host, img_path = sys.argv[1:]  # 例如: 172.19.49.159 example.png
p = Path(img_path)
mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}[p.suffix.lower()]
payload = {
    "model": "qwen4:35b-a3b-q4_K_M",
    "stream": False,
    "reasoning_effort": "none",
    "messages": [{
        "role": "user",
        "content": [
            {"type": "text", "text": "用中文简明描述图片核心内容，并摘录关键可见文字。"},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"}},
        ],
    }],
}
req = Request(
    f"http://{host}:11435/v1/chat/completions",
    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
with build_opener(ProxyHandler({})).open(req, timeout=180) as resp:
    print(json.load(resp)["choices"][0]["message"]["content"])
```

> **图片尺寸建议**：v1.1 反代请求体上限已扩至 `64 MiB`（对应原始图片约 `< 45 MiB`），但为兼顾视觉识别速度与显存稳定性，客户端建议将长边缩放至 `1280 px`、JPEG 质量 `88` 后再发送（`qwen4_media_vision.py` 与 `pnpm ppt vision` 已内置该优化）。

---

## 3. 宿主机架构与 2026-12-09 性能调优基线

### 3.1 宿主机基础资源画像

- **主机名与平台**：`cube-0137`，`Linux 6.14.0-1013-nvidia aarch64`（`NVIDIA GB10` 统一内存 `119 GiB`，系统磁盘 `1.9 TB NVMe`，可用约 `994 GiB`）。
- **核心容器**：
  - `qwen4-ollama`：镜像 `ollama/ollama:0.40.21`，持久化卷 `qwen4-ollama-models:/root/.ollama`（模型权重约 `36 GB` 磁盘占用），重启策略 `unless-stopped`，仅映射 `127.0.0.1:11435->11434/tcp`。
  - `qwen4-lan`：镜像 `nginx:1.30.8-alpine`，`--network host`，只读挂载 `/home/his_test/.config/qwen4-lan/nginx.conf:/etc/nginx/nginx.conf:ro`，重启策略 `unless-stopped`。

### 3.2 v1.0 → v1.1 调优变更与实测收益对比

本次（2026-12-09）针对实机访问中暴露的 **5 分钟空闲卸载导致冷请求飙升至 ~19.6s**、**单槽位串行排队**及 **32 MiB 请求体余量偏紧**问题，实施了无损生产调优：

| 调优维度 | v1.0 基线（调整前） | v1.1 现行配置（调整后） | 实机验证结果 |
|---|---|---|---|
| **模型驻留策略** | 未配置 `OLLAMA_KEEP_ALIVE`（默认 5 分钟卸载，冷加载 ~19.6s） | `OLLAMA_KEEP_ALIVE=-1` + 预热加载 | `/api/ps` 返回 `expires_at: 2319-03-20`，彻底消除空闲冷重载 |
| **并发槽位与注意力/KV** | `OLLAMA_NUM_PARALLEL=1`，未启用 Flash Attention 与 KV 量化 | `OLLAMA_NUM_PARALLEL=2` + `OLLAMA_FLASH_ATTENTION=1` + `OLLAMA_KV_CACHE_TYPE=q8_0` | 显存不升反降（`23350 MiB → 23330 MiB`），整机可用内存 **`49 GiB`**；2 路并发高分辨率幻灯片解析总墙钟仅 **`11.31 s`**（等效 **`5.65 s/张`**，较串行提速近 2 倍） |
| **反代吞吐与可观测性** | `client_max_body_size 32m`、无上游连接池、未开放 `/api/ps` | `client_max_body_size 64m`、`upstream keepalive 16`、`proxy_connect_timeout 30s`、`proxy_send_timeout 600s`、放行只读 `GET /api/ps` | `nginx -t` 通过并零中断重载，内网可直接探测模型热驻与显存状态 |

---

## 4. 宿主机标准运维手册

> **安全约定**：宿主机运维账号为 `his_test`，SSH 登录凭据由系统管理员离线保管，严禁将明文密码写入代码仓库、脚本或日志中。

### 4.1 日常巡检命令（宿主机上执行）

```bash
# 1. 检查两个核心容器状态与运行时间
docker ps --filter "name=qwen4-" --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'

# 2. 检查模型是否热驻显存（确认 expires_at 为远期且 size_vram ~22.5 GB）
curl -fsS http://127.0.0.1:11435/api/ps && echo ""

# 3. 检查整机统一内存与 GPU 进程显存占用
free -h
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv

# 4. 查看近期推理或反代日志
docker logs --tail 50 qwen4-ollama
docker logs --tail 50 qwen4-lan
```

### 4.2 `qwen4-ollama` 标准重建与预热流程

修改环境变量（如调整并发槽位或上下文长度）时，直接复用现有数据卷 `qwen4-ollama-models`，**不会丢失已下载模型**：

```bash
docker stop qwen4-ollama && docker rm qwen4-ollama

docker run -d \
  --name qwen4-ollama \
  --restart unless-stopped \
  --gpus all \
  -p 127.0.0.1:11435:11434 \
  -v qwen4-ollama-models:/root/.ollama \
  -e OLLAMA_HOST=0.0.0.0:11434 \
  -e OLLAMA_NO_CLOUD=1 \
  -e OLLAMA_CONTEXT_LENGTH=16384 \
  -e OLLAMA_MAX_LOADED_MODELS=1 \
  -e OLLAMA_KEEP_ALIVE=-1 \
  -e OLLAMA_NUM_PARALLEL=2 \
  -e OLLAMA_FLASH_ATTENTION=1 \
  -e OLLAMA_KV_CACHE_TYPE=q8_0 \
  ollama/ollama:0.40.21

# 等待就绪并触发常驻预热
until curl -fsS http://127.0.0.1:11435/api/version >/dev/null; do sleep 1; done
curl -fsS --max-time 120 http://127.0.0.1:11435/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen4:35b-a3b-q4_K_M","messages":[{"role":"user","content":"回复OK"}],"reasoning_effort":"none","stream":false}'
```

> **扩容参考**：当前 `cube-0137` 仍有约 `49 GiB` 可用统一内存；若后续多诊室或批量视觉并发增大，可在观察 `free -h` 余量后将 `OLLAMA_NUM_PARALLEL` 逐步调整至 `3` 或 `4`（保持 `OLLAMA_KV_CACHE_TYPE=q8_0` 以控制 KV 增长）。

### 4.3 `qwen4-lan` 现行 Nginx 配置与无中断变更

配置文件位于宿主机 `/home/his_test/.config/qwen4-lan/nginx.conf`（v1.0 原备份已留存为 `~/.config/qwen4-lan/nginx.conf.bak.20261209`）：

```nginx
worker_processes 1;
error_log /dev/stderr warn;

events {
    worker_connections 256;
}

http {
    access_log /dev/stdout;
    server_tokens off;

    upstream ollama_local {
        server 127.0.0.1:11435;
        keepalive 16;
    }

    server {
        listen 172.19.49.159:11435;
        listen 192.168.100.11:11435;

        allow 172.19.48.0/22;
        allow 192.168.100.0/24;
        deny all;

        client_max_body_size 64m;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_connect_timeout 30s;
        proxy_send_timeout 600s;
        proxy_read_timeout 600s;

        location ~ ^/(api/(version|tags|ps)|v1/models)$ {
            limit_except GET { deny all; }
            proxy_pass http://ollama_local;
        }

        location ~ ^/(api/(chat|generate)|v1/chat/completions)$ {
            limit_except POST { deny all; }
            proxy_pass http://ollama_local;
        }

        location / {
            return 404;
        }
    }
}
```

变更配置后务必先做语法校验再热重载（零连接中断）：

```bash
docker exec qwen4-lan nginx -t && docker exec qwen4-lan nginx -s reload
```

若 `qwen4-lan` 需要重建，使用原挂载与 host 网络参数：

```bash
docker stop qwen4-lan && docker rm qwen4-lan
docker run -d \
  --name qwen4-lan \
  --restart unless-stopped \
  --network host \
  -v /home/his_test/.config/qwen4-lan/nginx.conf:/etc/nginx/nginx.conf:ro \
  nginx:1.30.8-alpine
```

---

## 5. 常见故障与排障速查表

| 现象 / 报错 | 常见根因 | 处置办法 |
|---|---|---|
| 客户端连接超时或走错链路 | 客户端启用了系统 HTTP 代理，把内网 IP 转发给了外部代理 | 在终端加 `--noproxy 172.19.49.159` 或设置 `NO_PROXY=172.19.49.159,192.168.100.11,127.0.0.1`；脚本使用 `ProxyHandler({})` |
| HTTP `403 Forbidden` | 客户端源 IP 不在 `172.19.48.0/22` 或 `192.168.100.0/24` 白名单内 | 核对客户端实际出口网卡 IP，必要时在 `nginx.conf` 补充 `allow` 网段后执行 `nginx -t && nginx -s reload` |
| HTTP `404 Not Found` | Base URL 重复拼接 `/v1`，或请求了未开放的 Ollama 管理接口 | 检查完整路径是否为 `/v1/chat/completions` 或 `/v1/models`；模型管理操作须登录宿主机通过 `127.0.0.1:11435` 执行 |
| HTTP `413 Request Entity Too Large` | 图片 base64 编码后超出 `64m` 限制 | 在客户端将图片缩放至长边 `1280 px` 并转 JPEG（推荐使用 `qwen4_media_vision.py` 自动压缩） |
| HTTP `502` / `504` | `qwen4-ollama` 重启中、显存 OOM 或超长推理超时 | 登录宿主机执行 `docker ps`、`docker logs --tail 50 qwen4-ollama` 与 `free -h` 排查；确认其它常驻任务未耗尽统一内存 |
| 宿主机重启后首条请求变慢 | 宿主机重启后容器已自动拉起，但模型尚未触发首次加载 | 按第 4.2 节执行一次预热请求，再用 `/api/ps` 确认 `expires_at` 恢复为远期常驻 |
| 视觉接口返回 JSON 偶发漏逗号 | 量化大模型在极少数长输出中遗漏字段间逗号 | 客户端接入容错修复（`qwen4_media_vision.py` 与 `win-ppt-engine` `vision-analyzer.ts` 均已内置自动修复与 `--refresh` 重试） |
| 批量图片/视频解析速度慢或主模型 Token 偏高 | 未使用缓存或直接把大量原图送入云端主模型 | 优先用 `qwen4_media_vision.py`（自带 SHA-256 缓存）或 `pnpm ppt qa --vision` 全量初筛，必要时由轻量模型子代理执行批处理，主模型仅抽检被标红或关键页面 |
