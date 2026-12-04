#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D 盘空间清理：删除 p6-heco 实验临时目录与旧 Windows 安装镜像。

默认仅预演（dry-run），不改动文件；加 --apply 才真正删除。
只处理下列白名单目标，且默认跳过最近 7 天内改动过的目录，避免误删正在运行的实验。

目标：
1. D:\\work\\p6-heco\\heco\\.runtime-tmp\\heco-run-*   （实验临时克隆，git 已忽略）
2. D:\\work\\p6-heco\\heco\\runtime-tmp\\heco-run-*     （同类临时目录）
3. D:\\install\\zh-cn_windows_11_*.iso                （Windows 安装镜像）
4. D:\\Docker\\...\\docker_data.vhdx                  （已卸载 Docker Desktop 的残留虚拟盘）
5. D:\\work\\p6-heco\\heco-experiment-cache           （实验仓库缓存，可重建）

示例：
    .venv\\Scripts\\python.exe scripts\\cleanup_disk_tmp.py
    .venv\\Scripts\\python.exe scripts\\cleanup_disk_tmp.py --apply
    .venv\\Scripts\\python.exe scripts\\cleanup_disk_tmp.py --apply --min-age-days 30
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
LOGGER = logging.getLogger("cleanup_disk_tmp")


@dataclass
class Candidate:
    """待清理目标。"""

    path: Path
    kind: str  # dir | file
    pattern: str
    last_write: datetime
    size: int

    @property
    def gb(self) -> float:
        return self.size / (1024**3)


# 白名单：base 目录 + 名称模式，避免脚本被误改后删除任意路径
SPECS: list[tuple[str, str, str]] = [
    (r"D:\work\p6-heco\heco\.runtime-tmp", "heco-run-*", "dir"),
    (r"D:\work\p6-heco\heco\runtime-tmp", "heco-run-*", "dir"),
    (r"D:\install", "zh-cn_windows_11_*.iso", "file"),
    (r"D:\Docker\wsl\DockerDesktopWSL\disk", "docker_data.vhdx", "file"),
    (r"D:\work\p6-heco", "heco-experiment-cache", "dir"),
]


def init_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=LOG_FORMAT,
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def dir_size(path: Path) -> int:
    """统计目录逻辑大小（跳过无法访问的条目）。"""
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def collect(min_age_days: int) -> tuple[list[Candidate], list[Candidate]]:
    """按白名单收集可删除目标与因保护期跳过目标。"""
    ready: list[Candidate] = []
    skipped: list[Candidate] = []
    threshold = datetime.now() - timedelta(days=min_age_days)

    for base_text, pattern, kind in SPECS:
        base = Path(base_text)
        if not base.exists():
            LOGGER.warning("路径不存在，跳过：%s", base)
            continue

        for item in sorted(base.glob(pattern)):
            try:
                stat = item.stat()
            except OSError as exc:
                LOGGER.warning("无法读取 %s：%s", item, exc)
                continue

            size = dir_size(item) if kind == "dir" else stat.st_size
            candidate = Candidate(
                path=item,
                kind=kind,
                pattern=pattern,
                last_write=datetime.fromtimestamp(stat.st_mtime),
                size=size,
            )
            if candidate.last_write < threshold:
                ready.append(candidate)
            else:
                skipped.append(candidate)

    return ready, skipped


def remove(candidate: Candidate) -> bool:
    """删除单个目标；自动清除只读属性，失败时记录原因并返回 False。"""
    def clear_readonly(func, path, _exc):  # noqa: ANN001
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            raise

    for attempt in (1, 2):
        try:
            if candidate.kind == "dir":
                if sys.version_info >= (3, 12):
                    shutil.rmtree(candidate.path, onexc=clear_readonly)
                else:  # pragma: no cover - 兼容旧解释器
                    shutil.rmtree(candidate.path, onerror=clear_readonly)
            else:
                try:
                    candidate.path.unlink()
                except PermissionError:
                    os.chmod(candidate.path, stat.S_IWRITE)
                    candidate.path.unlink()
            return True
        except Exception as exc:  # noqa: BLE001
            if attempt == 1:
                time.sleep(1.0)
                continue
            LOGGER.error("删除失败：%s（%s）", candidate.path, exc)
    return False


def free_gb(path_text: str) -> float:
    return shutil.disk_usage(path_text).free / (1024**3)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="清理 D 盘 p6-heco 实验临时目录与旧 Windows 安装镜像（默认仅预演）。",
    )
    parser.add_argument("--apply", action="store_true", help="真正执行删除；不加则只预演")
    parser.add_argument("--min-age-days", type=int, default=7, help="仅处理最近修改早于该天数的目标，默认 7")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    init_logging(args.verbose)

    ready, skipped = collect(args.min_age_days)
    total = sum(item.size for item in ready)

    LOGGER.info("=" * 64)
    LOGGER.info("可清理目标：%d 项，合计 %.2f GB", len(ready), total / (1024**3))
    for item in sorted(ready, key=lambda x: x.size, reverse=True)[:20]:
        LOGGER.info("  %8.2f GB  %s  （最后写入 %s）", item.gb, item.path, item.last_write.strftime("%Y-%m-%d %H:%M"))

    if skipped:
        LOGGER.info("因未超过 %d 天保护期跳过：%d 项", args.min_age_days, len(skipped))

    if not ready:
        LOGGER.info("没有需要清理的目标。")
        return 0

    before = free_gb("D:\\")
    LOGGER.info("清理前 D 盘可用空间：%.2f GB", before)

    if not args.apply:
        LOGGER.info("当前为预演模式，未删除任何文件。确认无误后加 --apply 执行。")
        return 0

    started = time.time()
    removed = 0
    for index, item in enumerate(ready, 1):
        if remove(item):
            removed += 1
            LOGGER.debug("[%d/%d] 已删除 %s", index, len(ready), item.path)

    after = free_gb("D:\\")
    LOGGER.info("=" * 64)
    LOGGER.info(
        "删除完成：%d/%d 项，耗时 %.1f 秒；D 盘可用空间 %.2f GB -> %.2f GB（本次 +%.2f GB）",
        removed,
        len(ready),
        time.time() - started,
        before,
        after,
        after - before,
    )
    return 0 if removed == len(ready) else 1


if __name__ == "__main__":
    sys.exit(main())
