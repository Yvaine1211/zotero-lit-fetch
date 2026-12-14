# 主题选文

## 先弄清什么算对题

保留用户的研究问题。从对象、材料、现象或方法中挑出能排除相邻主题的必要概念。只追问会改变结果的歧义。有代表作时，结合题名、关键词和公开摘要提取术语，查找原始研究、引用它的复核和替代解释。

例如，“大学生在屏幕和纸上阅读时，理解表现有何差异”需要四组线索。大学生、屏幕阅读、纸质阅读、理解表现各占一组。只研究数字故事教学的文章可能缺少纸质对照。若用户没有要求比较媒介，就别增加这个条件。

可在可访问的学术数据库或出版页核实书目。直接找到可靠 DOI 时，按[精确采集](collect.md)传递书单。使用本机脚本时按下面的流程保留检索依据。

## 分轮检索

每轮改变一个检索角度。先看少量结果，检查误收原因，再决定换词或扩大范围。用户给定的总条数在各轮间分配。示例命令各生成一份 `discovered.json`。

```bash
# 中文用知网，需已登录
python scripts/discover.py cn --query "屏幕阅读" --max-pages 1 --max-results 15

# 外文用 Crossref，按项目年份限定期刊论文
python scripts/discover.py en --query "K2-18 b JWST DMS" --max-results 15
python scripts/discover.py en --query "biosignatures K2-18 b JWST" --max-results 15
```

知网单次最多 20 页、500 条。Crossref 单次最多 50 条，检索词和年份会发送到该服务。公开摘要和参考文献可能不全。查看 `stop_reason`，将访问失败与确实无结果区分开。

## 合并并核对

以下示例使用上面两份英文清单。将 `ID_A`、`ID_B` 换成实际批次名。可只用一个输入。使用同一项目、尚未选择的原始清单，按来源分批处理。

```bash
python scripts/shortlist.py --input scripts/data/runs/ID_A/discovered.json scripts/data/runs/ID_B/discovered.json --concept "K2-18" --concept "JWST|James Webb" --concept "DMS|dimethyl sulfide|biosignatures" --top 5
```

- 每个 `--concept` 表示一个必要概念，竖线分隔同义词。脚本从题名、关键词和已有摘要中找证据。`--exclude` 命中题名时转入待核对，保留语境判断空间。
- 默认离线整理。知网可加 `--check-abstracts 6` 打开最多 6 个详情页补摘要和关键词，上限 20。页内题名不一致时弃用该页内容。
- 英文记录优先按 DOI 合并。其他记录按题名、作者、刊名、年份合并，缺信息时再看链接。`--prefer-journal "完整刊名"` 可重复使用，只影响相近候选的核对顺序。
- `shortlist.json` 保存全部结果。`--top` 只限制终端展示。`screen.hits` 和 `screen.missing` 给出命中字段与缺失概念。`cites`、`cited_by` 标出本批引用关系。回看待补组中的 `related_to_inspect`，尤其留意使用其他术语的反证和替代解释。

## 给出书单

1. 回到原始出处核对题名、作者、刊名、年份和 DOI。优先选直接研究问题且材料或方法能支撑判断的文章。仅在背景里提及的降为旁证。
2. 结合研究设计、独立复核和局限判断价值。引用关系可能表示质疑。期刊声誉和总被引量只作参考。用户指定分区或收录目录时，另查对应年份、学科和版本，未证实的单列。
3. 每篇列出准确出处、能回答的问题、依据和一项局限。摘要不足时说明尚待核实的内容，避免用弱相关文献补足篇数。需要下载时，把用户确定的条目交给[采集流程](collect.md)。
