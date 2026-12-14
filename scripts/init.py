#!/usr/bin/env python3
"""Create a project brief for the agent and deterministic script guardrails."""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

from _runtime import RULES, configure_utf8_stdio
from manifest import write_json_atomic


def ask(prompt, default=""):
    hint = f" [{default}]" if default else ""
    try:
        value = input(f"{prompt}{hint}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(130)
    return value or default


def yes_no(prompt, default=False):
    marker = "Y/n" if default else "y/N"
    answer = ask(f"{prompt} ({marker})", "y" if default else "n").lower()
    return answer in {"y", "yes", "是"}


def optional_year(prompt):
    value = ask(prompt)
    if not value:
        return None
    if not value.isdigit() or len(value) != 4:
        print("年份必须是四位数字，或留空")
        return optional_year(prompt)
    return int(value)


def split_list(value):
    normalized = value.replace("；", ";").replace("，", ",").replace(";", ",")
    return [part.strip() for part in normalized.split(",") if part.strip()]


def validate_brief(brief):
    errors = []
    if not isinstance(brief, dict):
        return ["顶层必须是 JSON 对象"]
    if brief.get("schema_version") != 1:
        errors.append("schema_version 必须是 1")
    project = brief.get("project")
    if not isinstance(project, dict):
        errors.append("project 必须是对象")
        project = {}
    for field, label in (
        ("topic", "研究主题"),
        ("zotero_root_collection", "Zotero 顶层根分类名"),
    ):
        if not isinstance(project.get(field), str) or not project[field].strip():
            errors.append(f"project.{field} 缺少{label}")
    if "root_confirmed" in project and not isinstance(project["root_confirmed"], bool):
        errors.append("project.root_confirmed 必须是 true 或 false")

    constraints = brief.get("agent_constraints")
    if not isinstance(constraints, dict):
        errors.append("agent_constraints 必须是对象")
    elif not isinstance(constraints.get("classification", {}), dict):
        errors.append("agent_constraints.classification 必须是对象")

    guardrails = brief.get("script_guardrails")
    if not isinstance(guardrails, dict):
        errors.append("script_guardrails 必须是对象")
        return errors
    for field in ("year_min", "year_max"):
        value = guardrails.get(field)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            errors.append(f"script_guardrails.{field} 必须是整数或 null")
    minimum = guardrails.get("year_min")
    maximum = guardrails.get("year_max")
    if isinstance(minimum, int) and isinstance(maximum, int) and minimum > maximum:
        errors.append("年份下限不能晚于上限")
    if not isinstance(guardrails.get("require_pdf", False), bool):
        errors.append("script_guardrails.require_pdf 必须是 true 或 false")
    for field in ("journal_allowlist", "journal_denylist", "document_types"):
        values = guardrails.get(field, [])
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            errors.append(f"script_guardrails.{field} 必须是非空字符串组成的数组，可留空数组")
    return errors


def load_brief_file(path):
    try:
        brief = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"项目简报无法读取：{exc}") from exc
    errors = validate_brief(brief)
    if errors:
        raise ValueError("项目简报格式错误：\n- " + "\n- ".join(errors))
    return brief


def load_rules(brief_path=None):
    if brief_path is None and not RULES.is_file():
        raise RuntimeError("找不到 rules.json，请先运行 python scripts/init.py")
    try:
        return load_brief_file(RULES if brief_path is None else brief_path)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def project_summary(brief):
    """Summarize reusable preferences without dumping arbitrary fields or credentials."""
    project = brief["project"]
    lines = ["已有项目  " + project["topic"]]
    for label, field in (("学科", "discipline"), ("用途", "purpose"), ("选文方式", "source_plan"),
                         ("来源", "sources")):
        if project.get(field):
            lines.append(f"{label}  {project[field]}")
    root = project["zotero_root_collection"]
    if project.get("root_confirmed") is False:
        root += "（主题占位，入库前确认）"
    elif "root_confirmed" not in project:
        root += "（旧项目，沿用前核对）"
    lines.append("根分类  " + root)
    constraints = brief["agent_constraints"]
    for label, field in (("质量", "quality_requirement"), ("排除", "excluded_scope"),
                         ("学位论文", "dissertation_requirement")):
        if constraints.get(field):
            lines.append(f"{label}  {constraints[field]}")
    if constraints.get("classification"):
        lines.append("分类  " + "、".join(constraints["classification"]))
    guards = brief["script_guardrails"]
    if guards.get("year_min") or guards.get("year_max"):
        lines.append(f"年份  {guards.get('year_min') or '不限'} 至 {guards.get('year_max') or '不限'}")
    if guards.get("require_pdf"):
        lines.append("入库需要 PDF")
    for label, field in (("限定刊名", "journal_allowlist"), ("排除刊名", "journal_denylist"),
                         ("限定类型", "document_types")):
        if guards.get(field):
            lines.append(label + "  " + "、".join(guards[field]))
    return "\n".join(lines)


def add_project_options(parser):
    parser.add_argument("--topic", help="只填写主题，快速初始化")
    parser.add_argument("--root", help="已确认的顶层分类名，省略时用主题临时占位")
    parser.add_argument("--require-pdf", action="store_true", help="快速初始化时要求必须有 PDF")
    parser.add_argument("--year-min", type=int, help="快速初始化时的起始年份")
    parser.add_argument("--year-max", type=int, help="快速初始化时的结束年份")


def quick_brief(parser, args):
    if args.topic is None:
        if args.require_pdf or any(x is not None for x in (args.root, args.year_min, args.year_max)):
            parser.error("快速初始化参数需要 --topic")
        return None
    brief = {
        "schema_version": 1,
        "project": {"topic": args.topic.strip(), "zotero_root_collection": (args.root or args.topic).strip(),
                    "root_confirmed": bool(args.root)},
        "agent_constraints": {"classification": {}},
        "script_guardrails": {"year_min": args.year_min, "year_max": args.year_max,
                              "require_pdf": args.require_pdf},
    }
    errors = validate_brief(brief)
    if errors:
        parser.error("，".join(errors))
    return brief


def save_brief(brief, force=False):
    if RULES.exists() and not force:
        print("已有 rules.json，已保留原项目。请先核对主题和约束。", file=sys.stderr)
        return 2
    write_json_atomic(RULES, brief)
    print(f"已生成 {RULES}，未创建 Zotero 分类。")
    if brief["project"].get("root_confirmed") is False:
        print("尚未确定文献存放位置，入库前请用 --confirm-root 补充根分类。")
    return 0


def confirm_root(name, manifest_path=None):
    """Fill a pending destination without changing selection, approval or filters."""
    from manifest import load_manifest

    name = name.strip()
    if not name or name in {".", ".."} or any(c in name for c in "/\\\r\n\t"):
        raise ValueError("请提供一个顶层分类名，不要填写多层路径")
    if manifest_path is None:
        data = load_rules()
        project = data["project"]
    else:
        data = load_manifest(manifest_path)
        project = data["project_brief"]["project"]
    if project.get("root_confirmed") is not False:
        if project["zotero_root_collection"] == name:
            return
        raise ValueError("原有根分类并非临时占位，已保留原设置")
    project.update(zotero_root_collection=name, root_confirmed=True)
    write_json_atomic(manifest_path or RULES, data)


def main(argv=None):
    parser = argparse.ArgumentParser(description="创建 LitFetch 项目简报")
    parser.add_argument("--confirm-root", help="用用户已确认的根分类替换临时占位，仅更新本机配置")
    parser.add_argument("--manifest", type=pathlib.Path, help="仅补充指定候选清单的待确认根分类")
    parser.add_argument(
        "--from-json", metavar="PATH",
        help="从完整 JSON 项目简报初始化，不进入交互提问",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="允许覆盖已有 rules.json；非交互模式不会另行提问",
    )
    add_project_options(parser)
    args = parser.parse_args(argv)
    if args.manifest is not None and args.confirm_root is None:
        parser.error("--manifest 仅与 --confirm-root 一起使用")
    brief = quick_brief(parser, args)
    if args.confirm_root is not None:
        if args.from_json or args.force or brief is not None:
            parser.error("--confirm-root 不能与初始化或覆盖选项混用")
        try:
            confirm_root(args.confirm_root, args.manifest)
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"无法确认根分类，{exc}", file=sys.stderr)
            return 2
        print(f"已核对本地根分类名称「{args.confirm_root.strip()}」，未写入 Zotero。")
        return 0
    if args.from_json:
        if brief is not None:
            parser.error("--from-json 与 --topic 不能同时使用")
        try:
            brief = load_brief_file(args.from_json)
        except ValueError as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 2
    if brief is not None:
        return save_brief(brief, args.force)

    if RULES.exists() and not args.force:
        try:
            print(project_summary(load_rules()))
        except RuntimeError as exc:
            print(f"原配置已保留，{exc}", file=sys.stderr)
            return 2
        print("保留现有项目。只有确定替换时才加 --force。")
        return 0

    print("LitFetch 项目初始化 · 除研究主题外，暂时不确定的要求可留空。")
    topic = ask("研究主题")
    while not topic:
        topic = ask("请输入研究主题")
    discipline = ask("所属学科")
    purpose = ask("研究用途（例如文献综述）")
    root = ask("文献放进 Zotero 哪个根分类？暂不入库可留空")
    source_plan = ask("已有论文名单，还是希望按主题推荐？（也可两者都有）")
    sources = ask("需要哪些来源（例如知网、外文期刊）")
    quality = ask("质量要求（自由描述，例如 CSSCI 来源刊、SSCI、代表性著作）")
    thesis = ask("学位论文要求（自由描述，可留空）")
    exclusions = ask("明确排除的领域、主题或文献特征（可留空）")
    categories = split_list(ask("计划分类名称，用逗号分隔（可稍后由 AI 完善）"))

    print("\n下面仅填写适合脚本机械校验的条件；不确定就留空。")
    year_min = optional_year("年份下限")
    year_max = optional_year("年份上限")
    require_pdf = yes_no("是否禁止导入没有 PDF 的记录", default=False)
    allowlist = split_list(ask("明确刊物白名单，用逗号分隔（可留空）"))
    denylist = split_list(ask("明确刊物黑名单，用逗号分隔（可留空）"))

    brief = {
        "schema_version": 1,
        "_comment": "项目简报。agent_constraints 由 AI 执行；script_guardrails 由入库脚本机械校验。",
        "project": {
            "topic": topic,
            "discipline": discipline,
            "purpose": purpose,
            "zotero_root_collection": root or topic,
            "root_confirmed": bool(root),
            "source_plan": source_plan,
            "sources": sources,
        },
        "agent_constraints": {
            "quality_requirement": quality,
            "dissertation_requirement": thesis,
            "excluded_scope": exclusions,
            "classification": {
                name: {"definition": "", "anti_criteria": ""} for name in categories
            },
            "tie_break_rules": ["无法可靠判断时标记 needs_review，不要强行分类"],
        },
        "script_guardrails": {
            "year_min": year_min,
            "year_max": year_max,
            "require_pdf": require_pdf,
            "journal_allowlist": allowlist,
            "journal_denylist": denylist,
            "document_types": [],
        },
    }
    errors = validate_brief(brief)
    if errors:
        print("[错误] " + "；".join(errors), file=sys.stderr)
        return 2
    return save_brief(brief, force=args.force)


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
