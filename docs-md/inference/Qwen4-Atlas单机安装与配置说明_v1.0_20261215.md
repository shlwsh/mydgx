# Qwen4-35B-A3B Atlas 单机安装与配置说明

- 版本：v1.0
- 日期：2026-12-15
- 适用：`cube-f22b`（`172.19.50.70` / `192.168.100.10`，GB10）
- 脚本：`scripts/qwen4_atlas_serve.py`，资产目录 `scripts/qwen4-atlas/`
- 关系：与双机 DeepSeek-V4-Flash（vLLM）及历史 Ollama Qwen4 **互斥抢统一内存**，不是同一套服务

## 1. 现行结论（2026-12-15 本机验收）

| 项 | 值 |
|---|---|
| 运行时 | Atlas Spark，镜像 `ghcr.io/atlas-inf/atlas-gb10:sha-e735f1b`（钉死 digest） |
| 权重 | `RadixArk/Qwen4-35B-A3B-NVFP4`（约 47 GB，11 个 safetensors） |
| 本机路径 | `~/.cache/models/Qwen4-35B-A3B-NVFP4` |
| 容器 | `qwen4-atlas`，仅 `127.0.0.1:8888` |
| 对外模型名 | `qwen4-35b-a3b-mtp` |
| 内存预算 | `--gpu-memory-utilization 0.44` → 约 **53.5 GiB** Atlas 预算；宿主机 used 约 **59 GiB** |
| 上下文 | `--max-seq-len 32768`；PLE 按需读盘（`ATLAS_PLE_RESIDENT=0`）以给 KV 留余量 |
| 投机解码 | MTP `--speculative --num-drafts 2` |
| 冒烟 | TTFT ≈ 80–95 ms，约 65–77 tok/s（短问答、`reasoning_effort=low`） |
| 并发压测 | 见 `docs/qwen4/Qwen4-Atlas性能分析报告_20261215.md`：C1≈79 / C8≈269 tok/s 聚合；C>8 仅排队 |

历史复现命令见仓库 `docs/qwen4/atlas_qwen36_qwen4_repro`（上游压测口径，默认 util 0.85 / 128K，本机会顶满统一内存，**不要直接照抄生产**）。

## 2. 前置条件

1. Docker + NVIDIA Container Toolkit（GB10 用 `--gpus all`）。
2. 能拉取 GHCR：本机 Docker daemon 需能访问 `ghcr.io`（若 shell 有代理而 daemon 没有，需给 systemd 配 `HTTP(S)_PROXY` 后 `daemon-reload && restart docker`）。
3. 权重已落盘。推荐 ModelScope（国内快）：

```bash
.venv/bin/pip install modelscope -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv/bin/modelscope download --model RadixArk/Qwen4-35B-A3B-NVFP4 \
  --local_dir ~/.cache/models/Qwen4-35B-A3B-NVFP4
```

也可用 `hf download`（需代理时去掉 `ALL_PROXY`/`all_proxy` 的 socks，只用 HTTP 代理，或设 `HF_ENDPOINT`）。

4. **先停 Ollama Qwen4**，避免抢内存：

```bash
docker update --restart=no qwen4-ollama qwen4-lan 2>/dev/null || true
docker stop qwen4-ollama 2>/dev/null || true
```

5. 起双机 DeepSeek vLLM 前必须停 Atlas：`python3 scripts/qwen4_atlas_serve.py stop --with-lan`。

## 3. 安装镜像

```bash
docker pull ghcr.io/atlas-inf/atlas-gb10:sha-e735f1b
```

拉不动时：在能访问 GHCR 的机器 `docker save`，再 `ssh ... docker load`。

## 4. 启动与停止

资产文件：

- `scripts/qwen4-atlas/qwen4.env`：配方钉死的 `ATLAS_*`（含 `ATLAS_PLE_RESIDENT=0`）
- `scripts/qwen4-atlas/nginx-lan.conf`：局域网反代样例（由 `apply-lan` 维护）

```bash
# 启动推理（约半分钟内 /v1/models 就绪）
python3 scripts/qwen4_atlas_serve.py start

# 启动推理 + 局域网 :11435
python3 scripts/qwen4_atlas_serve.py start --with-lan

# 状态 / 冒烟 / 停止
python3 scripts/qwen4_atlas_serve.py status
python3 scripts/qwen4_atlas_serve.py smoke
python3 scripts/qwen4_atlas_serve.py stop --with-lan
```

等价手工启动参数与脚本内 `atlas_run_args` 一致，关键项：

- `--gpu-memory-utilization 0.44`
- `--max-seq-len 32768 --max-num-seqs 8 --max-batch-size 8`
- `--kv-cache-dtype bf16 --lm-head-dtype fp8`
- `--speculative --num-drafts 2`
- `--vision-max-pixels 1048576`
- 模型挂载：`-v ~/.cache/models/Qwen4-35B-A3B-NVFP4:/models/Qwen4-35B-A3B-NVFP4:ro`
- **必须用本地路径** `serve /models/...`；仅 HF repo id 时，若 hub cache 只有元数据会报 “no weight files”。

## 5. 内存与性能取舍

| 旋钮 | 偏省内存（现行） | 偏压测/长上下文 |
|---|---|---|
| `gpu-memory-utilization` | `0.44`（≈53.5 GiB） | `0.85`（≈103 GiB，本机几乎吃满） |
| `ATLAS_PLE_RESIDENT` | `0`（NVMe 按需，KV 有余量） | `1`（约 +20.5 GiB 常驻，吞吐更稳） |
| `max-seq-len` | `32768` | `131072`（需更大 util，否则 KV≈0） |
| 并发 | `max-num-seqs=8` | `32`（配方默认） |

日志里关注一行：`KV cache: … budget; … pre-KV … → … GB for KV`。若 `for KV` 接近 0，说明权重+PLE 已占满预算，有效上下文会远小于 `max-seq-len`。

## 6. 验收

```bash
curl -sf --noproxy '*' http://127.0.0.1:8888/v1/models
curl -s --noproxy '*' http://127.0.0.1:8888/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen4-35b-a3b-mtp","messages":[{"role":"user","content":"用一句话介绍你自己"}],"max_tokens":64,"reasoning_effort":"low"}'
```

期望：`data[0].id == qwen4-35b-a3b-mtp`；回复在 `choices[0].message.content`，思考过程可能在 `reasoning_content`。

## 7. 已知问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `docker pull ghcr.io/...` 超时 | daemon 未走代理 | 给 docker.service 配 `HTTP(S)_PROXY` 后重启 Docker |
| `Model ... not found in HF cache` / `no weight files` | 只下了元数据或只用了 repo id | 用 ModelScope/HF 下全量到本地目录，`serve /models/...` |
| 主机 used ≈ 109 GiB | util 0.85 + PLE 常驻 + 128K | 改回 util 0.44 且 `ATLAS_PLE_RESIDENT=0` |
| 与 DeepSeek 同机 OOM | 统一内存互斥 | 起 vLLM 前 `stop --with-lan` |
| 短 `max_tokens` 时 `content` 为空 | 思考占满预算 | 加大 `max_tokens` 或 `reasoning_effort=low/none` |

## 8. 局域网入口

见现行 `docs-md/inference/Qwen4-Atlas局域网访问手册_v1.0_20261215.md`。端口仍为历史 `11435`，上游改为 Atlas `:8888`。
