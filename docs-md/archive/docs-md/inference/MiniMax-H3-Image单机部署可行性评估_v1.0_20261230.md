# MiniMax-H3-Image 单机部署可行性评估

- 版本：v1.0
- 日期：2026-12-30
- 适用范围：128 GB 统一内存的 DGX Spark（本次检查 `cube-0137`）
- 验证范围：本机资源和网络连通性已检查，模型尚未下载或运行。性能数字来自 SGLang 公开实测。

## 1. 本机资源

| 项目 | 2026-12-30 检查结果 |
|---|---|
| GPU | NVIDIA GB10，计算能力 12.1（SM121） |
| CPU / 系统 | ARM64，20 核，Ubuntu 24.04.3 LTS |
| 驱动 / CUDA | 580.95.05 / 13.0 |
| 统一内存 | 标称 128 GB，Linux 可见 119.6 GiB，可用约 50 GiB |
| 磁盘 | 根分区可用约 987 GiB |
| 容器环境 | Docker 28.5.1（ARM64），已有 NVIDIA runtime |
| 网络 | Hugging Face、ModelScope 模型页面和 SGLang GitHub 页面均返回 HTTP 200，尚未测试大文件下载 |

### 当前内存占用

用 `free -h`、`nvidia-smi`、`docker stats --no-stream`、`systemd-cgtop -b -n 1 -m` 及 `/proc/meminfo` 核对。读取 cgroup 的 `memory.stat` 时，特别区分 `anon`、`file`、`shmem` 与 `inactive_file`。

| 项目 | 占用 | 依据 |
|---|---:|---|
| Qwen4 Ollama（常驻） | 23.31 GiB GPU | PID 31643，容器内 `ollama ps` 显示 100% GPU、Forever；Docker 内存约 21.5 GiB |
| Chinese Decision 4B BF16 | 8.25 GiB GPU | PID 2722，用户服务 `chinese-decision.service`，CPU 侧 PSS 约 1.56 GiB |
| Chrome / ChatGPT | 1.43 / 1.17 GiB | 可读进程的 PSS 汇总 |
| GNOME Shell / Nautilus | 0.84 / 0.68 GiB | 单进程 PSS；桌面相关子进程另有占用 |
| k3d 集群 | 约 2.2 GiB | 5 个容器的 Docker 内存用量合计 |
| xiaobei | 约 0.44 GiB | Docker 内存用量 |

GPU 内存、进程 PSS、Docker cgroup 的统计范围存在重叠，在 GB10 的统一内存架构下不能直接相加。宿主机 `free` 显示约 69 GiB used、50 GiB available、61 GiB buff/cache、13 GiB shared。`MemAvailable` 已考虑可回收页，文件缓存不能再叠加到可用内存。终端 cgroup 约 37.7 GiB 的用量中有约 35.5 GiB `inactive_file`，匿名内存约 0.57 GiB。

当前两套 GPU 模型合计报告约 31.6 GiB GPU 内存。单独卸载 Qwen4 后可用内存估计约 71–74 GiB，两套均卸载后约 80 GiB 以上。释放量以操作后重新读取 `MemAvailable` 和 `nvidia-smi` 为准。实际停服需结合现有客户端需求，本次只检查资源。

## 2. 模型及部署路径

MiniMax-H3-Image 已发布模型权重，可本地进行文生图和参考图编辑。扩散模型为 33.1B 参数，原精度发布权重约 68.65 GB，另需 MiniMax-H3 的 Qwen3-VL 文本编码器约 66.7 GB。按需下载约 135 GB，官方可选提示词扩展模型另需 17.9 GB。磁盘规划建议预留约 200 GB 以上用于权重、镜像和缓存。

| 方案 | 资源依据 | 可行性 |
|---|---|---|
| SGLang 原精度 | 单 GB10 已有实测，启动前需至少 106 GiB 可用统一内存，CUDA reserved 峰值约 91 GiB | 硬件支持，当前工作负载下余量不足 |
| SGLang MXFP8（DiT、文本编码器）+ FP8 attention | 单 GB10 已实测，CUDA reserved 峰值约 51.32 GiB | 卸载 Qwen4 后优先试用，仍需核验加载阶段及全主机内存峰值 |
| ComfyUI INT8 | DiT 21 GB、文本编码器 25.28 GB、VAE 1.17 GB，三个文件约 47.45 GB | 图形化工作流备选；官方模板可选 7.34 GB 提示词扩展模型，需验证 ARM64 内核和本机运行余量 |

### SGLang 单台 DGX Spark 性能参考

下表为公开的热启动推理管线中位耗时，含六步扩散，未含服务启动、HTTP、PNG 编码和客户端保存。量化可能改变图像细节、构图和参考图一致性。

| 工作负载 | 原精度 | MXFP8 + FP8 attention |
|---|---:|---:|
| 2048×2048 文生图 | 16.21 s | 10.99 s |
| 4736×3552 文生图 | 84.96 s | 56.31 s |
| 4096×4096 单参考图编辑 | 98.83 s | 62.78 s |

## 3. 后续安装与验收条件

1. 优先使用 SGLang 官方 DGX Spark ARM64 容器配方，选择 MXFP8 DiT + encoder、FP8 attention。公开实测组合使用驱动 580.173.02，与本机同属 580/CUDA 13.0 系列，但补丁版本不同。须先验证容器内 GB10 CUDA 兼容性。
2. 卸载 Qwen4 后重新核对统一内存，确认加载和生成阶段的系统余量。必要时再评估停用 `chinese-decision.service`。原精度仍按至少 106 GiB 可用内存核对。
3. 依官方配方准备独立容器与模型缓存。API 先在本机验证 `/v1/images/generations` 与 `/v1/images/edits`，从 2048×2048、单请求开始，再测试 4096×4096。
4. 以生成的真实 PNG、耗时、`MemAvailable`、swap 和 CUDA reserved 峰值作为验收依据。

模型采用 MiniMax-H3-Image Community License。提供第三方托管服务，或使用者及关联方年化营收超过 100 万美元时，许可第 IV 节要求事先取得额外书面授权。对外服务前按原许可核查。

## 4. 参考资料

- [MiniMax 官方模型卡及文件大小](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image)
- [SGLang 单 GB10 部署配方、内存和实测性能](https://docs.sglang.io/cookbook/diffusion/MiniMax/MiniMax-H3-Image)
- [ComfyUI 官方工作流及量化权重说明](https://docs.comfy.org/tutorials/image/minimax/minimax-h3-image)
- [MiniMax-H3-Image 社区许可](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/blob/main/LICENSE)
