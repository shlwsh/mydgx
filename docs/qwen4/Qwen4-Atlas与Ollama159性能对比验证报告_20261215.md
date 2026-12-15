# Qwen4：本机 Atlas vs node159 Ollama 性能对比验证报告

- 日期：2026-12-15
- 压测机 / 客户端：`cube-f22b`
- 工具：`docs/qwen4/bench_qwen_dflash2_concurrency.py`（流式、零第三方依赖）
- 原始数据：`temp/qwen4-atlas/bench-compare/`

相关说明：

- 本机 Atlas：`docs-md/inference/Qwen4-Atlas单机安装与配置说明_v1.0_20261215.md`
- node159 Ollama：`docs-md/inference/Qwen4-35B-A3B内网访问与运维手册_v1.1_20261209.md`
- 本机单机压测：`docs/qwen4/Qwen4-Atlas性能分析报告_20261215.md`

---

## 1. 结论摘要

在**同一客户端、同一局域网 OpenAI 入口形态、同一负载参数**下对比：

| 维度 | 本机 Atlas（f22b） | node159 Ollama（0137） | 对比 |
|---|---|---|---|
| 单流聚合吞吐 (C=1) | **86.4 tok/s** | **72.9 tok/s** | Atlas 高约 **19%** |
| 最佳聚合吞吐 | **282.7 tok/s @ C=8** | **104.5 tok/s @ C=2** | Atlas 高约 **2.7×** |
| 并行扩展 | C1→C8 持续上升 | C≥2 基本封顶，C≥4 TTFT 崩到秒级 | Atlas 并行明显更强 |
| 短提示 TTFT (C=1) | **101 ms** | **265 ms** | Atlas 更快约 **2.6×** |
| 长提示 TTFT (ISL≈2048, C=1) | **70 ms** | **873 ms** | Atlas 更快约 **12×**（见 §4 注） |
| 热驻内存 | 主机 used ≈ **60 GiB**（util 0.44） | 模型热驻 ≈ **22 GB**（主机 used ≈71 GiB） | Ollama 更省显存/统一内存 |

**一句话**：Atlas 在吞吐与并行上全面领先；Ollama 以约 1/3 的模型热驻内存换取可用性能，适合省内存节点，但不适合高并发。

---

## 2. 对比对象与口径

| 项 | 本机 `cube-f22b` | node159 `cube-0137` |
|---|---|---|
| 入口（本次压测） | `http://172.19.50.70:11435` | `http://172.19.49.159:11435` |
| 后端 | Atlas `sha-e735f1b` → `:8888` | Ollama `0.40.21` → `:11434` |
| 模型 ID | `qwen4-35b-a3b-mtp` | `qwen4:35b-a3b-q4_K_M` |
| 权重 | NVFP4（RadixArk） | GGUF Q4_K_M |
| 内存相关 | util **0.44**，seqs=**8**，PLE 按需 | 热驻 **~22 GB**，`NUM_PARALLEL=**2**`，ctx=16384，KV=`q8_0` |
| 投机 | MTP K=2 | 无（llama.cpp runner） |

压测公共参数：

- `isl=128`，`osl=512`，`class=code`，`reasoning=none`，`reps=2`，`warmup=2`
- `temperature=0`，流式统计聚合 tok/s / 单请求 p50 / TTFT / TPOT
- 两端均经 nginx `:11435`，从 f22b 发起，避免「回环 vs 跨机」不公

> 注意：这不是同权重、同内核的 A/B；是**现网两套可服务配置**的端到端对比。

---

## 3. 主结果：短提示并发阶梯

设定：`isl=128`，`osl=512`，`code`，`reasoning=none`。

### 3.1 本机 Atlas（LAN）

| C | 聚合 Mean (tok/s) | 单请求 p50 | TTFT p50 (ms) | TPOT p50 (ms) | 有效 |
|---:|---:|---:|---:|---:|:---:|
| 1 | **86.4** | 87.7 | 100.8 | 11.40 | 2/2 |
| 2 | **136.5** | 70.4 | 130.8 | 14.21 | 4/4 |
| 4 | **205.7** | 55.6 | 192.8 | 18.01 | 8/8 |
| 8 | **282.7** | 40.8 | 334.9 | 24.54 | 16/16 |

### 3.2 node159 Ollama（LAN）

| C | 聚合 Mean (tok/s) | 单请求 p50 | TTFT p50 (ms) | TPOT p50 (ms) | 有效 |
|---:|---:|---:|---:|---:|:---:|
| 1 | **72.9** | 75.7 | 265.1 | 13.21 | 2/2 |
| 2 | **104.5** | 54.9 | 438.0 | 18.21 | 4/4 |
| 4 | **99.8** | 53.1 | **5122.7** | 18.86 | 8/8 |
| 8 | **102.2** | 53.1 | **15455.7** | 18.85 | 16/16 |

### 3.3 并排对比

| C | Atlas 聚合 | Ollama 聚合 | Atlas/Ollama | Atlas TTFT | Ollama TTFT |
|---:|---:|---:|---:|---:|---:|
| 1 | 86.4 | 72.9 | **1.19×** | 101 ms | 265 ms |
| 2 | 136.5 | 104.5 | **1.31×** | 131 ms | 438 ms |
| 4 | 205.7 | 99.8 | **2.06×** | 193 ms | **5.1 s** |
| 8 | 282.7 | 102.2 | **2.77×** | 335 ms | **15.5 s** |

### 3.4 并行能力解读

- **Atlas**：聚合吞吐随 C 单调上升至 C=8（与 `--max-num-seqs 8` 对齐）；TTFT 仍在亚秒级。
- **Ollama**：`OLLAMA_NUM_PARALLEL=2`，C=2 已接近峰值；C=4/8 聚合几乎不再增加，TTFT 进入秒～十余秒排队，属于**槽位耗尽后的排队延迟**，不是解码核变慢（单请求 p50 仍约 53 tok/s）。
- 因此「谁更能并行」：**Atlas 明显更强**；Ollama 适合 ≤2 路并发。

---

## 4. 长提示对照（ISL≈2048）

设定：`isl=2048`，`osl=256`，`prose`，`reasoning=none`，`levels=1,2`。

| 侧 | C | 聚合 Mean | 单请求 p50 | TTFT p50 (ms) |
|---|---:|---:|---:|---:|
| Atlas | 1 | 65.4 | 66.4 | 69.8 |
| Atlas | 2 | 103.3 | 58.6 | 511.3 |
| Ollama | 1 | 48.6 | 58.1 | 873.1 |
| Ollama | 2 | 68.5 | 44.6 | 1638.0 |

- 长提示下 Atlas 单流仍高约 **35%**（65 vs 49 tok/s），TTFT 优势更大。
- Atlas C=1 TTFT 出现约 70 ms 的偏低点，可能受前缀缓存 / 预热影响；即便按同会话更早回环测到的 ~300 ms 计，仍明显快于 Ollama 的 ~873 ms。报告以本轮实测表为准，并在此注明波动。

---

## 5. 内存与资源效率

| 指标 | Atlas (f22b) | Ollama (159) |
|---|---|---|
| 压测前/后主机 used | ≈60 / 60 GiB | ≈71 / 72 GiB |
| 框架报告的模型热驻 | Atlas 预算 ≈53.5 GiB（含 KV 预留） | `ollama ps` **22 GB** |
| available | ≈60 GiB | ≈47–48 GiB |
| 单位内存吞吐（粗算） | 282.7 / 60 ≈ **4.7 tok/s per GiB 主机** | 104.5 / 22 ≈ **4.8 tok/s per GiB 热驻**（若用主机 72 GiB 则 ≈1.5） |

粗算表明：Ollama 在「模型热驻体积」上更省；若看整机 used，Atlas 反而更干净（60 vs 72），且提供更高峰值吞吐。选型应同时看**峰值并发需求**与**是否与 DeepSeek 等抢内存**。

---

## 6. 方法与复现

```bash
# 本机 Atlas（局域网）
python3 docs/qwen4/bench_qwen_dflash2_concurrency.py \
  --url http://172.19.50.70:11435 --model qwen4-35b-a3b-mtp \
  --levels 1,2,4,8 --isl 128 --osl 512 --reps 2 \
  --class code --reasoning none \
  --out temp/qwen4-atlas/bench-compare/atlas_lan_ladder.json

# node159 Ollama
python3 docs/qwen4/bench_qwen_dflash2_concurrency.py \
  --url http://172.19.49.159:11435 --model 'qwen4:35b-a3b-q4_K_M' \
  --levels 1,2,4,8 --isl 128 --osl 512 --reps 2 \
  --class code --reasoning none \
  --out temp/qwen4-atlas/bench-compare/ollama159_lan_ladder.json
```

指标定义与 `Qwen4-Atlas性能分析报告_20261215.md` 相同（聚合 tok/s、单请求 p50、TTFT、TPOT）。

---

## 7. 选型建议

| 场景 | 更合适 |
|---|---|
| 多路并行 / 高聚合吞吐（C≥4） | **本机 Atlas** |
| 交互延迟敏感（短/长提示 TTFT） | **本机 Atlas** |
| 必须把 Qwen4 热驻压到 ~20 GB 量级 | **node159 Ollama** |
| 与 DeepSeek 双机抢统一内存时临时让路 | 两边都要停；Ollama 停掉后腾出更少，但绝对值仍看整机 |
| 客户端模型名 / `/api/*` 兼容 | Ollama；Atlas 仅 `/v1/*` + `qwen4-35b-a3b-mtp` |

若要在 159 上追齐并行，需要换 Atlas（或至少提高 Ollama `NUM_PARALLEL` 并接受内存上升），而不是只调客户端并发。

---

## 8. 附件

| 文件 | 内容 |
|---|---|
| `temp/qwen4-atlas/bench-compare/env.txt` | 两端内存与 `ollama ps` |
| `temp/qwen4-atlas/bench-compare/atlas_lan_ladder.{md,json}` | Atlas 短提示阶梯 |
| `temp/qwen4-atlas/bench-compare/ollama159_lan_ladder.{md,json}` | Ollama 短提示阶梯 |
| `temp/qwen4-atlas/bench-compare/atlas_lan_isl2048.{md,json}` | Atlas 长提示 |
| `temp/qwen4-atlas/bench-compare/ollama159_lan_isl2048.{md,json}` | Ollama 长提示 |
