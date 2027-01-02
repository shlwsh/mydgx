#!/usr/bin/env python3
"""在 DGX Spark 上部署和管理 MiniMax-H3-Image MXFP8 推理服务。"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPException
import io
import json
import logging
import os
from pathlib import Path
import struct
import subprocess
import tarfile
import threading
import time
from urllib.parse import quote
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener, urlopen


LOG = logging.getLogger("minimax-h3-image")
BASE_IMAGE = "lmsysorg/sglang@sha256:d4a56f6f9356539957974bb4008161b4c08d14a712805ff63eae526f36dbda71"
BASE_ARM64_MANIFEST = "sha256:59197db6ceaca76a7dba64fe10e45a067952ff97f63434c38df3ac149e50c193"
BASE_CONFIG = "sha256:97de25b16e73ac643699ed23a00fcbb436dae2a679c7fd4f9313b20ffbb11e6b"
BASE_LOCAL_IMAGE = "minimax-h3-image-base:sha256-d4a56f6f-arm64"
SOURCE_REVISION = "78567c4042a0a841fb8fc37050beebbfdc2f2cb3"
MODEL_REVISION = "8ced60068623def5b74b4d10558117cb61d6482d"
MODEL_REPO = "MiniMaxAI/MiniMax-H3-Image"
MIRROR_REPO = "minimax/MiniMax-H3-Image"
IMAGE = "minimax-h3-image:sglang-78567c4-mxfp8"
CONTAINER = "minimax-h3-image"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMP = PROJECT_ROOT / "temp" / "minimax-h3-image"
COMPONENTS = {"transformer", "text_encoder", "vae", "processor", "tokenizer", "scheduler"}
ROOT_FILES = {"LICENSE", "README.md", "model_index.json", "modular_model_index.json",
              "pdd_config.json", "pdd_fused_heads.safetensors"}
LOCAL_HTTP = build_opener(ProxyHandler({}))


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def read_json(url):
    with urlopen(url, timeout=60) as response:
        return json.load(response)


def get_manifest():
    """用发布仓库的固定版本核对镜像文件，避免混用不同版本。"""
    official = read_json(f"https://huggingface.co/api/models/{MODEL_REPO}/revision/{MODEL_REVISION}?blobs=true")
    mirror = read_json(f"https://modelscope.cn/api/v1/models/{MIRROR_REPO}/repo/files?Revision=master&Recursive=true")
    mirror_files = {entry["Path"]: entry for entry in mirror["Data"]["Files"] if entry.get("Type") != "tree"}
    files = []
    for entry in official["siblings"]:
        name = entry["rfilename"]
        if name not in ROOT_FILES and name.split("/")[0] not in COMPONENTS:
            continue
        mirrored = mirror_files.get(name, {})
        lfs_hash = entry.get("lfs", {}).get("sha256")
        if (mirrored.get("Size") != entry["size"] or not mirrored.get("Sha256")
                or lfs_hash and lfs_hash != mirrored["Sha256"]):
            raise RuntimeError(f"镜像文件与固定版本不符：{name}")
        files.append({"name": name, "size": entry["size"], "sha256": mirrored["Sha256"],
                      "git_sha1": None if lfs_hash else entry.get("blobId")})
    if len(files) < 40:
        raise RuntimeError("模型清单不完整")
    return files


def intact(path, entry):
    if not path.is_file() or path.stat().st_size != entry["size"]:
        return False
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != entry["sha256"]:
            return False
    if entry["git_sha1"]:
        with path.open("rb") as handle:
            digest = hashlib.sha1(f"blob {entry['size']}\0".encode())
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == entry["git_sha1"]
    return True


def download_file(model_dir, entry):
    path = model_dir / entry["name"]
    if intact(path, entry):
        LOG.info("已校验：%s", entry["name"])
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    url = f"https://modelscope.cn/models/{MIRROR_REPO}/resolve/master/{quote(entry['name'], safe='/')}"
    LOG.info("下载：%s（%.2f GB）", entry["name"], entry["size"] / 1e9)
    for attempt in range(4):
        # curl 的断点续传在每次重试时重新解析官方镜像的下载地址。
        try:
            if partial.is_file() and partial.stat().st_size == entry["size"]:
                if intact(partial, entry):
                    partial.replace(path)
                    return
                partial.unlink()
            run("curl", "--fail", "--location", "--silent", "--show-error", "--retry", "8",
                "--retry-delay", "3", "--connect-timeout", "20", "--speed-time", "90",
                "--speed-limit", "1024", "--continue-at", "-", "--output", str(partial), url)
            if not intact(partial, entry):
                raise RuntimeError(f"下载文件校验不通过：{entry['name']}")
            partial.replace(path)
            LOG.info("完成：%s", entry["name"])
            return
        except (subprocess.CalledProcessError, RuntimeError) as exc:
            LOG.warning("下载重试 %d/4：%s（%s）", attempt + 1, entry["name"], type(exc).__name__)
            if attempt == 3:
                raise
            time.sleep(5)


def download(args):
    model_dir = args.root / "models" / MODEL_REPO.split("/")[1]
    entries = get_manifest()
    LOG.info("官方镜像已核对 %d 个文件，共 %.2f GB", len(entries), sum(f["size"] for f in entries) / 1e9)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(download_file, model_dir, entry) for entry in sorted(entries, key=lambda f: -f["size"])]
        for future in futures:
            future.result()
    marker = args.root / "model-manifest.json"
    marker.write_text(json.dumps({"revision": MODEL_REVISION, "files": entries}, indent=2), encoding="utf-8")
    LOG.info("模型下载及逐文件完整性校验通过")


class DockerHubRegistry:
    """镜像大层拉取停滞时，用限长 HTTP Range 和原始摘要导入同一镜像。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.token = None
        self.expiry = 0

    def request(self, endpoint, headers=None):
        with self.lock:
            if time.monotonic() >= self.expiry:
                result = read_json("https://auth.docker.io/token?service=registry.docker.io&scope=repository:lmsysorg/sglang:pull")
                self.token = result["token"]
                self.expiry = time.monotonic() + max(30, result.get("expires_in", 300) - 30)
        request = Request("https://registry-1.docker.io/v2/lmsysorg/sglang/" + endpoint,
                          headers=headers or {})
        # Registry 的 Bearer token 仅用于首跳，勿跟随到对象存储重定向地址。
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return urlopen(request, timeout=45)


def registry_blob(registry, cache, descriptor):
    digest = descriptor["digest"].split(":", 1)[1]
    size = descriptor["size"]
    path = cache / digest
    entry = {"size": size, "sha256": digest, "git_sha1": None}
    if intact(path, entry):
        return path
    partial = path.with_suffix(".part")
    for attempt in range(2):
        failures = 0
        while not partial.exists() or partial.stat().st_size < size:
            offset = partial.stat().st_size if partial.exists() else 0
            end = min(size - 1, offset + 64 * 1024 ** 2 - 1)
            try:
                with registry.request("blobs/sha256:" + digest, {"Range": f"bytes={offset}-{end}"}) as response:
                    if response.status == 206:
                        if response.headers.get("Content-Range") != f"bytes {offset}-{end}/{size}":
                            raise RuntimeError("镜像层的 Content-Range 与请求不符")
                    elif response.status != 200 or offset != 0 or end != size - 1:
                        raise RuntimeError("镜像层不支持所需断点续传")
                    with partial.open("ab") as output:
                        remaining = end - offset + 1
                        while remaining:
                            data = response.read(min(1024 * 1024, remaining))
                            if not data:
                                raise OSError("镜像层下载未完成")
                            output.write(data)
                            remaining -= len(data)
                failures = 0
            except (OSError, RuntimeError, HTTPException) as exc:
                failures += 1
                LOG.warning("镜像层 %s 续传重试 %d/10：%s", digest[:12], failures, type(exc).__name__)
                if failures >= 10:
                    raise
                time.sleep(min(5 * failures, 30))
        if intact(partial, entry):
            partial.replace(path)
            LOG.info("镜像层完成：%s（%.2f GB）", digest[:12], size / 1e9)
            return path
        LOG.warning("镜像层 %s 摘要不符，重新下载", digest[:12])
        partial.unlink()
    raise RuntimeError(f"镜像层校验失败：{digest}")


def import_registry_base(args):
    registry = DockerHubRegistry()
    cache = args.root / "base-blobs"
    cache.mkdir(parents=True, exist_ok=True)
    with registry.request("manifests/" + BASE_ARM64_MANIFEST,
                          {"Accept": "application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json"}) as response:
        raw = response.read()
    if hashlib.sha256(raw).hexdigest() != BASE_ARM64_MANIFEST.split(":", 1)[1]:
        raise RuntimeError("ARM64 基础镜像清单摘要不符")
    manifest = json.loads(raw)
    if manifest["config"]["digest"] != BASE_CONFIG:
        raise RuntimeError("ARM64 基础镜像配置摘要不符")
    descriptors = [manifest["config"], *manifest["layers"]]
    LOG.info("直接续传官方 ARM64 镜像，共 %.2f GB", sum(d["size"] for d in descriptors) / 1e9)
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(registry_blob, registry, cache, desc)
                   for desc in sorted(descriptors, key=lambda desc: -desc["size"])]
        for future in futures:
            future.result()
    config_name = BASE_CONFIG.split(":", 1)[1] + ".json"
    layer_names = [desc["digest"].split(":", 1)[1] + "/layer.tar" for desc in manifest["layers"]]
    archive_manifest = json.dumps([{"Config": config_name, "RepoTags": [BASE_LOCAL_IMAGE], "Layers": layer_names}]).encode()
    # 直接流式导入，省去额外的一份 16 GB tar 文件；Docker 验证各层的解压摘要。
    with subprocess.Popen(["docker", "load"], stdin=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdin, mode="w|") as archive:
            info = tarfile.TarInfo("manifest.json")
            info.size = len(archive_manifest)
            archive.addfile(info, io.BytesIO(archive_manifest))
            archive.add(cache / BASE_CONFIG.split(":", 1)[1], arcname=config_name)
            for desc, name in zip(manifest["layers"], layer_names):
                archive.add(cache / desc["digest"].split(":", 1)[1], arcname=name)
        process.stdin.close()
        if process.wait() != 0:
            raise RuntimeError("Docker 基础镜像导入失败")
    check = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}} {{.Architecture}}", BASE_LOCAL_IMAGE], text=True).strip()
    if check != f"{BASE_CONFIG} arm64":
        raise RuntimeError(f"导入的基础镜像配置或架构不符：{check}")
    LOG.info("基础镜像摘要及 ARM64 架构验证通过")


def build(args):
    source = args.root / "sglang"
    source.mkdir(parents=True, exist_ok=True)
    if not (source / ".git").exists():
        run("git", "-C", str(source), "init")
        run("git", "-C", str(source), "remote", "add", "origin", "https://github.com/sgl-project/sglang.git")
    revision = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True, text=True)
    if revision.stdout.strip() != SOURCE_REVISION:
        run("git", "-C", str(source), "fetch", "--depth=1", "origin", SOURCE_REVISION)
        run("git", "-C", str(source), "checkout", "--detach", "FETCH_HEAD")
    if subprocess.run(["docker", "image", "inspect", IMAGE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        LOG.info("运行镜像已存在：%s", IMAGE)
        return
    local_base = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}} {{.Architecture}}", BASE_LOCAL_IMAGE], capture_output=True, text=True)
    if local_base.stdout.strip() == f"{BASE_CONFIG} arm64":
        base_image = BASE_LOCAL_IMAGE
    elif args.registry_range:
        import_registry_base(args)
        base_image = BASE_LOCAL_IMAGE
    else:
        run("docker", "pull", "--platform", "linux/arm64", BASE_IMAGE)
        base_image = BASE_IMAGE
    dockerfile = TEMP / "Dockerfile"
    TEMP.mkdir(parents=True, exist_ok=True)
    dockerfile.write_text(f"""FROM {base_image}
WORKDIR /workspace/sglang
COPY . /workspace/sglang
ENV CARGO_TARGET_DIR=/tmp/h3-image-spark-build
RUN python3 -m pip install setuptools-rust setuptools-scm wheel && \\
    python3 -m pip install --no-build-isolation -e 'python[diffusion]' && \\
    python3 -m pip uninstall -y flashinfer-jit-cache-sm80 flashinfer-jit-cache-sm89 flashinfer-jit-cache-sm90a flashinfer-jit-cache-sm100a flashinfer-jit-cache-sm103a flashinfer-jit-cache-sm110a flashinfer-jit-cache-sm120f flashinfer-jit-cache-sm121a && \\
    python3 -m pip install --no-deps flash-attn-4==4.0.0b38 && \\
    python3 -m pip install --no-deps flashinfer-cubin==0.7.3 --index-url https://flashinfer.ai/whl/ && \\
    python3 -m pip install --no-deps flashinfer-jit-cache==0.7.3+cu130 --index-url https://flashinfer.ai/whl/cu130
""", encoding="utf-8")
    command = ["docker", "build", "--network", "host", "--progress", "plain", "-t", IMAGE, "-f", str(dockerfile)]
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"):
        if os.getenv(name):
            command += ["--build-arg", name]
    run(*command, str(source))
    run("docker", "run", "--rm", "--gpus", "all", "--entrypoint", "python3", IMAGE, "-c",
        "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0)); assert torch.cuda.get_device_capability(0) == (12,1)")


def start(args):
    model_dir = args.root / "models" / MODEL_REPO.split("/")[1]
    marker = args.root / "model-manifest.json"
    if not marker.is_file() or json.loads(marker.read_text())["revision"] != MODEL_REVISION:
        raise RuntimeError("模型尚未完成下载和文件校验")
    if subprocess.run(["docker", "inspect", CONTAINER], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        run("docker", "start", CONTAINER)
        return
    cache = args.root / "runtime-cache"
    cache.mkdir(parents=True, exist_ok=True)
    # 注意：禁止对运行中的 NVIDIA GPU 容器执行 docker update（会破坏 cgroup v2 GPU 设备权限，
    # 导致后续 Triton load_binary / cuDNN 报 CUDA_ERROR_NOT_PERMITTED），因此直接创建时设定 restart 策略。
    run("docker", "run", "-d", "--name", CONTAINER, "--gpus", "all", "--memory", args.memory_limit,
        "--memory-swap", args.memory_limit, "--shm-size", "8g", "--cpus", "12", "--restart", "unless-stopped",
        "-p", f"127.0.0.1:{args.port}:{args.port}", "-v", f"{model_dir}:/models/h3:ro",
        "-v", f"{cache}:/root/.cache", "-e", "HF_HUB_OFFLINE=1", "-e", "TRANSFORMERS_OFFLINE=1",
        "--entrypoint", "sglang", IMAGE, "serve", "--model-path", "/models/h3",
        "--component-paths.text_encoder", "/models/h3/text_encoder", "--quantization", "mxfp8",
        "--component-quantizations.text_encoder", "mxfp8", "--component-attention-backends.transformer",
        "fp8_fa_sm120", "--component-attention-backends.text_encoder", "torch_cudnn_sdpa",
        "--component-residency", "all=resident", "--minimax-h3-adaln-online", "true",
        "--host", "0.0.0.0", "--port", str(args.port), "--warmup-mode", "off")


def wait_ready(args):
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        status = subprocess.run(["docker", "inspect", "--format", "{{.State.Status}}", CONTAINER], capture_output=True, text=True)
        if status.stdout.strip() != "running":
            raise RuntimeError("服务容器已退出，请查看 docker logs minimax-h3-image")
        try:
            with LOCAL_HTTP.open(f"http://127.0.0.1:{args.port}/health", timeout=5) as response:
                if response.status == 200:
                    LOG.info("服务健康检查通过")
                    return
        except HTTPError as exc:
            detail = exc.read(4096).decode(errors="replace")
            if '"unhealthy"' in detail:
                raise RuntimeError(f"推理进程异常：{detail}") from exc
        except OSError:
            pass
        time.sleep(10)
    raise TimeoutError("服务在 30 分钟内未就绪")


def smoke(args):
    wait_ready(args)
    payload = json.dumps({"prompt": "A small ceramic cup on a wooden tabletop beside a window, soft natural daylight, detailed realistic photograph.",
                          "size": "2048x2048", "seed": 42, "response_format": "b64_json"}).encode()
    request = Request(f"http://127.0.0.1:{args.port}/v1/images/generations", data=payload,
                      headers={"Content-Type": "application/json"}, method="POST")
    started = time.monotonic()
    with LOCAL_HTTP.open(request, timeout=900) as response:
        image = base64.b64decode(json.load(response)["data"][0]["b64_json"], validate=True)
    if image[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", image[16:24]) != (2048, 2048):
        raise RuntimeError("返回图片格式或尺寸不正确")
    TEMP.mkdir(parents=True, exist_ok=True)
    output = TEMP / "smoke.png"
    output.write_bytes(image)
    LOG.info("2K 文生图验收通过，耗时 %.2f 秒，输出 %s", time.monotonic() - started, output)


def deploy(args):
    args.root.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        download_task = pool.submit(download, args)
        build_task = pool.submit(build, args)
        download_task.result()
        build_task.result()
    start(args)
    smoke(args)


def status(args):
    run("docker", "ps", "-a", "--filter", f"name=^{CONTAINER}$")
    try:
        with LOCAL_HTTP.open(f"http://127.0.0.1:{args.port}/health", timeout=5) as response:
            LOG.info("API 健康检查 HTTP %d", response.status)
    except HTTPError as exc:
        LOG.warning("API 未就绪，HTTP %d：%s", exc.code, exc.read(4096).decode(errors="replace"))
    except OSError as exc:
        LOG.warning("API 未连接：%s", exc)
    run("free", "-h")
    run("nvidia-smi")
    model_dir = args.root / "models" / MODEL_REPO.split("/")[1]
    if model_dir.exists():
        run("du", "-sh", str(model_dir))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("deploy", "download", "build", "start", "stop", "status", "smoke"))
    parser.add_argument("--root", type=Path, default=Path(os.getenv("MINIMAX_H3_IMAGE_ROOT", str(Path.home() / ".local/share/minimax-h3-image"))), help="模型和运行环境根目录")
    parser.add_argument("--port", type=int, default=int(os.getenv("MINIMAX_H3_IMAGE_PORT", "30000")), help="本机 API 端口")
    parser.add_argument("--workers", type=int, default=16, help="权重文件并行下载数")
    parser.add_argument("--memory-limit", default=os.getenv("MINIMAX_H3_IMAGE_MEMORY_LIMIT", "80g"), help="容器内存与 swap 上限，例如 80g")
    parser.add_argument("--registry-range", action="store_true", help="Docker 拉取停滞时，续传并按官方摘要导入 ARM64 基础镜像")
    args = parser.parse_args()
    args.root = args.root.expanduser().resolve()
    if args.workers < 1 or not 1 <= args.port <= 65535:
        parser.error("下载线程数及端口必须有效")
    actions = {"deploy": deploy, "download": download, "build": build, "start": start, "status": status, "smoke": smoke}
    if args.action == "stop":
        run("docker", "stop", "-t", "60", CONTAINER)
    else:
        actions[args.action](args)


if __name__ == "__main__":
    main()
