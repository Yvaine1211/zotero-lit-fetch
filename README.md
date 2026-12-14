# Zotero LitFetch

按研究主题挑选论文，或按指定篇名和 DOI 找到书目与可访问的 PDF。可以只看推荐、下载到本地，也可以把选好的文献按分类导入 Zotero 个人库。

## 第一次用

> 请使用 $zotero-lit-fetch。我是第一次用，请带我完成安装和初始化，登录知网并授权 Zotero。先问我研究需求和文献放在哪里，等我确认后再入库。

也可以只说“第一次用，带我开始”。智能体会分步询问，已说明的信息不用重填。接下来有两条路径。

- **已有书单**。“我有这些论文题名，帮我找全文。先告诉我哪些没找到，等我确认再放进 Zotero。”
- **只有主题**。“我想了解系外行星与地外生命。帮我挑几篇值得读的论文，讲讲为什么选它们，等我挑完再下载。”

下次继续同一项目时，可以直接说“沿用上次的分类，这次只看近两年的研究”。只想先看推荐也可以跳过登录和授权。

## 安装

需要能执行本机命令的客户端和 Python 3.9 或更新版本。解压后放置整个 `zotero-lit-fetch` 文件夹。Windows 常用位置如下。

| 客户端 | 目录 |
| --- | --- |
| Codex | `%USERPROFILE%\.agents\skills\` |
| DSH | `%USERPROFILE%\.dsh\skills\` |

确认最终路径为 `…\skills\zotero-lit-fetch\SKILL.md`。GitHub 源码包若带分支名后缀，去掉后缀再放入。重启客户端。升级前请保留原有的 `rules.json` 与 `scripts/data/`。

在包含 `SKILL.md` 的目录运行下面两条命令，可以用虚构数据体验选文和入库审核。无需安装第三方依赖、联网或打开 Zotero。

```bash
python scripts/shortlist.py --demo
python scripts/review.py --demo
```

## 按需使用

| 要做的事 | 从这里开始 |
| --- | --- |
| 创建项目、配置知网或启用 Zotero | [本机配置](references/setup.md) |
| 把一个方向缩小到值得看的几篇论文 | [主题选文](references/discovery.md) |
| 按书单采集、核对版本和附件 | [精确采集](references/collect.md) |
| 查重、确认分类、入库或撤回 | [管理文献库](references/workflow.md) |

## 分享

对外分享请使用干净的安装包。每个人在自己的电脑登录和授权。运行过的文件夹可能包含 API 密钥、浏览器登录状态和个人研究清单。

## 维护者

在源码目录安装依赖后运行 `python -m unittest discover -s tests -q`。用 `python scripts/package_release.py --install` 生成安装包，省略 `--install` 生成含测试的源码包。打包脚本按文件清单收集内容，发布前仍需检查自行改过的文件。
