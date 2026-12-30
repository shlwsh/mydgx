# MiniMax H3-Image 局域网接入

- 版本：v1.0
- 日期：2026-12-30
- 图像模型：`minimax-h3-image`，SGLang MXFP8
- 入口：`http://172.19.50.70:4000/v1`

## 1. 客户端调用

使用允许 `minimax-h3-image` 的 LiteLLM 虚拟密钥。一把模型专用密钥以 `0600` 权限保存在部署工作站的 `~/.config/minimax-h3-image-gateway/litellm-client.key`。在客户端会话中将密钥设为 `LITELLM_API_KEY`，再运行下列命令。

```bash
curl --noproxy 172.19.50.70 --fail-with-body --max-time 900 \
  http://172.19.50.70:4000/v1/images/generations \
  -H "Authorization: Bearer $LITELLM_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"minimax-h3-image","prompt":"窗边木桌上的白色陶瓷杯，自然光，静物摄影","size":"2048x2048","response_format":"b64_json"}' \
  -o generation.json

curl --noproxy 172.19.50.70 --fail-with-body --max-time 900 \
  http://172.19.50.70:4000/v1/images/edits \
  -H "Authorization: Bearer $LITELLM_API_KEY" \
  -F 'model=minimax-h3-image' \
  -F 'image=@reference.png' \
  -F 'prompt=把 <Picture 1> 的杯子改成红色，保留背景与光照' \
  -F 'size=2048x2048' -F 'response_format=b64_json' \
  -o edit.json
```

将响应 `data[0].b64_json` 解码为 PNG。网关只转发生成和编辑请求，客户端应使用 `b64_json` 直接接收图像。

```bash
python3 -c 'import base64,json,pathlib; data=json.loads(pathlib.Path("generation.json").read_text()); pathlib.Path("generation.png").write_bytes(base64.b64decode(data["data"][0]["b64_json"]))'
```

## 2. 路由与恢复记录

- LiteLLM 1.98.0 运行于 `cube-f22b`。`litellm.service` 已启用，启动依赖 `postgresql@16-main.service`。原有 LiteLLM 数据库保留在 `127.0.0.1:5433`，恢复时核对了 15 条历史虚拟密钥记录，并在网关本机留存 PostgreSQL 备份。原 `5432` 上的 PostgreSQL 17 服务继续运行。
- 网关从 `192.168.100.10` 经直连访问 `192.168.100.11:30001`。`minimax-h3-image-gateway` nginx 容器只接收该来源的生成、编辑和健康探测请求，再转给本机 `127.0.0.1:30000`。代理清除转发到模型后端的 Authorization 头。
- HTTPS `:4443` 的原私钥无法解析，当前仅启用 HTTP `:4000`。旧对话模型别名保留在网关配置中，其可用性取决于原推理后端。
- LiteLLM 默认的 GPT Images 参数映射会丢弃文生图的 `response_format`。对本模型指定 `base_model: dall-e-2` 选取支持该参数的映射，并默认传递 `b64_json`。实际模型和计费日志标识均为 `openai/minimax-h3-image`。

网关模型段写入 `cube-f22b` 的 `~/litellm_config.yaml`。

```yaml
- model_name: minimax-h3-image
  litellm_params:
    model: openai/minimax-h3-image
    base_model: dall-e-2
    api_base: http://192.168.100.11:30001/v1
    api_key: internal-h3-image
    response_format: b64_json
    timeout: 900
    max_parallel_requests: 1
  model_info:
    mode: image_generation
```

后端反代管理入口为 `scripts/minimax_h3_image_gateway.py`。

```bash
python3 scripts/minimax_h3_image_gateway.py apply \
  --listen-ip 192.168.100.11 --gateway-ip 192.168.100.10 --dry-run
python3 scripts/minimax_h3_image_gateway.py apply \
  --listen-ip 192.168.100.11 --gateway-ip 192.168.100.10
python3 scripts/minimax_h3_image_gateway.py status
```

## 3. 验收

- 从 `cube-0137` 经办公网地址调用网关。未带密钥的文生图请求返回 `401`，模型专用密钥的 `/v1/models` 仅返回 `minimax-h3-image`。
- 从网关直连探测 `/health` 返回 `200`，其余来源直连反代被拒绝。两个图像接口均经网关返回 `200` 和可解码的 2048×2048 PNG，样图在 `temp/minimax-h3-image-gateway/`。
- 网关使用量日志包含 `aimage_generation` 和 `aimage_edit`。本机模型部署和内存数据见 [MiniMax-H3-Image 单机部署与运维说明](../inference/MiniMax-H3-Image单机部署与运维说明_v1.1_20261230.md)。
