"""Normalize inline publisher markup without interpreting it as instructions."""
from __future__ import annotations

import html
import re
import unicodedata
from xml.etree import ElementTree as ET

SUB = str.maketrans("0123456789+-−", "₀₁₂₃₄₅₆₇₈₉₊₋₋")
SUP = str.maketrans("0123456789+-−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻")
FLAGS = re.I | re.S


def _script(value, high):
    if re.fullmatch(r"[0-9+−-]+", value):
        return value.translate(SUP if high else SUB)
    return ("^" if high else "_") + "{" + value + "}" if value else ""


def _linear(node):
    tag = node.tag.split("}")[-1]
    if tag in ("annotation", "annotation-xml"):
        return ""
    parts = [_linear(child) for child in node]
    if tag in ("msubsup", "msub", "msup") and len(parts) == (3 if tag == "msubsup" else 2):
        return parts[0] + _script(parts[1], tag == "msup") + (
            _script(parts[2], True) if tag == "msubsup" else "")
    if tag == "mfrac" and len(parts) == 2:
        return "(" + parts[0] + ")/(" + parts[1] + ")"
    if tag == "msqrt":
        return "√(" + "".join(parts) + ")"
    if tag not in {"math", "mrow", "mn", "mi", "mo", "mtext", "mspace", "semantics", "mstyle"}:
        raise ValueError("unsupported math")
    return (node.text or "").strip() + "".join(parts)


def _formula(match):
    value = match.group()
    tex = re.search(r"<(?:\w+:)?tex-math\b[^>]*>(.*?)</(?:\w+:)?tex-math>", value, FLAGS)
    if tex:
        text = tex[1].replace("<![CDATA[", "").replace("]]>", "").strip()
        if text:
            return html.escape(text)
    math = re.search(r"<(?:\w+:)?math\b.*?</(?:\w+:)?math>", value, FLAGS)
    if math:
        try:
            return html.escape(_linear(ET.fromstring(math.group()))) or "[公式待核对]"
        except (ET.ParseError, ValueError, RecursionError):
            pass
    return "[公式待核对]"


def clean(value):
    """Keep digits, scientific symbols, accents and literal comparison signs."""
    value = str(value or "")
    value = re.sub(r"<(?:\w+:)?title\b[^>]*>\s*(?:abstract|摘要)\s*</(?:\w+:)?title>", " ", value, flags=FLAGS)
    value = re.sub(
        r"<(?:\w+:)?(inline-formula|disp-formula|math)\b.*?</(?:\w+:)?\1>", _formula, value, flags=FLAGS)
    value = re.sub(r"\s*<(?:\w+:)?(sub|sup)\b[^>]*>([^<>]*)</(?:\w+:)?\1>",
                   lambda m: _script(html.unescape(m[2]).strip(), m[1].lower() == "sup"),
                   value, flags=FLAGS)
    value = re.sub(r"</?(?:\w+:)?(?:p|title|br|sec|div|li)\b[^>]*>", " ", value, flags=FLAGS)
    value = re.sub(r"</?[A-Za-z][\w:.-]*(?:\s+[^<>]*)?/?>", "", value)
    value = " ".join(html.unescape(value).replace("\u200b", "").split())
    return re.sub(r" +([.,;:)%])", r"\1", value).replace("( ", "(")


def comparable(value):
    value = unicodedata.normalize("NFKD", clean(value)).casefold()
    return "".join(ch for ch in value if ch.isalnum())


def matches_title(meta, title):
    expected = comparable(meta.get("title"))
    actual = comparable(title)
    return bool(expected) and actual in {expected, expected + comparable(meta.get("subtitle"))}


def crossref_fields(message, fallback_doi=""):
    date_parts = (message.get("issued") or {}).get("date-parts") or [[]]
    return {
        "title": clean((message.get("title") or [""])[0]),
        "subtitle": clean((message.get("subtitle") or [""])[0]),
        "authors": [{k: clean(a.get(k)) for k in ("given", "family", "name")}
                    for a in message.get("author") or []],
        "journal": clean((message.get("container-title") or [""])[0]),
        "volume": clean(message.get("volume")),
        "issue": clean(message.get("issue")),
        "page": clean(message.get("page") or message.get("article-number")),
        "year": date_parts[0][0] if date_parts[0] else None,
        "doi": (message.get("DOI") or fallback_doi).strip().lower(),
        "cited": message.get("is-referenced-by-count", 0),
        "url": message.get("URL") or "",
        "abstract": clean(message.get("abstract")),
        "type": message.get("type") or "",
    }
