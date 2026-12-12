# Qwen4 Ollama 单机服务部署与局域网反代说明

- 版本：v1.0
- 日期：2026-12-10
- 适用：cube-0137（`172.19.49.159`）、cube-f22b（`172.19.50.70`，手册中简称 Node0 / node70）
- 脚本：`scripts/deploy_qwen4_ollama.py`
- 关系：与双机 DeepSeek-V4-Flash（vLLM + LiteLLM）是两套独立服务，互不替代

## 1. 现状

Qwen4 是单机 Ollama 服务，不是双机 TP 推理。它在 cube-0137 上先落地，2026-12-10 复刻到 cube-f22b。

| 项 | cube-0137（首个实例） | cube-f22b（node70，2026-12-10） |
|---|---|---|
| Ollama 容器 | `qwen4-ollama`，`ollama/ollama:0.40.21` | 同名同镜像 |
| 模型 | `qwen4:35b-a3b-q4_K_M` | 同名同模型 |
| 模型卷 | `qwen4-ollama-models`（约 35 GB） | 同名卷 |
| 宿主机回环端口 | `127.0.0.1:11435` → 容器 `11434` | 同 |
| nginx 反代容器 | `qwen4-lan`，`nginx:1.30.8-alpine`，host 网络 | 同 |
| 局域网监听 | `172.19.49.159:11435`、`192.168.100.11:11435` | `172.19.50.70:11435`、`192.168.100.10:11435` |
| 允许来源 | `172.19.48.0/22`、`192.168.100.0/24` | 同 |
| 配置目录 | `~/.config/qwen4-lan/nginx.conf` | 同 |

模型详情：GGUF、Q4_K_M、参数规模报 56.4B、激活约 3B（`qwen4exp` 家族），上下文 16384，加载后占约 21–22 GB 统一内存，100% GPU。模型是本机用 GGUF 通过 `ollama create` 建的，**不在公共 registry 里**，所以换机器只能同步模型卷或重新提供同名 GGUF。

## 2. 容器参数

Ollama 容器从本机同名容器读取，两端保持一致：

| 变量 | 值 | 作用 |
|---|---|---|
| `OLLAMA_HOST` | `0.0.0.0:11434` | 容器内监听全部地址，由 `-p 127.0.0.1:11435:11434` 限制在宿主机回环 |
| `OLLAMA_MODELS` 以外的卷 | `qwen4-ollama-models:/root/.ollama` | 模型与 manifest 持久化 |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` | 压 KV cache，省统一内存 |
| `OLLAMA_CONTEXT_LENGTH` | `16384` | 单请求上下文 |
| `OLLAMA_NUM_PARALLEL` | `2` | 并发槽位 |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | 只驻留一个模型 |
| `OLLAMA_KEEP_ALIVE` | `-1` | 常驻不卸载（注意显存占用） |
| `OLLAMA_FLASH_ATTENTION` | `1` | 开 flash attention |
| `OLLAMA_NO_CLOUD` | `1` | 禁止云端兜底 |

容器启动参数：`--restart unless-stopped --gpus all`。GPU 通过 Docker 的 `nvidia` runtime / CDI 提供，DGX Spark 上无需额外 `--device`。

nginx 容器：`--network host -v ~/.config/qwen4-lan/nginx.conf:/etc/nginx/nginx.conf:ro`。只放行三类路径：

- `GET /api/version`、`/api/tags`、`/api/ps`、`/v1/models`
- `POST /api/chat`、`/api/generate`、`/v1/chat/completions`
- 其余一律 404；来源网段之外一律 403

这样外部只能做模型发现和推理，不能 pull/delete 模型。

## 3. 复刻到新节点

一条命令完成镜像同步、模型卷同步、nginx 配置写入、容器重建和验收（在 cube-0137 上执行，因为模型卷在本机）：

```bash
python3 scripts/deploy_qwen4_ollama.py \
  --target 192.168.100.10 \
  --listen 172.19.50.70:11435 --listen 192.168.100.10:11435 \
  --smoke-test
```

推荐把目标地址和监听地址写进根目录 `.env`：

```dotenv
QWEN4_TARGET=192.168.100.10
QWEN4_TARGET_USER=winbot
QWEN4_LISTEN=172.19.50.70:11435,192.168.100.10:11435
```

之后只需 `python3 scripts/deploy_qwen4_ollama.py --smoke-test`。脚本默认幂等：远端卷体积不小于本机就跳过传输；容器同名会被删掉重建。

传输走 CX-7 直连口（`192.168.100.11 → 192.168.100.10`），2026-12-10 实测约 30–55 MB/s，35 GB 模型卷用了约 12 分钟。走管理网也行，但更慢且容易受无线干扰。

### 3.1 手工步骤（脚本不可用时）

1. 同步镜像：`docker save ollama/ollama:0.40.21 nginx:1.30.8-alpine | ssh winbot@192.168.100.10 'docker load'`
2. 建卷并传模型：两边都用 `--entrypoint tar` 起 ollama 镜像，本机 `tar -cf - .` 流到远端 `tar -xf -`。直接 `docker run <image> tar ...` 会报 `unknown command "tar" for "ollama"`，因为镜像 entrypoint 是 `/bin/ollama`。
3. 写 `~/.config/qwen4-lan/nginx.conf`，把 `listen` 换成目标机自己的地址。
4. 起容器：
   ```bash
   docker run -d --name qwen4-ollama --restart unless-stopped --gpus all \
     -p 127.0.0.1:11435:11434 -v qwen4-ollama-models:/root/.ollama \
     -e OLLAMA_HOST=0.0.0.0:11434 -e OLLAMA_NO_CLOUD=1 -e OLLAMA_CONTEXT_LENGTH=16384 \
     -e OLLAMA_KV_CACHE_TYPE=q8_0 -e OLLAMA_MAX_LOADED_MODELS=1 -e OLLAMA_KEEP_ALIVE=-1 \
     -e OLLAMA_NUM_PARALLEL=2 -e OLLAMA_FLASH_ATTENTION=1 ollama/ollama:0.40.21
   docker run -d --name qwen4-lan --restart unless-stopped --network host \
     -v ~/.config/qwen4-lan/nginx.conf:/etc/nginx/nginx.conf:ro nginx:1.30.8-alpine
   ```

## 4. 验收

“容器 Up、模型在列表里”不等于能生成，必须打一次真实请求：

```bash
curl -s http://172.19.50.70:11435/api/version
curl -s http://172.19.50.70:11435/api/tags
curl -s http://172.19.50.70:11435/v1/models
curl -s -m 300 http://172.19.50.70:11435/api/chat \
  -d '{"model":"qwen4:35b-a3b-q4_K_M","messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":false,"options":{"num_predict":48}}'
```

- `api/tags` 返回 200 且包含 `qwen4:35b-a3b-q4_K_M`
- chat 返回 `done:true`。该模型默认带思考过程，短 `num_predict` 时 `content` 可能为空、内容在 `thinking` 里，这是正常现象
- 从非允许网段访问应返回 403，`/api/pull` 等路径应返回 404/405

## 5. 资源与冲突

- GB10 是统一内存，Ollama 常驻约 21 GB。cube-f22b 同时是双机 DeepSeek 的 Rank0，**启动 vLLM 集群前先停 `qwen4-ollama`**，结束再按需拉起：
  ```bash
  docker stop qwen4-ollama && docker stop qwen4-lan
  ```
- 两个容器都是 `--restart unless-stopped`，机器重启或 Docker 重启会自己回来。长期让 DeepSeek 独占时，建议 `docker update --restart=no qwen4-ollama qwen4-lan`，或把 stop 写进集群启动脚本。
- `127.0.0.1:11435` 是 Ollama 宿主机端口，局域网地址的 11435 由 nginx 在 host 网络里占用；两者不在同一 IP 上，可以共存。
- 首次加载模型要等 GGUF 从 NVMe 读进统一内存，冷启动首包慢，不代表稳态吞吐。

## 6. 已知问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `docker run <ollama 镜像> tar` 报 `unknown command "tar" for "ollama"` | 镜像 entrypoint 是 `/bin/ollama` | 加 `--entrypoint tar`（或 `--entrypoint sh`） |
| 目标机 `docker pull` 无输出、镜像没出现 | 节点不能直连 Docker Hub | 从 cube-0137 `docker save | ssh 'docker load'` |
| 模型体积对不上、manifest 缺失 | 卷传输中断 | 重跑脚本并加 `--force-model`；脚本默认按体积跳过 |
| 返回内容为空但 `done:true` | 思考模型把内容放在 `thinking` | 调大 `num_predict`，或客户端读 `thinking` 字段 |

## 7. 2026-12-10 复刻记录（cube-f22b）

1. `docker save ollama/ollama:0.40.21 nginx:1.30.8-alpine | ssh winbot@192.168.100.10 'docker load'`
2. `docker volume create qwen4-ollama-models`，再以 `--entrypoint tar` 流式同步模型卷（约 37 GB 数据，约 12 分钟）
3. `python3 scripts/deploy_qwen4_ollama.py --target 192.168.100.10 --listen 172.19.50.70:11435 --listen 192.168.100.10:11435 --skip-images --skip-model --smoke-test`
4. 验收结果：
   - 远端 `ollama list`：`qwen4:35b-a3b-q4_K_M`，digest `2590105c1e3f`，与 cube-0137 一致
   - 远端 `ollama ps`：`22 GB`、`100% GPU`、`CONTEXT 16384`
   - `GET http://172.19.50.70:11435/api/version` → 200；`/api/tags` 含该模型
   - `POST /api/chat` → `done:true`，首包前完成模型加载，约 85 秒返回
   - `POST /api/pull` 与任意路径 → 404；允许网段之外由 nginx `deny all` 拦截
5. cube-f22b 上没有 vLLM watchdog 定时器，只有 `vllm-port-lockdown.service`（只管 `:18090` 的 iptables），不冲突；但双机 vLLM 真要启动前仍需先停 Ollama。
