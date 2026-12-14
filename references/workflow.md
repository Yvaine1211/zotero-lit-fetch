# 管理 Zotero 个人库

下方命令中 `RUN_ID` 指实际批次名，`FILE` 指 `scripts/data/runs/RUN_ID/candidates.json` 的路径。含空格的路径加引号。使用清单保存的项目规则，保留原始元数据、文献标识、路径与错误记录。

## 1. 离线审核

展示题名、作者、期刊、年份、DOI、建议分类、附件版本和疑点。审核时只改每条记录的 `decision`。未审用 `pending`，存疑用 `needs_review`，排除用 `rejected`。用户明确批准收录后按下例填写，分类名称和理由都必填。

```json
{"status": "approved", "collection": "独立复核", "reason": "用户确认收录该独立复核研究"}
```

运行 `python scripts/review.py --manifest FILE`。检查包括采集错误、年份、刊名、类型、附件相对路径、文件头和已有的 SHA-256。若规则改变，应按新规则重新采集审核。审核通过后才能继续核对本机库。

## 2. 先预览分类与查重

根分类待确认时先向用户核实，再为这个批次[补充存放位置](setup.md#补充存放位置)。打开[本机接口](setup.md#连接服务)。下列操作只读取 Zotero，无需持久写授权。

1. `python scripts/prepare_collections.py --manifest FILE` 列出全部批准项涉及的分类。根分类内已有唯一同名分类时沿用，支持多层。缺失时只计划创建顶层根分类和直接子分类，填写单个名称，不能使用斜杠路径。发现同名歧义时停止。
2. 运行 `python scripts/import_manifest.py --manifest FILE --dry-run`，查看同目录的 `dry-run-results.json`。通过本地审核的记录先按 DOI、来源 URL 或题名结合年份与作者查重。重复项跳过，不改已有分类或附件。缺分类也能查重，未命中重复但缺少目标分类的条目会标为 `blocked`。`validated` 表示已通过检查。

**有缺失分类时**，先报告计划。创建范围包含全部批准项，避免为只含重复文献的分类建空目录。用户批准创建后，按下节授权，在原分类预览命令后加 `--apply`。逐项回读成功后再做一次查重预演。中断后先重新预览。

## 3. 写入与核对

首次引导已完成授权时沿用，未授权则按[连接服务](setup.md#连接服务)操作。核对用户同意的具体记录、目标分类和附件。授权成功不替代本次入库确认。

```bash
# 环境检查，不写入
python scripts/check.py --for-import --manifest FILE

# 下面两条会写入 Zotero，分步执行
python scripts/import_manifest.py --manifest FILE --limit 3
python scripts/import_manifest.py --manifest FILE
```

先核对用户批准的试入范围。`--limit 3` 取前 3 条批准项，包含重复或被拦截的记录。核对题名、作者拆分、DOI、分类和附件后再处理其余已批准项。只批准试入时到此停止。

- `complete` 表示条目、目标分类和本次请求的附件均已核实。附件通过同一会话上传，再核对父条目、内容类型和 Zotero 返回的 MD5。
- `partial` 表示操作未完整确认。先按唯一的 `litfetch:<批次>:<记录ID>` 标签检查实际状态，不按标题移动旧记录，不自动重建。`blocked` 表示检查失败。`duplicate` 表示命中已有记录，可能包含本批试入项。
- 查看 `import-results.json` 和 `import-results-history-*.json`，按记录 ID 合并各次结果，分别报告成功、重复、拦截、部分完成和未处理项。中断时核对运行标签，避免遗漏已写入但来不及记入结果的条目。

## 状态和导出

`python scripts/status.py --run-id RUN_ID` 只统计目标分类树内带该批次标签的条目。`python scripts/export.py` 会将整个根分类树写入 `scripts/data/export/` 的 JSON、CSV 和 Markdown 文件，覆盖同名导出，可能包含其他批次。

## 撤回

1. 用 `python scripts/rollback.py --run-id RUN_ID` 预览，查看 `rollback-preview.json`。默认整批。只撤回部分时用可重复的 `--item-key` 限定条目，并按限定范围重新预览。
2. 用户确认题名和键值后才可在同一范围加 `--yes`。仅处理本批新建且键值与唯一标签均核对一致的条目。移动到回收站后回读确认，保留分类和重复旧条目。无法核实时停止，绝不永久删除。实际结果见 `rollback-results.json`。
