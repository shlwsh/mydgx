#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/knowhow/knowhow.py - 项目技巧索引检索工具

用途：
    把仓库里已经验证过的部署、运维、排障技巧做成机器可读索引，供人和 AI
    开工前检索，避免重复踩坑或重复造轮子。索引数据在同目录 index.json。

常用命令：
    python3 scripts/knowhow/knowhow.py search 截图
    python3 scripts/knowhow/knowhow.py search "远程桌面 黑屏" --json
    python3 scripts/knowhow/knowhow.py list --category workstation
    python3 scripts/knowhow/knowhow.py show flameshot-install
    python3 scripts/knowhow/knowhow.py check

退出码：
    0 正常；1 参数错误或 check 发现问题；2 索引文件缺失或无法解析。
"""

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
INDEX_PATH = Path(__file__).resolve().with_name("index.json")
LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"

# 命中权重：越靠前越能代表这条技巧的适用场景
WEIGHTS = {"trigger": 6, "title": 4, "id": 3, "doc": 2, "summary": 2, "category": 1}


def ensure_venv() -> None:
    """存在项目根目录 .venv 时透明切到该解释器，保持与其他脚本一致。"""
    venv_python = (
        ROOT_DIR / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    )
    if not venv_python.is_file():
        return
    if Path(sys.executable).resolve() == venv_python.resolve():
        return
    if os.getenv("DGX_VENV_BOOTSTRAPPED"):
        return
    env = os.environ.copy()
    env["DGX_VENV_BOOTSTRAPPED"] = "1"
    sys.exit(subprocess.call([str(venv_python), *sys.argv], cwd=ROOT_DIR, env=env))


def setup_logger() -> logging.Logger:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
    return logging.getLogger("knowhow")


def load_index() -> dict:
    try:
        data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"索引文件不存在：{INDEX_PATH}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"索引文件解析失败：{INDEX_PATH}：{exc}")
    if not isinstance(data.get("entries"), list):
        raise SystemExit(f"索引格式错误：{INDEX_PATH} 缺少 entries 列表")
    return data


def entry_text(entry: dict) -> str:
    """把一条索引拼成可读文本，供 search/all/show 共用。"""
    doc = entry.get("doc", "")
    scripts = entry.get("scripts") or []
    lines = [f"[{entry['id']}] {entry.get('title', '')}  ({entry.get('category', '-')}，更新 {entry.get('updated', '-')})"]
    if doc:
        lines.append(f"    现行文档：{doc}")
    if scripts:
        lines.append(f"    复用脚本：{'、'.join(scripts)}")
    if entry.get("usage"):
        lines.append(f"    用法：{entry['usage']}")
    if entry.get("summary"):
        lines.append(f"    要点：{entry['summary']}")
    if entry.get("verified_on"):
        lines.append(f"    验证主机：{'、'.join(entry['verified_on'])}")
    return "\n".join(lines)


def score_entry(entry: dict, terms: list[str]) -> tuple[int, list[str]]:
    score = 0
    hits: list[str] = []
    title = str(entry.get("title", "")).lower()
    summary = str(entry.get("summary", "")).lower()
    entry_id = str(entry.get("id", "")).lower()
    category = str(entry.get("category", "")).lower()
    doc = str(entry.get("doc", "")).lower()
    triggers = [str(t).lower() for t in entry.get("triggers", [])]

    for term in terms:
        term_score = 0
        for trigger in triggers:
            # 双向包含：既能用「截图」命中「本机截图」，也能用「flameshot gui」命中「flameshot」
            if term in trigger or trigger in term:
                term_score = max(term_score, WEIGHTS["trigger"])
        if term in entry_id:
            term_score = max(term_score, WEIGHTS["id"])
        if term in title:
            term_score = max(term_score, WEIGHTS["title"])
        if term in doc:
            term_score = max(term_score, WEIGHTS["doc"])
        if term in summary:
            term_score = max(term_score, WEIGHTS["summary"])
        if term in category:
            term_score = max(term_score, WEIGHTS["category"])
        if term_score:
            score += term_score
            hits.append(term)
    return score, hits


def cmd_search(args: argparse.Namespace, entries: list[dict]) -> int:
    terms = [t.lower() for t in " ".join(args.query).split() if t.strip()]
    if not terms:
        print("请给出至少一个关键词，例如：knowhow.py search 截图", file=sys.stderr)
        return 1

    ranked = []
    for entry in entries:
        score, hits = score_entry(entry, terms)
        if score > 0:
            ranked.append((score, entry, hits))
    ranked.sort(key=lambda item: (-item[0], item[1].get("title", "")))

    results = [
        {**entry, "score": score, "hits": hits} for score, entry, hits in ranked[: args.limit]
    ]

    if args.json:
        print(json.dumps({"query": terms, "count": len(results), "results": results},
                         ensure_ascii=False, indent=2))
        return 0

    if not results:
        print(f"没有命中「{' '.join(terms)}」。先读 项目说明手册.md 第 3 节，"
              f"或直接用 knowhow.py list 浏览全部技巧。")
        return 0

    print(f"匹配到 {len(results)} 条（查询：{' '.join(terms)}）")
    print("─" * 60)
    for index, item in enumerate(results, 1):
        print(f"{index}. 命中：{' / '.join(item['hits'])}")
        print(entry_text(item))
        print()
    print("下一步：打开命中的现行文档执行；有脚本先加 --dry-run 预演。"
          "索引没覆盖的情况，处理完把结论补进 docs-md/ 与 index.json。")
    return 0


def cmd_list(args: argparse.Namespace, entries: list[dict]) -> int:
    items = [e for e in entries if not args.category or e.get("category") == args.category]
    if args.json:
        print(json.dumps({"count": len(items), "entries": items}, ensure_ascii=False, indent=2))
        return 0
    if not items:
        print(f"分类「{args.category}」下没有条目。")
        return 0
    for entry in items:
        print(entry_text(entry))
        print()
    return 0


def cmd_show(args: argparse.Namespace, entries: list[dict]) -> int:
    for entry in entries:
        if entry.get("id") == args.entry_id:
            if args.json:
                print(json.dumps(entry, ensure_ascii=False, indent=2))
            else:
                print(entry_text(entry))
            return 0
    print(f"找不到条目：{args.entry_id}。可用 knowhow.py list 查看全部 id。", file=sys.stderr)
    return 1


def cmd_check(args: argparse.Namespace, entries: list[dict], index: dict) -> int:
    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()
    required = ("id", "title", "category", "triggers", "summary", "doc")

    for entry in entries:
        entry_id = entry.get("id", "<无 id>")
        for field in required:
            if not entry.get(field):
                errors.append(f"{entry_id}：缺少字段 {field}")
        if entry_id in seen_ids:
            errors.append(f"{entry_id}：id 重复")
        seen_ids.add(entry_id)

        doc = entry.get("doc")
        if doc:
            doc_path = ROOT_DIR / doc
            if not doc_path.is_file():
                errors.append(f"{entry_id}：文档不存在 {doc}")
            if doc.startswith("docs-md/archive/"):
                errors.append(f"{entry_id}：指向归档文档，应改为现行版本 {doc}")
        for script in entry.get("scripts") or []:
            if not (ROOT_DIR / script).is_file():
                errors.append(f"{entry_id}：脚本不存在 {script}")
        if entry.get("scripts") and not entry.get("usage"):
            warnings.append(f"{entry_id}：有脚本但没写 usage")

    if args.json:
        print(json.dumps({"entries": len(entries), "errors": errors, "warnings": warnings},
                         ensure_ascii=False, indent=2))
    else:
        for warning in warnings:
            print(f"[提示] {warning}")
        for error in errors:
            print(f"[错误] {error}")
        print(f"索引检查完成：{len(entries)} 条，错误 {len(errors)} 个，提示 {len(warnings)} 个。"
              f"（index.json 更新于 {index.get('updated', '未知')}）")
    return 0 if not errors else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="项目技巧索引：按关键词检索已验证的部署、运维、排障技巧及其现行文档与脚本。",
        epilog="示例：python3 scripts/knowhow/knowhow.py search 截图；"
               "python3 scripts/knowhow/knowhow.py check",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="按关键词检索技巧（AI 建议加 --json）")
    search.add_argument("query", nargs="+", help="关键词，可多个；中文或英文均可")
    search.add_argument("--limit", type=int, default=5, help="最多返回条数，默认 5")
    search.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    search.set_defaults(func=cmd_search, need_entries=True)

    lst = sub.add_parser("list", help="列出全部技巧，可按分类过滤")
    lst.add_argument("--category", help="只看某个分类，如 workstation")
    lst.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    lst.set_defaults(func=cmd_list, need_entries=True)

    show = sub.add_parser("show", help="查看单条技巧的完整字段")
    show.add_argument("entry_id", help="条目 id，来自 list 或 search 输出")
    show.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    show.set_defaults(func=cmd_show, need_entries=True)

    check = sub.add_parser("check", help="校验索引：路径是否存在、是否误指归档、id 是否重复")
    check.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    check.set_defaults(func=cmd_check, need_entries=True)

    return parser


def main() -> int:
    logger = setup_logger()
    args = build_parser().parse_args()
    index = load_index()
    entries = index["entries"]
    logger.debug("已加载索引：%s（%d 条）", INDEX_PATH, len(entries))

    if args.command == "check":
        return cmd_check(args, entries, index)
    return args.func(args, entries)


if __name__ == "__main__":
    ensure_venv()
    sys.exit(main())
