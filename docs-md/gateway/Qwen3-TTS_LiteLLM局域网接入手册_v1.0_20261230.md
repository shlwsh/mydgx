# Qwen3-TTS 局域网接入与运维手册

- 版本：v1.0
- 日期：2026-12-30
- 语音模型：`qwen3-tts`（`Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`）
- 局域网入口：`http://172.19.50.70:4000/v1`

## 1. 客户端调用

使用仅允许 `qwen3-tts` 的 LiteLLM 虚拟密钥。密钥以 `0600` 权限保存在部署工作站 `~/.config/qwen3-tts-gateway/litellm-client.key`，并已登记在项目根目录 `.env` 的 `QWEN3_TTS_LITELLM_API_KEY`（地址与模型名为 `QWEN3_TTS_LITELLM_URL`、`QWEN3_TTS_MODEL`）。

```bash
curl --noproxy 172.19.50.70 --fail-with-body --max-time 300 \
  http://172.19.50.70:4000/v1/audio/speech \
  -H "Authorization: Bearer $QWEN3_TTS_LITELLM_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-tts","input":"你好，欢迎观看本期人工智能科普视频。","voice":"vivian","response_format":"mp3"}' \
  -o speech.mp3
```

### 可选参数与音色

- **预设音色（9 个）**：`aiden`、`dylan`、`eric`、`ono_anna`、`ryan`、`serena`、`sohee`、`uncle_fu`、`vivian`。
- **OpenAI 别名兼容**：`alloy`→`vivian`、`nova`→`serena`、`onyx`→`uncle_fu`、`echo`→`dylan`、`fable`→`eric`、`ash`→`ryan`、`sage`→`sohee`、`shimmer`→`ono_anna`、`verse`→`aiden`。
- **输出格式（`response_format`）**：`mp3`（默认）、`wav`、`flac`、`opus`、`aac`、`pcm`。非 WAV/PCM/FLAC 通过本机 `ffmpeg` 实时转码。
- **语气与情绪控制（`instruct`）**：支持传入自然语言指令（如 `"沉稳的纪录片旁白语气，语速适中"`、`"欢快且富有感染力的科普解说"`），适合 AI 视频配音。
- **语言（`language`）**：默认 `auto`，支持 `chinese`、`english`、`japanese`、`korean`、`french`、`german`、`italian`、`portuguese`、`russian`、`spanish`。

> **提示**：`instruct`、`language` 等扩展字段经直连服务或透传字段传入；若客户端库过滤非标参数，可直接用 HTTP JSON POST。

## 2. 部署架构与路由

- **本机 `cube-0137` 推理服务**：
  - 独立虚拟环境：`~/.local/share/qwen3-tts/venv`（`torch==2.14.1+cu130`、`qwen-tts==0.1.1`、`transformers==4.57.3`、`fastapi`、`uvicorn`、`soundfile`、`modelscope`）。
  - 权重目录：`~/.cache/models/Qwen3-TTS-12Hz-1.7B-CustomVoice`（ModelScope 下载，14 个文件）。
  - 服务脚本：[qwen3_tts_server.py](../../scripts/qwen3_tts_server.py)，监听 `127.0.0.1:30010`。
  - 托管方式：`systemd --user` 单元 `~/.config/systemd/user/qwen3-tts.service`（已 `enable` 且 `Linger=yes`）。
- **本机直连反代**：
  - 管理脚本：[qwen3_tts_gateway.py](../../scripts/qwen3_tts_gateway.py)。
  - `nginx:1.30.8-alpine` 容器 `qwen3-tts-gateway` 监听 `192.168.100.11:30011`，仅放行 `192.168.100.10`（`cube-f22b`）访问 `/health`、`/v1/models`、`/v1/audio/voices`、`/v1/audio/speech`，转发至 `127.0.0.1:30010` 并清除 `Authorization` 头。
- **网关 `cube-f22b` LiteLLM 配置**：
  - 配置文件：`~/litellm_config.yaml`（修改前已备份）。

```yaml
- model_name: qwen3-tts
  litellm_params:
    model: openai/qwen3-tts
    api_base: http://192.168.100.11:30011/v1
    api_key: internal-qwen3-tts
    timeout: 300
    max_parallel_requests: 1
  model_info:
    mode: audio_speech
```

## 3. CPU / GPU 切换说明（GB10 统一内存共存）

- 当前 `cube-0137` 已将 `minimax-h3-image` 容器内存与 swap 上限调整为 `80g`（`scripts/minimax_h3_image_serve.py` 默认 `--memory-limit 80g`）。
- 实测在系统 `MemFree` 充足（约 `8–12 GiB`）时，`qwen3-tts.service` 可与 `minimax-h3-image` **同时以 GPU 模式共存运行**：`QWEN3_TTS_DEVICE=cuda:0`、`QWEN3_TTS_DTYPE=bfloat16`。
- 若大文件下载等操作导致 `MemFree` 过低（例如 `< 2 GiB`），第二进程初始化 CUDA 上下文（`cuDevicePrimaryCtxRetain`）可能报 `CUDA_ERROR_OUT_OF_MEMORY`。此时可临时将 `~/.config/systemd/user/qwen3-tts.service` 改为 `QWEN3_TTS_DEVICE=cpu`、`QWEN3_TTS_DTYPE=float32` 并执行 `systemctl --user daemon-reload && systemctl --user restart qwen3-tts.service`。

## 4. 日常运维与验收

```bash
# 查看/重启本机 TTS 服务
systemctl --user status qwen3-tts.service
systemctl --user restart qwen3-tts.service
journalctl --user -u qwen3-tts.service -n 50 --no-pager

# 管理本机直连反代
python3 scripts/qwen3_tts_gateway.py status
python3 scripts/qwen3_tts_gateway.py apply \
  --listen-ip 192.168.100.11 --gateway-ip 192.168.100.10 --dry-run
```

2026-12-30 端到端验收记录：
- `cube-0137` 本机 `127.0.0.1:30010/health` 返回 `200`；非网关来源访问 `192.168.100.11:30011/health` 返回 `403`。
- `cube-f22b` 直连 `192.168.100.11:30011/health` 返回 `200`。
- 经办公网 `http://172.19.50.70:4000`：无密钥 `/v1/audio/speech` 返回 `401`；带密钥 `/v1/models` 返回 `200`（仅 `qwen3-tts`）；CPU 模式生成 `5.57s` MP3 耗时 `41.80s`（RTF `7.50x`）；切换为 `cuda:0` + `bfloat16` 并与 `80g` 上限的 `minimax-h3-image` 共存后，生成 `6.66s` MP3 耗时 `11.42s`（RTF `1.71x`），同时 `minimax-h3-image` 2K 文生图返回 `200`（耗时 `15.13s`）。
