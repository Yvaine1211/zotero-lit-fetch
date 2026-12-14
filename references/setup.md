# 本机配置

## 首次检查

在 Skill 根目录运行 `python scripts/check.py --onboarding`，无需第三方依赖。它只检查 Python、依赖和当前项目，不联网、不打开窗口、不读取密钥。已有项目先核对简报，配置损坏时保留原文件。检测到依赖不能证明已经登录或取得写权限。

用户没有给出任何线索时，第一轮可问“你这次想研究什么？希望先看推荐、下载全文，还是最终整理进 Zotero？” 如果已经明确要入库，可直接问“研究主题是什么？文献要放进 Zotero 个人库的哪个根分类？” 根据回答继续，不要求一次说全。

## 安装依赖并建立项目

依赖装到 `scripts/libs/`。需求还没问完时只安装依赖，待明确项目规则后一次保存。以下示例用于主题和根分类均已确定的简单项目，按需选其一。

```bash
# 期刊 DOI、外文主题检索、开放全文和 Zotero
python scripts/setup.py --doi-only --topic "系外行星" --root "天文学"

# 也需要知网或出版商浏览器
python scripts/setup.py --topic "数字阅读" --root "阅读研究"
```

- 已有项目时只安装依赖，省略 `--topic` 和 `--root`。从轻量模式补齐浏览器依赖可用 `python scripts/setup.py`。
- 只建项目可离线运行 `python scripts/init.py --topic "研究主题" --root "计划分类"`，无需安装依赖。省略根分类时主题仅作占位，准备入库前须向用户核实。用户自己在终端使用时可不带参数交互填写。智能体在对话中问过后不要再启动终端问卷。
- 快速初始化可加 `--year-min 2024`、`--year-max 2026` 和 `--require-pdf`。最后一项会阻止缺 PDF 的候选入库。
- 有详细约束时，由智能体整理下方结构，运行 `python scripts/init.py --from-json project-brief.json`。复用项目时保留原有字段，只更新用户同意持久化的设置。确认替换原项目后才能加 `--force`。每批清单保留采集时的规则，修改当前配置只影响新批次。

## 项目规则

简单项目用上面的命令即可。需要更多约束时，可将下例另存为 UTF-8 JSON。按实际任务填写，未指定的限制保持为空。

临时任务可单独保存一份完整简报。同一项目只临时改变筛选条件时，复制原简报再改相应字段。不同主题单独建简报，不沿用无关的分类和限制。

- 在采集检查（`--for-doi` 或 `--for-collect`）、`discover.py` 检索或 `collect.py` 直接采集书单时加 `--brief project-brief-temp.json`，保留原有 `rules.json`。
- 用 `--discovery` 接续选文时自动采用该批清单中的简报，不再指定 `--brief`。

```json
{
  "schema_version": 1,
  "project": {
    "topic": "数字阅读", "discipline": "教育学", "purpose": "文献综述",
    "zotero_root_collection": "阅读研究", "root_confirmed": true,
    "source_plan": "按主题检索", "sources": "知网、外文期刊"
  },
  "agent_constraints": {
    "quality_requirement": "",
    "excluded_scope": "",
    "classification": {
      "综述": {"definition": "系统综述或元分析", "anti_criteria": "只在引言回顾相关研究"}
    }
  },
  "script_guardrails": {
    "year_min": null, "year_max": null, "require_pdf": false,
    "journal_allowlist": [], "journal_denylist": [], "document_types": []
  }
}
```

智能体按 `agent_constraints` 判断相关性、代表性与分类。脚本按 `script_guardrails` 校验年份、附件、文献类型和刊名。`document_types` 可用 `journalArticle` 或 `thesis`。期刊白名单按规范化全名匹配，黑名单按包含匹配。将已核实的硬性限制写入名单，期刊偏好在选文时处理。

## 补充存放位置

未决定放在哪时，快速初始化省略 `--root`。用 JSON 建项目时将 `zotero_root_collection` 暂填为主题，显式设 `root_confirmed` 为 `false`。此时可检索、下载和审核，不能建分类或写库。

用户说清根分类后，按适用范围补充。两个位置独立保存，需要同时更新时分别执行。

- 当前项目及后续批次用 `python scripts/init.py --confirm-root "阅读研究"`。
- 已采集的批次用 `python scripts/init.py --confirm-root "阅读研究" --manifest FILE`，将 `FILE` 换为该批次的 `candidates.json` 路径。

这只会把待确认的名称改为用户选定的名称，并标记 `root_confirmed` 为 `true`。不会创建分类或批准入库。旧项目没有这个标记时，先核对原来的存放位置。

## 连接服务

| 任务 | 操作 |
| --- | --- |
| DOI 或 Crossref | `python scripts/check.py --for-doi` 只检查本机配置和依赖，实际采集需要联网。 |
| 知网或出版商 | `python scripts/browser.py` 启动独立浏览器。用户登录后保持窗口打开，完成采集后关闭。知网可用 `python scripts/check.py --for-collect` 检查连接。 |
| Zotero | 打开 Zotero 10+，在高级设置中允许本机其他应用通信，按需重启。参见 [Zotero 本地接口](https://www.zotero.org/support/dev/web_api/v3/local_api)。 |

引导知网登录时，等待用户在浏览器完成登录再核对。已有可用会话时直接沿用。尚未保存项目时先完成登录，保存后再进行依赖项目的检查。

用户要求在首次配置时授权，或已同意准备写入时，运行 `python scripts/authorize.py`，提示查看 Zotero 本机弹窗。愿意保存本机写权限才选“始终允许”，一次性密钥不会保存。脚本沿用已有授权文件，失效后可加 `--renew`。若用户暂不授权，继续完成允许的检索、下载和只读操作。结束时分别说明配置、登录、授权和入库的实际状态。

浏览器优先使用本机 Edge、Chrome 或 Chromium。调试端口仅监听本机，默认 `9333`。Windows 以外的平台只检查部分常用安装路径。

## 可选设置与隐私

- `ZOT_PIP_INDEX` 指定 Python 软件源。`ZOT_CROSSREF_USER_AGENT` 设置发给 Crossref 的客户端标识。
- `ZOT_CDP_PORT` 修改调试端口，启动和采集时保持一致。`ZOT_START_URL` 设置浏览器起始页。
- `ZOT_ROOT` 可为全库状态或导出指定根分类。指定批次且存在候选清单时，状态统计优先使用该批次的根分类。
- `scripts/data/browser_profile/` 保存浏览器登录状态。关闭浏览器后才可清理。`scripts/data/runs/` 包含附件和撤回所需的导入历史，删除前先备份。
- 持久授权以明文保存在 `scripts/data/api_key.txt`，请限制目录访问权限。删除文件只会移除本地副本。若需撤销授权，可在 Zotero 高级设置中清除本地写权限，其他应用也可能需要重新授权。
