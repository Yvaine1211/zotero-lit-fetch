#!/usr/bin/env python3
"""Manifest schema, validation, and deterministic guardrails."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import tempfile
import unicodedata

SCHEMA_VERSION = 1
DECISIONS = {"pending", "approved", "rejected", "needs_review"}
ROOT_PENDING = "尚未确认 Zotero 根分类，请按 references/setup.md 补充存放位置"


def project_root(brief):
    project = brief["project"]
    # Older manifests contain a concrete name but no confirmation flag.
    if project.get("root_confirmed") is False:
        raise ValueError(ROOT_PENDING)
    return project["zotero_root_collection"]


def write_json_atomic(path, data):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def load_manifest(path):
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"清单无法读取：{exc}") from exc
    errors = validate_manifest(data)
    if errors:
        raise ValueError("清单格式错误：\n- " + "\n- ".join(errors))
    return data


def validate_manifest(data):
    from init import validate_brief

    errors = []
    if not isinstance(data, dict):
        return ["顶层必须是 JSON 对象"]
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version 必须是 {SCHEMA_VERSION}")
    errors.extend("project_brief：" + error for error in validate_brief(data.get("project_brief")))
    if not isinstance(data.get("run_id"), str) or not data.get("run_id"):
        errors.append("run_id 缺失")
    records = data.get("records")
    if not isinstance(records, list):
        errors.append("records 必须是数组")
        return errors
    seen = set()
    for index, record in enumerate(records):
        prefix = f"records[{index}]"
        if not isinstance(record, dict):
            errors.append(prefix + " 必须是对象")
            continue
        record_id = record.get("id")
        if not isinstance(record_id, str) or not record_id:
            errors.append(prefix + ".id 缺失")
        elif record_id in seen:
            errors.append(prefix + f".id 重复：{record_id}")
        else:
            seen.add(record_id)
        if not isinstance(record.get("zotero_item"), dict):
            errors.append(prefix + ".zotero_item 必须是对象")
        decision = record.get("decision")
        if not isinstance(decision, dict):
            errors.append(prefix + ".decision 必须是对象")
            continue
        pdf = record.get("pdf", {})
        if not isinstance(pdf, dict):
            errors.append(prefix + ".pdf 必须是对象")
        if not isinstance(record.get("errors", []), list):
            errors.append(prefix + ".errors 必须是数组")
        status = decision.get("status")
        if not isinstance(status, str) or status not in DECISIONS:
            errors.append(prefix + f".decision.status 无效：{status}")
        if status == "approved":
            for key in ("collection", "reason"):
                value = decision.get(key)
                if not isinstance(value, str) or not value.strip():
                    errors.append(prefix + " 已批准但没有 " + key + " 或内容不是文本")
    return errors


def file_digest(path, algorithm="sha256"):
    digest = hashlib.new(algorithm)
    with pathlib.Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_pdf_path(manifest_path, record):
    pdf = record.get("pdf") or {}
    if pdf.get("status") != "downloaded":
        return None
    if not isinstance(pdf.get("path"), str) or not pdf["path"].strip():
        raise ValueError("PDF 标记为 downloaded，但缺少文件路径")
    base = pathlib.Path(manifest_path).resolve().parent
    relative = pathlib.Path(pdf["path"])
    if relative.anchor or ".." in relative.parts or relative.suffix.lower() != ".pdf":
        raise ValueError("请提供运行目录内的相对 PDF 路径")
    candidate = (base / relative).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"PDF 路径越出运行目录：{pdf['path']}") from exc
    if not candidate.is_file():
        raise ValueError(f"PDF 文件不存在：{candidate}")
    with candidate.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError(f"附件文件头不是 PDF：{relative}")
    if "sha256" in pdf and pdf["sha256"] != file_digest(candidate):
        raise ValueError("PDF 内容与采集时不符，请重新核对附件")
    return candidate


def check_candidate(manifest_path, record, brief):
    """Run the same local checks for preview and import, without contacting Zotero."""
    errors = [f"候选采集错误：{message}" for message in record.get("errors", [])]
    if not str(record["zotero_item"].get("title") or "").strip():
        errors.append("条目缺少题名")
    errors.extend(guardrail_errors(record, brief))
    try:
        pdf_path = resolve_pdf_path(manifest_path, record)
    except (ValueError, OSError, RuntimeError) as exc:
        pdf_path = None
        errors.append(str(exc))
    return errors, pdf_path


def creator_label(creator):
    return creator.get("name") or " ".join(
        value for value in (creator.get("firstName"), creator.get("lastName")) if value
    )


def normalized_text(text):
    return "".join(unicodedata.normalize("NFKC", str(text or "")).casefold().split())


def guardrail_errors(record, brief):
    """Apply only explicit, deterministic protections chosen by the user."""
    rules = (brief or {}).get("script_guardrails") or {}
    item = record.get("zotero_item") or {}
    errors = []

    year_text = str(item.get("date") or "")[:4]
    year = int(year_text) if year_text.isdigit() else None
    minimum = rules.get("year_min")
    maximum = rules.get("year_max")
    try:
        minimum_value = int(minimum) if minimum is not None else None
    except (TypeError, ValueError):
        minimum_value = None
        errors.append(f"项目简报 year_min 无效：{minimum}")
    try:
        maximum_value = int(maximum) if maximum is not None else None
    except (TypeError, ValueError):
        maximum_value = None
        errors.append(f"项目简报 year_max 无效：{maximum}")
    if minimum_value is not None and (year is None or year < minimum_value):
        errors.append(f"年份 {year_text or '未知'} 早于下限 {minimum_value}")
    if maximum_value is not None and (year is None or year > maximum_value):
        errors.append(f"年份 {year_text or '未知'} 晚于上限 {maximum_value}")

    pdf = record.get("pdf") or {}
    if rules.get("require_pdf") and pdf.get("status") != "downloaded":
        errors.append("项目要求 PDF，但候选记录没有已下载的 PDF")

    journal = str(item.get("publicationTitle") or item.get("university") or "")
    journal_folded = normalized_text(journal)
    raw_allowlist = rules.get("journal_allowlist", [])
    raw_denylist = rules.get("journal_denylist", [])
    if not isinstance(raw_allowlist, list) or not isinstance(raw_denylist, list):
        errors.append("项目简报刊物黑白名单必须是数组")
        raw_allowlist, raw_denylist = [], []
    allowlist = [str(x).strip() for x in raw_allowlist if str(x).strip()]
    denylist = [str(x).strip() for x in raw_denylist if str(x).strip()]
    if allowlist and journal_folded not in {normalized_text(value) for value in allowlist}:
        errors.append(f"来源「{journal or '未知'}」不在明确白名单中")
    if any(normalized_text(value) in journal_folded for value in denylist):
        errors.append(f"来源「{journal}」命中明确黑名单")

    raw_types = rules.get("document_types", [])
    if not isinstance(raw_types, list):
        errors.append("项目简报 document_types 必须是数组")
        raw_types = []
    allowed_types = [str(x) for x in raw_types if str(x)]
    if allowed_types and item.get("itemType") not in allowed_types:
        errors.append(f"文献类型 {item.get('itemType')} 不在允许列表中")
    return errors
