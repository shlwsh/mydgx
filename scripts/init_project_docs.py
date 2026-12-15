#!/usr/bin/env python3
"""把通用文档管理骨架初始化到任意项目根目录（幂等，不覆盖已有文件）。

其它项目可连同《通用项目文档管理规范》一起复制后执行。已存在的手册、索引、
规则和技能一律跳过；加 --force 只覆盖本脚本生成的模板文件（仍不删除用户正文）。

示例：
    python3 scripts/init_project_docs.py --root /path/to/other-project --dry-run
    python3 scripts/init_project_docs.py --root /path/to/other-project --copy-spec
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from datetime import date
from pathlib import Path

LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger("init_project_docs")

SOURCE_ROOT = Path(__file__).resolve().parent.parent
KNOWHOW_SRC = SOURCE_ROOT / "scripts" / "knowhow" / "knowhow.py"
SPEC_GLOB = "通用项目文档管理规范_v*.md"

DEFAULT_CATEGORIES = [
    {"id": "guide", "dir": "docs-md/guide", "title": "使用说明与上手"},
    {"id": "ops", "dir": "docs-md/ops", "title": "部署、配置与运维"},
    {"id": "incident", "dir": "docs-md/incident", "title": "故障记录与排障"},
    {"id": "dev", "dir": "docs-md/dev", "title": "开发环境与工程规范"},
    {"id": "reports", "dir": "docs-md/reports", "title": "汇报、讨论稿与演示"},
]

HANDBOOK = """# 项目说明手册

> 本文件是仓库的**现行说明入口**。开工前按任务查这里，再打开对应原文。
> 现行文档在 `docs-md/` 分类目录。历史版本在 `docs-md/archive/`。
> 凭证、密钥、密码不写入本文。
> 文档怎么建、改、归档：先读 `docs-md/dev/` 下现行《通用项目文档管理规范》。

## 1. 怎么用这份手册

1. 先检索技巧索引：`python3 scripts/knowhow/knowhow.py search <关键词> --json`。命中后读条目 `doc`，有脚本先 `--dry-run` 或 `-h`。
2. 未命中再查第 3 节任务路由，只读状态为「现行」的原文。
3. 同一主题多份文档时，以第 4 节版本取舍为准。
4. 本文只保留任务入口、现行结论和可复用经验。操作步骤留在原文。
5. 新增或更新说明文档时，按通用文档管理规范执行，并在同一轮更新本文与 `scripts/knowhow/index.json`。

## 2. 现网口径

| 项 | 现行结论 | 依据 |
|---|---|---|
| （待填） | （待填，不要写密钥） | （现行文档路径） |

## 3. 按任务找文档

| 要做的事 | 先读 | 现行要点 |
|---|---|---|
| 不确定该读哪篇 | `scripts/knowhow/index.json` | 先 `search`，再打开现行文档 |
| 初始化或修订文档体系 | `docs-md/dev/` 下现行《通用项目文档管理规范》 | 同类型更新必须升版本并归档旧稿 |

## 4. 版本取舍

| 主题 | 采用 | 不要再当现行 |
|---|---|---|
| 文档管理 | `docs-md/dev/` 下现行通用规范 | 不要把 `docs-md/archive/` 里的旧稿当现行 |

## 5. 经验汇编

- 暂无。出现可复用结论时用一两句话写在这里，步骤仍留在原文。

## 6. 文档索引

状态：「现行」以此为准；「历史」只留归档；「素材」不单独改变操作。

分类目录以 `docs-md/categories.json` 为准。

| 文档 | 日期 | 状态 | 内容 |
|---|---|---|---|
| （初始化后补行） | | 现行 | |
"""

CATEGORIES_JSON = {
    "version": 1,
    "note": "AI 与人工选择新文档目录时只读本文件。新增分类要同时建目录并更新项目说明手册。",
    "categories": DEFAULT_CATEGORIES,
    "archive_dir": "docs-md/archive",
    "handbook": "项目说明手册.md",
    "knowhow_index": "scripts/knowhow/index.json",
    "temp_dir": "temp",
}

INDEX_JSON = {
    "version": 1,
    "updated": "1970-01-01",
    "description": "可复用技巧索引。开工前 search；索引不得指向 docs-md/archive/。",
    "entries": [
        {
            "id": "docs-management",
            "title": "文档管理（索引 / 创建 / 更新 / 归档 / 初始化）",
            "category": "dev",
            "triggers": ["文档", "归档", "手册", "knowhow", "初始化文档"],
            "summary": "先 search 再读手册；同类型更新升版本并归档。规范正文在 docs-md/dev/；初始化用 init_project_docs.py。",
            "doc": "项目说明手册.md",
            "scripts": ["scripts/knowhow/knowhow.py"],
            "usage": "python3 scripts/knowhow/knowhow.py search <关键词> --json",
            "updated": "1970-01-01",
            "verified_on": [],
        }
    ],
}


def stamp_index(payload: dict) -> dict:
    today = date.today().isoformat()
    payload = json.loads(json.dumps(payload))
    payload["updated"] = today
    for entry in payload.get("entries", []):
        entry["updated"] = today
    return payload

SCRIPT_INDEX = """# 脚本说明

日常入口放在 `scripts/`。新增或调整后更新本文件，并视需要更新《项目说明手册》与 knowhow 索引。

临时文件放根目录 `temp/`，不纳入 Git。

| 脚本 | 什么时候用 |
|---|---|
| `knowhow/knowhow.py` | 开工前检索已登记技巧；改索引后跑 `check` |
| `init_project_docs.py` | 把文档管理骨架初始化到本仓库或其它项目（已有文件不覆盖） |
"""

CURSOR_RULE = """---
description: 写说明文档前先检索 knowhow，再按通用文档管理规范创建、更新或归档
alwaysApply: true
---

# 文档管理

开工前在仓库根目录执行 `python3 scripts/knowhow/knowhow.py search <关键词> --json`。命中则读现行文档并复用脚本。

新增或更新 Markdown 说明时，读取 `docs-md/dev/` 下现行《通用项目文档管理规范》并按其步骤 ID 执行。同类型文档升版本后归档旧稿，同一轮更新 `项目说明手册.md` 与 `scripts/knowhow/index.json`。手册只原地更新。凭证不写入文档和索引。临时文件放 `temp/`。
"""

SKILL = """---
name: revise-project-docs
description: >-
  新增或更新说明文档时使用。先检索 knowhow 与《项目说明手册》；有同类型现行文档则升版本并归档旧稿，没有则按 docs-md/categories.json 新建。同一轮更新手册与 knowhow 索引。
---

# 修订项目文档

完整步骤以 `docs-md/dev/` 下现行《通用项目文档管理规范》为准。执行时在回复中标明步骤 ID（如 `CREATE-04`、`UPDATE-05`）。

根目录 `项目说明手册.md` 只原地更新，不归档。分类目录只从 `docs-md/categories.json` 读取，不要自造平行文档树。
"""

GITIGNORE_LINES = ["temp/", ".env"]


def find_spec() -> Path | None:
    folder = SOURCE_ROOT / "docs-md" / "dev"
    matches = sorted(folder.glob(SPEC_GLOB))
    return matches[-1] if matches else None


def write_text(path: Path, text: str, dry_run: bool, force: bool) -> str:
    if path.exists() and not force:
        logger.info("跳过已存在：%s", path)
        return "skip"
    logger.info("%s：%s", "将写入" if dry_run else "写入", path)
    if dry_run:
        return "dry-run"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return "write"


def ensure_dir(path: Path, dry_run: bool) -> None:
    logger.info("%s目录：%s", "将创建" if dry_run else "确保", path)
    if not dry_run:
        path.mkdir(parents=True, exist_ok=True)
        keep = path / ".gitkeep"
        if not any(path.iterdir()) if path.exists() else True:
            if not keep.exists():
                keep.write_text("", encoding="utf-8")


def ensure_gitignore(root: Path, dry_run: bool) -> None:
    path = root / ".gitignore"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    missing = [line for line in GITIGNORE_LINES if line not in existing.splitlines()]
    if not missing:
        logger.info(".gitignore 已包含 temp/ 与 .env")
        return
    logger.info("%s .gitignore 追加：%s", "将" if dry_run else "已", "、".join(missing))
    if dry_run:
        return
    suffix = "" if existing.endswith("\n") or not existing else "\n"
    path.write_text(existing + suffix + "\n".join(missing) + "\n", encoding="utf-8")


def copy_knowhow(root: Path, dry_run: bool, force: bool) -> None:
    dest = root / "scripts" / "knowhow" / "knowhow.py"
    if dest.exists() and not force:
        logger.info("跳过已存在：%s", dest)
        return
    if not KNOWHOW_SRC.is_file():
        logger.warning("源 knowhow.py 不存在，请按规范手工放入：%s", KNOWHOW_SRC)
        return
    logger.info("%s knowhow.py → %s", "将复制" if dry_run else "复制", dest)
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(KNOWHOW_SRC, dest)


def copy_spec(root: Path, dry_run: bool, force: bool) -> None:
    src = find_spec()
    if src is None:
        logger.warning("未找到通用规范源文件，跳过 --copy-spec")
        return
    dest = root / "docs-md" / "dev" / src.name
    if dest.exists() and not force:
        logger.info("跳过已存在：%s", dest)
        return
    logger.info("%s规范：%s", "将复制" if dry_run else "复制", dest)
    if dry_run:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    index = root / "scripts" / "knowhow" / "index.json"
    if index.is_file():
        data = json.loads(index.read_text(encoding="utf-8"))
        for entry in data.get("entries", []):
            if entry.get("id") == "docs-management":
                entry["doc"] = f"docs-md/dev/{src.name}"
        index.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        logger.info("已把 knowhow docs-management.doc 指向 %s", src.name)


def init_tree(root: Path, dry_run: bool, force: bool, copy_spec_flag: bool) -> None:
    root = root.resolve()
    logger.info("目标项目根：%s", root)
    if not dry_run:
        root.mkdir(parents=True, exist_ok=True)

    for item in DEFAULT_CATEGORIES:
        ensure_dir(root / item["dir"], dry_run)
    ensure_dir(root / "docs-md" / "archive", dry_run)
    ensure_dir(root / "temp", dry_run)

    write_text(root / "项目说明手册.md", HANDBOOK, dry_run, force)
    write_text(
        root / "docs-md" / "categories.json",
        json.dumps(CATEGORIES_JSON, ensure_ascii=False, indent=2) + "\n",
        dry_run,
        force,
    )
    index = stamp_index(INDEX_JSON)
    write_text(
        root / "scripts" / "knowhow" / "index.json",
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        dry_run,
        force,
    )
    write_text(root / "scripts" / "脚本说明.md", SCRIPT_INDEX, dry_run, force)
    write_text(root / ".cursor" / "rules" / "project-docs.mdc", CURSOR_RULE, dry_run, force)
    write_text(
        root / ".cursor" / "skills" / "revise-project-docs" / "SKILL.md",
        SKILL,
        dry_run,
        force,
    )
    copy_knowhow(root, dry_run, force)
    ensure_gitignore(root, dry_run)
    if copy_spec_flag:
        copy_spec(root, dry_run, force)
    logger.info("初始化结束。下一步：把通用规范放到 docs-md/dev/，再运行 knowhow.py check")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="初始化通用项目文档管理骨架（幂等）")
    parser.add_argument("--root", default=".", help="目标项目根目录，默认当前目录")
    parser.add_argument("--dry-run", action="store_true", help="只打印将创建的路径，不写文件")
    parser.add_argument(
        "--force",
        action="store_true",
        help="覆盖本脚本的模板文件（项目说明手册、索引、规则、技能）。不要用来覆盖正文文档",
    )
    parser.add_argument(
        "--copy-spec",
        action="store_true",
        help="把本仓库 docs-md/dev 下的《通用项目文档管理规范》复制到目标项目",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser()
    if args.force and args.dry_run:
        logger.info("dry-run 与 force 同时给出：只预览，不覆盖")
    init_tree(root, args.dry_run, args.force and not args.dry_run, args.copy_spec)
    return 0


if __name__ == "__main__":
    sys.exit(main())
