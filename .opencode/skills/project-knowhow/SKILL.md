---
name: 项目技巧索引
description: 本仓库部署、运维、排障与工作站任务的可复用技巧索引。任务涉及截图、输入法、桌面图标、远程桌面、SSH、WSL/Docker、LiteLLM 网关、双 DGX 集群、Cursor/Chromium 或本机开发环境时使用；先 search 索引再动手，避免重复踩坑和重复发明。
---

# 项目技巧索引

仓库已有验证过的做法都登记在 `scripts/knowhow/index.json`，不要凭记忆直接开工。

## 必须先做

1. 在仓库根目录检索（不存在 `.venv` 时把 `.venv/bin/python` 换成 `python3`）：

   ```bash
   .venv/bin/python scripts/knowhow/knowhow.py search <任务关键词> --json
   ```

   关键词用中文或英文都行，例如 `截图`、`远程桌面 黑屏`、`litellm`、`输入法`。
2. 命中后打开 `doc` 字段指向的**现行文档**，按原文步骤执行。索引只给入口和结论，不给完整步骤。
3. 条目带 `scripts` 时优先用脚本，先跑 `--dry-run` 或 `-h` 确认行为，再实际执行。
4. 索引没命中才自行排查；处理完把结论补进 `docs-md/` 对应分类的现行文档，并加一条索引：

   ```bash
   .venv/bin/python scripts/knowhow/knowhow.py check
   ```

   新条目的 `id`、`triggers`、`doc`、`scripts`、`usage` 要写全，`doc` 不能指向 `docs-md/archive/`。

## 注意事项

- 索引里的路径必须真实存在，`check` 会校验；不要登记一次性排障脚本。
- 有同名多版文档时，以 `项目说明手册.md` 的「版本取舍」为准，索引只指向现行版。
- 凭证、密码、Token 不写进索引，也不写进新文档。
- 常用子命令：`search`（检索）、`list`（浏览）、`show <id>`（看一条）、`check`（校验索引）。
