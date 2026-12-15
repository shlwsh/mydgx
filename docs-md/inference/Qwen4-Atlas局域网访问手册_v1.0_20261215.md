# Qwen4-35B-A3B Atlas 局域网访问手册

- 版本：v1.0
- 日期：2026-12-15
- 适用：`cube-f22b` 上 Atlas 后端 + `qwen4-lan` 反代
- 脚本：`python3 scripts/qwen4_atlas_serve.py apply-lan` / `smoke`
- 安装与内存口径：`docs-md/inference/Qwen4-Atlas单机安装与配置说明_v1.0_20261215.md`

> **与 Ollama 手册的关系**：`docs-md/inference/Qwen4-35B-A3B内网访问与运维手册_v1.1_20261209.md` 描述的是 **cube-0137 / Ollama** 路径（模型名 `qwen4:35b-a3b-q4_K_M`，含 `/api/*`）。  
> **cube-f22b 现行**改为 Atlas 后，对外仍用 `:11435`，但只放行 OpenAI 兼容 `/v1/*`，模型名为 `qwen4-35b-a3b-mtp`。两套不要混用结论。

## 1. 拓扑

```
局域网客户端
  → 172.19.50.70:11435 或 192.168.100.10:11435   （qwen4-lan / nginx host 网络）
      → 127.0.0.1:8888                            （qwen4-atlas）
```

- 推理容器不直接暴露局域网口。
- 源 IP 白名单：`172.19.48.0/22`、`192.168.100.0/24`；其余 `403`。
- 未放行路径（含旧 Ollama `/api/tags` 等）返回 `404`。

## 2. 接入地址

| 客户端网段 | Base URL | 说明 |
|---|---|---|
| Wi-Fi 管理网 `172.19.48.0/22` | `http://172.19.50.70:11435/v1` | 常用 |
| CX-7 有线 `192.168.100.0/24` | `http://192.168.100.10:11435/v1` | 大文件/低抖动 |
| 宿主机本机 | `http://127.0.0.1:8888/v1` | 绕过 nginx |

**代理**：客户端若开了系统/全局代理，必须把上述主机加入 `NO_PROXY` / `no_proxy`，或 `curl --noproxy '*'`。

### 2.1 客户端填写

| 项 | 值 |
|---|---|
| Provider | OpenAI Compatible |
| Base URL | 上表之一 |
| 模型 ID | `qwen4-35b-a3b-mtp` |
| API Key | 任意非空占位（鉴权靠源 IP） |
| 可选 | `"reasoning_effort": "low"` 或 `"none"` 减思考开销 |

## 3. 已放行接口

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/v1/models` | 探活与模型列表 |
| `POST` | `/v1/chat/completions` | 文本（及多模态，若请求带 `image_url`） |

其余一律 404。不提供 Ollama 原生 `/api/chat`、`/api/ps`。

## 4. 一键配置反代

要求 `qwen4-atlas` 已在跑且 `127.0.0.1:8888/v1/models` 可用。

```bash
python3 scripts/qwen4_atlas_serve.py apply-lan
# 默认监听：
#   172.19.50.70:11435
#   192.168.100.10:11435

# 自定义监听/网段：
python3 scripts/qwen4_atlas_serve.py apply-lan \
  --listen 172.19.50.70:11435 --listen 192.168.100.10:11435 \
  --allow 172.19.48.0/22 --allow 192.168.100.0/24
```

配置落盘：`~/.config/qwen4-lan/nginx.conf`（容器只读挂载）；样例同步在 `scripts/qwen4-atlas/nginx-lan.conf`。

手工等价：

```bash
docker rm -f qwen4-lan 2>/dev/null || true
docker run -d --name qwen4-lan --restart unless-stopped --network host \
  -v "$HOME/.config/qwen4-lan/nginx.conf:/etc/nginx/nginx.conf:ro" \
  nginx:1.30.8-alpine
```

改 conf 后重建容器，或在容器内 `nginx -t && nginx -s reload`（host 网络下重建更简单）。

## 5. 验收（2026-12-15 已测）

```bash
# 模型列表（两网段）
curl -sf --noproxy '*' http://172.19.50.70:11435/v1/models
curl -sf --noproxy '*' http://192.168.100.10:11435/v1/models

# 未放行路径应为 404
curl -s -o /dev/null -w '%{http_code}\n' --noproxy '*' \
  http://172.19.50.70:11435/api/tags

# 对话
curl -s --noproxy '*' --max-time 180 \
  http://172.19.50.70:11435/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "qwen4-35b-a3b-mtp",
    "messages": [{"role": "user", "content": "用一句话介绍你自己"}],
    "max_tokens": 64,
    "reasoning_effort": "low"
  }'
```

或：`python3 scripts/qwen4_atlas_serve.py smoke`。

期望：`/v1/models` 含 `qwen4-35b-a3b-mtp`；chat 返回 200；`/api/tags` 为 404。

## 6. 多模态与技能

- 图片请求仍走 OpenAI 格式的 `image_url`（长边建议 ≤1280 px）。
- `.agents/skills/qwen4-media-vision/` 默认模型名是 Ollama 的 `qwen4:35b-a3b-q4_K_M`。接 Atlas 时需显式：

```bash
python3 .agents/skills/qwen4-media-vision/scripts/qwen4_media_vision.py \
  --check --endpoint http://172.19.50.70:11435/v1 \
  --model qwen4-35b-a3b-mtp
```

（参数名以该脚本 `--help` 为准。）

## 7. 排障

| 现象 | 处理 |
|---|---|
| 连接超时 / 走代理失败 | 设 `NO_PROXY`，或 `curl --noproxy '*'` |
| 403 | 客户端不在白名单网段 |
| 404 on `/v1/models` | nginx 仍指向旧 Ollama，或 `qwen4-lan` 未起；重跑 `apply-lan` |
| 502 / 空响应 | `qwen4-atlas` 未就绪：`docker logs qwen4-atlas`；先 `curl 127.0.0.1:8888/v1/models` |
| 模型名 404 | 用 `qwen4-35b-a3b-mtp`，不是 `qwen4:35b-a3b-q4_K_M` |
| 内存顶满 / DeepSeek 起不来 | `python3 scripts/qwen4_atlas_serve.py stop --with-lan` |

## 8. 与 Ollama 回滚

```bash
python3 scripts/qwen4_atlas_serve.py stop --with-lan
docker update --restart=unless-stopped qwen4-ollama
# 把 ~/.config/qwen4-lan/nginx.conf 上游改回 127.0.0.1:11435 并恢复 /api/* 路径后：
docker start qwen4-ollama
docker start qwen4-lan   # 或按 Ollama 部署说明重建
```

Ollama 复刻与旧 nginx 模板见 `docs-md/inference/Qwen4-Ollama单机部署与局域网反代说明_v1.0_20261210.md`。
