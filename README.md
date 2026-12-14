![Zotero LitFetch v4.2 · Python 3.9+ · 80 项离线测试通过](references/litfetch.svg)

<p align="center">
  <strong>从一个研究问题，或一份论文清单开始。</strong><br>
  挑选相关论文，查找可访问的全文，确认后分类导入 Zotero 个人库。
</p>

<p align="center">
  <a href="https://github.com/Yvaine1211/zotero-lit-fetch/raw/refs/heads/main/dist/zotero-lit-fetch-v4.2.zip"><strong>↓ 下载 v4.2 安装包</strong></a>　 · 　
  <a href="#安装">安装步骤</a>　 · 　
  <a href="references/setup.md">登录与授权</a>
</p>

---

## 第一次用

装好后，把这句话发给你的智能体就可以开始。

> 请使用 $zotero-lit-fetch。我是第一次用，请带我完成配置。先问我研究什么、文献放在哪里。需要时引导我登录知网和授权 Zotero，等我确认再入库。

### 你手头有什么？

| 已有论文题名 | 只有研究方向 |
| :--- | :--- |
| 把题名贴过来，作者和年份有助于区分同名论文。无需自己查 DOI。 | 说说你想弄清的问题。先看推荐理由和研究局限，再决定下载哪几篇。 |
| **试着说**　按这份书单找 PDF，标出哪些没找到。 | **试着说**　系外行星大气中真的有生命迹象吗？帮我找原始观测和独立复核，先看书单。 |

```mermaid
flowchart LR
    A[提供书单] --> C[核对篇目]
    B[描述主题] --> D[查看推荐并选文] --> C
    C --> E[下载全文]
    E --> F[查重与分类预览]
    F --> G[确认后入库]
```

只看公开推荐，可以停在选文这一步。只要 PDF，可以下载后结束。下次继续同一项目，沿用之前确认的设置。

## 安装

1. 准备 Python 3.9 或更高版本，以及能运行本机命令的智能体客户端。
2. [下载 ZIP](https://github.com/Yvaine1211/zotero-lit-fetch/raw/refs/heads/main/dist/zotero-lit-fetch-v4.2.zip)，解压后把整个 `zotero-lit-fetch` 文件夹放到客户端的技能目录。Windows 用户可复制下方路径到文件资源管理器的地址栏。
3. 确认文件路径为 `…\skills\zotero-lit-fetch\SKILL.md`，重启客户端，发送上方的首次使用提示。

| 客户端 | Windows 技能目录 |
| --- | --- |
| Codex | `%USERPROFILE%\.agents\skills\` |
| DSH | `%USERPROFILE%\.dsh\skills\` |

<details>
<summary>已经下载 GitHub 源码，或准备从旧版升级？</summary>

如果文件夹名是 `zotero-lit-fetch-main`，请去掉 `-main`。升级前请备份 `rules.json` 和 `scripts/data/`，里面可能有项目设置、附件和导入历史。

</details>

<details>
<summary>只想离线看个示例？</summary>

在含有 `SKILL.md` 的目录运行以下命令。示例使用虚构数据，无需联网、安装第三方依赖或打开 Zotero。

```bash
python scripts/shortlist.py --demo
python scripts/review.py --demo
```

</details>

## 使用指南

[主题选文](references/discovery.md)　·　[按书单采集](references/collect.md)　·　[知网登录与 Zotero 授权](references/setup.md)　·　[查重、入库与撤回](references/workflow.md)

**分享时请使用上方的安装包。** 每个人在自己的电脑上登录和授权。使用过的文件夹可能包含本机密钥、浏览器会话和私人文献。

## 维护者

<details>
<summary>运行测试与构建安装包</summary>

在源码目录安装依赖后运行以下命令。打包脚本按文件清单收集内容，发布前请核对文件和测试结果。

```bash
python -m unittest discover -s tests -q
python scripts/package_release.py --install --output dist/zotero-lit-fetch-v4.2.zip
```

省略 `--install` 可生成含测试的源码包，请另选输出文件名。

</details>
