# MiniMax-H3-Image 单机部署与运维说明

- 版本：v1.1
- 日期：2026-12-30
- 适用范围：128 GB 统一内存的 DGX Spark（本次检查 `cube-0137`）
- 取代：`docs-md/archive/docs-md/inference/MiniMax-H3-Image单机部署可行性评估_v1.0_20261230.md`
- 本次变更：停用两项本机旧推理服务，固定 SGLang 源码和权重版本，增加镜像构建、断点续传及真实出图验收入口。
- 安装状态：2026-12-30 已在 `cube-0137` 上部署。2K 文生图、4K 文生图和 2K 单参考图编辑均已通过 HTTP 和 PNG 验收。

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

停服前两套 GPU 模型合计报告约 31.6 GiB GPU 内存。2026-12-30 09:47 已执行 `docker stop -t 30 qwen4-ollama qwen4-lan` 和 `systemctl --user disable --now chinese-decision.service`。两容器退出码均为 0，Chinese Decision 已停用且自启动已关闭。实际 `MemAvailable` 从 50 GiB 升至 105 GiB，used 从 69 GiB 降至 14 GiB，GPU 仅余桌面进程约 5 MiB。服务自身统计显示 Chinese Decision 自 12 月 10 日启动以来推理请求与决策均为 0。

## 2. 模型及部署路径

MiniMax-H3-Image 已发布模型权重，可本地进行文生图和参考图编辑。扩散模型为 33.1B 参数，原精度发布权重约 68.65 GB，另需 MiniMax-H3 的 Qwen3-VL 文本编码器约 66.7 GB。按需下载约 135 GB，官方可选提示词扩展模型另需 17.9 GB。磁盘规划建议预留约 200 GB 以上用于权重、镜像和缓存。

| 方案 | 资源依据 | 可行性 |
|---|---|---|
| SGLang 原精度 | 单 GB10 已有实测，启动前需至少 106 GiB 可用统一内存，CUDA reserved 峰值约 91 GiB | 硬件支持，当前工作负载下余量不足 |
| SGLang MXFP8（DiT、文本编码器）+ FP8 attention | 单 GB10 已有公开实测，本机 4K 请求采样的 GPU 进程峰值 51.72 GiB | 已在本机部署并通过文生图和单参考图编辑验收 |
| ComfyUI INT8 | DiT 21 GB、文本编码器 25.28 GB、VAE 1.17 GB，三个文件约 47.45 GB | 图形化工作流备选；官方模板可选 7.34 GB 提示词扩展模型，需验证 ARM64 内核和本机运行余量 |

### SGLang 单台 DGX Spark 性能参考

下表为公开的热启动推理管线中位耗时，含六步扩散，未含服务启动、HTTP、PNG 编码和客户端保存。量化可能改变图像细节、构图和参考图一致性。

| 工作负载 | 原精度 | MXFP8 + FP8 attention |
|---|---:|---:|
| 2048×2048 文生图 | 16.21 s | 10.99 s |
| 4736×3552 文生图 | 84.96 s | 56.31 s |
| 4096×4096 单参考图编辑 | 98.83 s | 62.78 s |

## 3. 安装与验收

入口脚本为 `scripts/minimax_h3_image_serve.py`。使用 Python 标准库和已有 Git、curl、Docker，不引入项目 Python 第三方依赖。

- 固定 ARM64 基础镜像 `lmsysorg/sglang@sha256:d4a56f6f9356539957974bb4008161b4c08d14a712805ff63eae526f36dbda71`。
- 固定 SGLang 源码 `78567c4042a0a841fb8fc37050beebbfdc2f2cb3`，FlashInfer 0.7.3、FA4 4.0.0b38。
- Hugging Face 当前公开版本 `8ced60068623def5b74b4d10558117cb61d6482d`，包含单独的文本编码器文件。选择 transformer、text_encoder、VAE 等必需组件，排除重复的 diffusers 权重。官方 ModelScope 镜像逐文件核对大小和 LFS SHA-256 一致。57 个文件合计 135.38 GB。
- 镜像下载与权重下载并行。HF Xet 在本机出现请求重试，切换 ModelScope 后支持 curl 断点续传，下载完成再逐文件 SHA-256 校验，并校验 HF 小文件 Git blob SHA-1。
- Docker daemon 拉取大层长时间停滞时，使用 `--registry-range` 直接续传官方 ARM64 层，核验清单 `sha256:59197db6ceaca76a7dba64fe10e45a067952ff97f63434c38df3ac149e50c193` 及各压缩层 SHA-256，再流式 `docker load` 并核验配置摘要 `sha256:97de25b16e73ac643699ed23a00fcbb436dae2a679c7fd4f9313b20ffbb11e6b` 与架构。2026-12-30 已保留原拉取中约 8.08 GB 完整及续传层，避免重复下载。
- 2026-12-30 10:52 已成功导入基础镜像（38 GB 展开后），基础镜像内实测 PyTorch 2.14.1+cu130、CUDA 13.0、GB10 算力 12.1 和 BF16 矩阵运算正常。10:58 已构建 `minimax-h3-image:sglang-78567c4-mxfp8`，镜像 ID `sha256:6d2c6dcd27009b5b32086e251549314596553410b1fa3e0b5ff881b9eb26c4f4`（ARM64，约 41.1 GB）。
- 在最终镜像内已实测 FlashInfer 0.7.3；MXFP8 GEMM 相对误差 0.0375（阈值 0.05），FP8 attention 相对误差 0.0529、余弦 0.9986（阈值分别为 0.08、0.995），测试覆盖 SM121 内核执行。
- 使用 `--quantization mxfp8 --component-quantizations.text_encoder mxfp8 --component-attention-backends.transformer fp8_fa_sm120` 在启动时在线量化。VAE 和 AdaLN 保留原精度。
- 本机停旧服务后可用约 105 GiB，略低于原精度 106 GiB 自动常驻阈值。MXFP8 采用显式 resident 和在线 AdaLN，容器限制 104 GiB 内存且禁用容器 swap，CPU 限制 12 核。
- 默认文本编码器 Torch SDPA 在单参考图编辑时触发 `CUDA_ERROR_NOT_PERMITTED` 和 `Failed to create CPU mapping`，调度进程退出。部署脚本显式指定 `--component-attention-backends.text_encoder torch_cudnn_sdpa` 后，通过编辑 → 2K 文生图 → 4K 文生图 → 编辑的连续回归。DiT 继续使用 `fp8_fa_sm120`，两个组件的线性层使用 MXFP8。

### 本次开始部署

```bash
python3 scripts/minimax_h3_image_serve.py -h
python3 scripts/minimax_h3_image_serve.py deploy --workers 28 --registry-range
```

默认权重和运行缓存位于 `~/.local/share/minimax-h3-image/`，端口 `127.0.0.1:30000`。环境变量 `MINIMAX_H3_IMAGE_ROOT` 和 `MINIMAX_H3_IMAGE_PORT` 可覆盖默认值。首次部署通过用户级 transient service `minimax-h3-image-deploy.service` 持续运行，完整输出在仓库 `temp/minimax-h3-image/deploy.log`。

```bash
systemctl --user show minimax-h3-image-deploy.service -p ActiveState -p SubState -p Result
tail -f temp/minimax-h3-image/deploy.log
python3 scripts/minimax_h3_image_serve.py status
```

成功验收的标志为容器 `minimax-h3-image` 正常运行，`/health` 返回 200，并且 2048×2048 PNG 生成成功。部署脚本在验收后设置容器 `unless-stopped` 自动重启策略。

### 本机验收结果

2026-12-30 12:27 完成全部 57 个文件的下载和校验，12:34 完成首次 2K 出图。13:34 完成切换 cuDNN 后的连续回归，所有 API 请求均为 HTTP 200，生成的 PNG 均可正常解码。

| 请求 | HTTP 耗时 | 最低可用统一内存 | 样图 |
|---|---:|---:|---|
| 2048×2048 单参考图编辑，首次 | 42.17 s | 55.40 GiB | `temp/minimax-h3-image/smoke-edit.png` |
| 2048×2048 文生图 | 17.09 s | 56.56 GiB | `temp/minimax-h3-image/verified-2k.png` |
| 4096×4096 文生图 | 56.93 s | 54.41 GiB | `temp/minimax-h3-image/verified-4k.png` |
| 4K 文生图后再次编辑同一参考图 | 16.50 s | 56.25 GiB | `temp/minimax-h3-image/smoke-edit-repeat.png` |

端口只绑定本机回环。文生图使用 `POST /v1/images/generations`，参考图编辑使用 `POST /v1/images/edits`，参考图以 multipart 的 `image` 字段上传。若用 `response_format=url`，按返回的 `/v1/images/<请求 ID>/content` 下载 PNG。

### 日常管理

```bash
python3 scripts/minimax_h3_image_serve.py start
python3 scripts/minimax_h3_image_serve.py smoke
python3 scripts/minimax_h3_image_serve.py stop
```

如需恢复旧服务，先停止 H3-Image，再 `docker start qwen4-ollama qwen4-lan` 或 `systemctl --user enable --now chinese-decision.service`。模型卷和已下载权重保留。

模型采用 MiniMax-H3-Image Community License。提供第三方托管服务，或使用者及关联方年化营收超过 100 万美元时，许可第 IV 节要求事先取得额外书面授权。对外服务前按原许可核查。

## 4. 参考资料

- [MiniMax 官方模型卡及文件大小](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image)
- [SGLang 单 GB10 部署配方、内存和实测性能](https://docs.sglang.io/cookbook/diffusion/MiniMax/MiniMax-H3-Image)
- [ComfyUI 官方工作流及量化权重说明](https://docs.comfy.org/tutorials/image/minimax/minimax-h3-image)
- [MiniMax-H3-Image 社区许可](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/blob/main/LICENSE)
