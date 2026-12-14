# 精确采集

按用户的书单或已委托的范围取文献。每批生成 `scripts/data/runs/RUN_ID/candidates.json`，逐条保存进度。脚本不会连接 Zotero。名单文件使用 UTF-8，每行一条，空行和以 `#` 开头的注释行忽略。

## 选择输入

| 来源 | 命令 |
| --- | --- |
| 知网篇名，仅书目 | `python scripts/collect.py cn --file titles.txt --skip-pdf` |
| 期刊 DOI，尝试获取开放 PDF | `python scripts/collect.py en --file dois.txt --open-only` |
| 主题检索中选定的篇目 | `python scripts/collect.py en --discovery scripts/data/runs/ID/shortlist.json --skip-pdf` |
| 已核实的 DOI 和作者版本 | `python scripts/collect.py en --sources papers.json --open-only` |

少量输入可将 `--file` 换成中文的 `--titles` 或英文的 `--dois`。只有英文题名时先在出版页核实期刊 DOI。`--col` 可建议一个分类。遇同名或书目信息冲突时保留待复核，不以近似文章替换。

**从检索结果继续**。在 `shortlist.json` 或原始 `discovered.json` 里，仅将选定记录的 `selection.status` 改为 `selected` 并填写 `selection.reason`。采集时用实际批次名替换 `ID`，知网清单用 `cn`。使用选文时保存的[项目规则](setup.md#项目规则)。知网会按已知作者、来源和年份再次核对，Crossref 会核对 DOI、题名及已知作者。

**按篇指定版本**。以下为 `papers.json` 的虚构示例。只有 `doi` 必填，掌握准确题名时请一并提供。`authors` 可填用逗号分隔的完整有序作者名。`arxiv` 使用字符串编号或仓库摘要页链接。分类和理由供审核使用。

```json
{
  "papers": [
    {
      "doi": "10.1234/example",
      "title": "Example title",
      "arxiv": "2401.12345",
      "reason": "公开摘要表明该文独立检验了原始观测",
      "collection": "独立复核"
    }
  ]
}
```

## 决定是否取全文

- **仅书目**。使用 `--skip-pdf`，即使提供 arXiv 编号也不取全文。当前 DOI 路径面向期刊论文，不能把预印本 DOI 当作期刊 DOI。项目要求 PDF 时，仅书目的条目无法入库。
- **知网**。需要全文时去掉 `--skip-pdf`，使用[已登录的浏览器](setup.md)。只有 CAJ 或无权下载时报告缺失。
- **开放全文**。英文命令将 `--skip-pdf` 换成 `--open-only`。未指定编号时，先将 DOI 发往 [OpenAlex](https://developers.openalex.org/) 查找唯一 arXiv 编号，未定位时再用题名查询 [arXiv](https://info.arxiv.org/help/api/user-manual.html)，必要时尝试 [Europe PMC](https://www.ebi.ac.uk/europepmc/webservices/rest)。可加 `--oa arxiv` 或 `--oa pmc` 限定开放渠道。显式指定 arXiv 编号时只核对该版本。
- **出版商**。有访问权限及独立浏览器时，改用 `--oa auto`，开放渠道未取得附件时尝试支持的出版商。仅给 DOI 且省略所有 PDF 选项时只尝试出版商。

## 确认附件

arXiv 要求题名及第一作者姓氏一致，列有期刊 DOI 时也须相符。缺期刊 DOI 时说明匹配依据较弱。作者版本可能与期刊版不同。Europe PMC 要求标明开放、提供 PDF，且题名和 DOI 一致。

`pdf.status` 区分 `downloaded`、`not_requested` 和 `not_downloaded`。开放副本另记 `source_url`、`matched_by` 和 `attempts`。脚本检查文件头，开放下载还检查文件尾并限制为 100 MiB。登录页、截断文件和下载失败都要核对原因。中断后保留原目录，只重试未完成项。需要入库时进入[审核流程](workflow.md)。
