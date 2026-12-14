#!/usr/bin/env python3
"""Shared Zotero and metadata helpers for LitFetch.

The collector never imports into Zotero. Mutating methods in this module are
used only after explicit approval for collections, import or rollback.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import pathlib
import random
import re
import string
import time
import uuid
from urllib.parse import quote

from _runtime import KEY_FILE, RUNS_DIR, use_local_packages
from bibliography import crossref_fields

from manifest import creator_label

use_local_packages()
try:
    import httpx
except ImportError:
    httpx = None


API = "http://127.0.0.1:23119/api/users/0"
CONN = "http://127.0.0.1:23119"


def require_httpx(parser, browser=False):
    """Allow offline help and argument errors before checking third-party dependencies."""
    if httpx is None:
        command = "python scripts/setup.py" if browser else "python scripts/setup.py --doi-only"
        parser.error(f"缺少 httpx 或其依赖，请运行 {command}")


def _rid(length=8):
    return "".join(random.choices(string.ascii_letters + string.digits, k=length))


def norm(value):
    return re.sub(r"[\W_]", "", value or "").lower()


def normalize_doi(value):
    doi = (value or "").strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.I)
    doi = re.sub(r"^doi\s*:\s*", "", doi, flags=re.I)
    return doi.strip().lower()


def clean_authors(value):
    if not value:
        return []
    value = value.replace("；", ";").replace("，", ";").replace("、", ";")
    value = re.sub(r"(?<=\D)\d+", "", value)
    return [part.strip() for part in re.split(r"[;,]", value) if part.strip()]


def creator_names(creators):
    names = (creator_label(creator) for creator in creators or [])
    return [norm(name) for name in names if name]


def record_fingerprint(item, source=""):
    doi = normalize_doi(item.get("DOI"))
    if doi:
        basis = "doi:" + doi
    elif item.get("url"):
        basis = "url:" + item["url"].strip().lower()
    else:
        basis = "|".join(
            [norm(item.get("title", "")), str(item.get("date", ""))[:4]]
            + creator_names(item.get("creators", []))
        )
    return hashlib.sha256((source + "|" + basis).encode("utf-8")).hexdigest()


def project_scope(batch=None):
    """Use a batch's saved root when available, even after the active project changes."""
    from init import load_rules
    from manifest import load_manifest, project_root

    path = RUNS_DIR / batch / "candidates.json" if batch else None
    if path and path.is_file():
        saved = load_manifest(path)
        if saved["run_id"] != batch:
            raise ValueError("批次名与清单不一致")
        name = project_root(saved["project_brief"])
    else:
        name = os.environ.get("ZOT_ROOT") or project_root(load_rules())
    client = Zotero(read_only=True)
    return client, name, client.resolve_root(name)


def collection_scope(zotero, root_name, root):
    return [(root_name, root)] + [
        (f"{root_name}/{path}", collection)
        for path, collection in zotero.descendants(root["key"])
    ]


def has_exact_tag(item, marker):
    return any(isinstance(tag, dict) and tag.get("tag") == marker
               for tag in item.get("data", {}).get("tags") or [])


class Zotero:
    """Small Local API client with pagination and mutation safeguards."""

    def __init__(self, read_only=False):
        self.read_only = read_only
        self.sid = self._sid()
        if not self.sid:
            raise RuntimeError("Zotero 未运行，或本地接口未开启。见 references/setup.md")
        if read_only:
            self.h = {"Zotero-API-Version": "3", "Zotero-Server-ID": self.sid}
            return
        try:
            key = KEY_FILE.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise RuntimeError("缺少可用的本机授权，请运行 python scripts/authorize.py") from exc
        if not key or any(c.isspace() for c in key):
            raise RuntimeError("授权文件内容无效，请运行 python scripts/authorize.py --renew")
        self.h = {
            "Content-Type": "application/json",
            "Zotero-API-Version": "3",
            "Zotero-Server-ID": self.sid,
            "Authorization": f"Bearer {key}",
        }

    @staticmethod
    def _sid():
        try:
            response = httpx.get(
                f"{API}/collections", params={"limit": 1}, timeout=8, trust_env=False
            )
            return response.headers.get("zotero-server-id")
        except httpx.HTTPError:
            return None

    def _request(self, method, path, **kwargs):
        if getattr(self, "read_only", False) and method != "GET":
            raise RuntimeError("当前连接仅供只读预览")
        response = httpx.request(
            method, API + path, headers=kwargs.pop("headers", self.h),
            timeout=kwargs.pop("timeout", 60), trust_env=False, **kwargs
        )
        response.raise_for_status()
        return response

    def get(self, path, params=None):
        return self._request("GET", path, params=params).json()

    def get_all(self, path, params=None, page_size=100):
        query = dict(params or {})
        query["limit"] = page_size
        start = 0
        result = []
        while True:
            query["start"] = start
            page = self.get(path, params=query)
            if not isinstance(page, list):
                raise RuntimeError(f"Zotero API {path} 未返回数组")
            result.extend(page)
            if len(page) < page_size:
                return result
            start += len(page)

    def all_collections(self):
        return self.get_all("/collections")

    def resolve_root(self, name):
        matches = [
            c for c in self.all_collections()
            if c["data"].get("name") == name
            and not c["data"].get("parentCollection")
        ]
        if len(matches) != 1:
            raise ValueError(f"顶层根分类「{name}」找到 {len(matches)} 个")
        return matches[0]

    def resolve_collection(self, name, root_name=None):
        collections = self.all_collections()
        candidates = collections
        if root_name:
            roots = [c for c in collections if c["data"].get("name") == root_name
                     and not c["data"].get("parentCollection")]
            if len(roots) != 1:
                raise ValueError(f"顶层根分类「{root_name}」找到 {len(roots)} 个")
            root = roots[0]
            allowed = {root["key"]}
            changed = True
            while changed:
                changed = False
                for col in collections:
                    if (
                        col["data"].get("parentCollection") in allowed
                        and col["key"] not in allowed
                    ):
                        allowed.add(col["key"])
                        changed = True
            candidates = [c for c in collections if c["key"] in allowed]
        matches = [c for c in candidates if c["data"].get("name") == name]
        if len(matches) != 1:
            scope = f"根分类「{root_name}」下" if root_name else "全库中"
            raise ValueError(f"{scope}分类「{name}」找到 {len(matches)} 个")
        return matches[0]

    def descendants(self, root_key):
        collections = self.all_collections()
        by_parent = {}
        for col in collections:
            by_parent.setdefault(col["data"].get("parentCollection") or "", []).append(col)
        result = []

        def walk(parent_key, prefix=""):
            for col in sorted(
                by_parent.get(parent_key, []), key=lambda c: c["data"].get("name", "")
            ):
                name = col["data"].get("name", "")
                path = f"{prefix}/{name}" if prefix else name
                result.append((path, col))
                walk(col["key"], path)

        walk(root_key)
        return result

    def items_in(self, collection_key):
        return [
            item for item in self.get_all(f"/collections/{collection_key}/items")
            if item.get("data", {}).get("itemType") != "attachment"
        ]

    def all_items(self):
        return [
            item for item in self.get_all("/items")
            if item.get("data", {}).get("itemType") != "attachment"
        ]

    def has_pdf(self, item_key):
        return any(c.get("data", {}).get("contentType") == "application/pdf"
                   and not c["data"].get("deleted") for c in self.children(item_key))

    def children(self, item_key):
        return self.get_all(f"/items/{item_key}/children")

    def find_by_tag(self, tag):
        return [
            item for item in self.get_all("/items", params={"tag": tag})
            if item.get("data", {}).get("itemType") != "attachment"
            and has_exact_tag(item, tag)
        ]

    def trash_item(self, item):
        """Soft-delete a verified item. A Local API DELETE would erase it."""
        if getattr(self, "read_only", False):
            raise RuntimeError("当前连接仅供只读预览")
        if item.get("data", {}).get("deleted"):
            return False, "条目已在回收站，跳过"
        headers = dict(self.h)
        headers["If-Unmodified-Since-Version"] = str(item["version"])
        response = httpx.patch(
            f"{API}/items/{item['key']}", headers=headers,
            json={"deleted": 1}, timeout=30, trust_env=False,
        )
        if response.status_code not in (200, 204):
            return False, f"HTTP {response.status_code}，请检查条目版本和本地写入授权"
        try:
            current = self.get(f"/items/{item['key']}")
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            return False, f"已提交回收站请求，但无法回读（{type(exc).__name__}），请在 Zotero 核对"
        if current.get("key") != item["key"] or current.get("data", {}).get("deleted") != 1:
            return False, "未能确认回收站状态，请在 Zotero 核对"
        return True, "moved_to_trash"

    def find_duplicate(self, item):
        target_doi = normalize_doi(item.get("DOI"))
        target_url = (item.get("url") or "").strip().lower()
        target_title = norm(item.get("title"))
        target_year = str(item.get("date", ""))[:4]
        target_authors = creator_names(item.get("creators", []))
        for existing in self.all_items():
            data = existing.get("data", {})
            if target_doi and normalize_doi(data.get("DOI")) == target_doi:
                return existing, "DOI"
            if target_url and (data.get("url") or "").strip().lower() == target_url:
                return existing, "URL"
            if target_title and norm(data.get("title")) == target_title:
                same_year = not target_year or not str(data.get("date", ""))[:4] or (
                    str(data.get("date", ""))[:4] == target_year
                )
                existing_authors = creator_names(data.get("creators", []))
                same_author = not target_authors or not existing_authors or bool(
                    set(target_authors) & set(existing_authors)
                )
                if same_year and same_author:
                    return existing, "题名+年份+作者"
        return None, None

    def set_exact_collection(self, item, collection_key):
        """Set the approved collection on a newly created, uniquely tagged item.

        Zotero Connector may silently inherit the collection selected in the UI.
        This method is only called for the item just created by LitFetch; duplicate
        items are skipped before this point and are never modified.
        """
        if getattr(self, "read_only", False):
            raise RuntimeError("当前连接仅供只读预览")
        before = list(item.get("data", {}).get("collections") or [])
        result = {
            "assigned": False,
            "message": "not_attempted",
            "before": before,
            "after": [],
            "unexpected_before": [key for key in before if key != collection_key],
            "unexpected_after": [],
        }
        if before == [collection_key]:
            result.update({"assigned": True, "message": "already_exact", "after": before})
            return result

        headers = dict(self.h)
        headers["If-Unmodified-Since-Version"] = str(item["version"])
        response = httpx.patch(
            f"{API}/items/{item['key']}", headers=headers,
            json={"collections": [collection_key]}, timeout=30, trust_env=False
        )
        if response.status_code not in (200, 204):
            result["message"] = f"HTTP {response.status_code}: {response.text[:160]}"
            return result

        updated = self.get(f"/items/{item['key']}")
        after = list(updated.get("data", {}).get("collections") or [])
        unexpected_after = [key for key in after if key != collection_key]
        assigned = after == [collection_key]
        result.update({
            "assigned": assigned,
            "message": "assigned_exact" if assigned else "verification_failed",
            "after": after,
            "unexpected_after": unexpected_after,
        })
        return result

    def push_approved(self, item, collection_key, marker, pdf_path=None):
        """Create one approved item and return independent operation statuses."""
        if getattr(self, "read_only", False):
            raise RuntimeError("当前连接仅供只读预览")
        result = {
            "item_created": False,
            "attachment_requested": bool(pdf_path),
            "attachment_created": False if pdf_path else None,
            "collection_assigned": False,
            "collection_clean": False,
            "collection_before": [],
            "collection_after": [],
            "unexpected_collections_found": [],
            "unexpected_collections_removed": [],
            "item_key": None,
            "errors": [],
        }
        payload = copy.deepcopy(item)
        tags = list(payload.get("tags") or [])
        if not any(t.get("tag") == marker for t in tags if isinstance(t, dict)):
            tags.append({"tag": marker})
        payload["tags"] = tags

        session = "litfetch-" + uuid.uuid4().hex[:12]
        connector_id = _rid(8)
        payload["id"] = connector_id
        headers = {
            "Content-Type": "application/json",
            "X-Zotero-Connector-API-Version": "3",
            "Origin": "https://doi.org",
        }
        try:
            response = httpx.post(
                f"{CONN}/connector/saveItems", headers=headers,
                json={"sessionID": session, "uri": payload.get("url", ""), "items": [payload]},
                timeout=90, trust_env=False,
            )
        except httpx.HTTPError as exc:
            result["errors"].append(f"创建条目连接失败：{exc}")
            return result
        if response.status_code not in (200, 201):
            result["errors"].append(f"创建条目失败：HTTP {response.status_code}")
            return result
        result["item_created"] = True

        if pdf_path:
            try:
                path = pathlib.Path(pdf_path)
                metadata = json.dumps({
                    "id": _rid(8), "url": payload.get("url", ""),
                    "contentType": "application/pdf", "parentItemID": connector_id,
                    "title": "Full Text PDF",
                })
                attachment_headers = {
                    "Content-Type": "application/pdf", "X-Metadata": metadata,
                    "X-Zotero-Connector-API-Version": "3", "Origin": "https://doi.org",
                }
                attached = httpx.post(
                    f"{CONN}/connector/saveAttachment", params={"sessionID": session},
                    headers=attachment_headers, content=path.read_bytes(), timeout=600,
                    trust_env=False,
                )
                result["attachment_created"] = attached.status_code == 201
                if not result["attachment_created"]:
                    result["errors"].append(f"附件上传失败：HTTP {attached.status_code}")
            except (OSError, httpx.HTTPError) as exc:
                result["errors"].append(f"附件上传失败：{exc}")

        created = []
        for _ in range(5):
            try:
                created = self.find_by_tag(marker)
            except (httpx.HTTPError, RuntimeError):
                created = []
            if len(created) == 1:
                break
            time.sleep(1)
        if len(created) != 1:
            result["errors"].append(f"无法用唯一标记定位新条目（找到 {len(created)} 个）")
            return result

        result["item_key"] = created[0]["key"]
        try:
            collection_result = self.set_exact_collection(created[0], collection_key)
        except httpx.HTTPError as exc:
            collection_result = {
                "assigned": False, "message": str(exc), "before": [], "after": [],
                "unexpected_before": [], "unexpected_after": [],
            }
        result["collection_assigned"] = collection_result["assigned"]
        result["collection_clean"] = (
            collection_result["assigned"] and not collection_result["unexpected_after"]
        )
        result["collection_before"] = collection_result["before"]
        result["collection_after"] = collection_result["after"]
        result["unexpected_collections_found"] = collection_result["unexpected_before"]
        if result["collection_clean"]:
            result["unexpected_collections_removed"] = collection_result["unexpected_before"]
        if not result["collection_clean"]:
            result["errors"].append(f"分类失败：{collection_result['message']}")
        if result["attachment_created"]:
            try:
                result["attachment_verified"] = self.verify_pdf(result["item_key"], path)
            except (httpx.HTTPError, ValueError, RuntimeError, OSError, TypeError, KeyError):
                result["attachment_verified"] = False
            if not result["attachment_verified"]:
                result["errors"].append("附件提交后未确认父条目与 PDF 内容，请检查 Zotero")
        return result

    def verify_pdf(self, parent, path):
        from manifest import file_digest
        expected = file_digest(path, "md5")
        for attempt in range(3):
            if attempt:
                time.sleep(1)
            for child in self.children(parent):
                data = child["data"]
                if (data.get("itemType") == "attachment" and data.get("parentItem") == parent
                        and data.get("contentType") == "application/pdf"
                        and not data.get("deleted") and data.get("md5") == expected):
                    return True
        return False


# Result-page authors are authoritative because the detail page may concatenate
# names without separators.
ROWS_JS = r"""()=>{
  const o=[];
  document.querySelectorAll('table.result-table-list tbody tr').forEach(tr=>{
    const a=tr.querySelector('td.name a'); if(!a) return;
    const t=Array.from(tr.querySelectorAll('td')).map(x=>(x.innerText||'').replace(/\s+/g,' ').trim());
    o.push({title:(a.innerText||'').trim(), href:a.href||a.getAttribute('href'),
            authors:t[2]||'', source:t[3]||'', date:t[4]||'', dtype:t[5]||'',
            cited:t[6]||'', downloads:t[7]||''});
  });
  return o;
}"""

DETAIL_JS = r"""() => {
  const txt=(s)=>{const e=document.querySelector(s);
    return e?(e.innerText||'').replace(/\u00a0/g,' ').replace(/[ \t]+/g,' ').trim():null;};
  const rows=Array.from(document.querySelectorAll('.row, .top-tip'))
      .map(e=>(e.innerText||'').replace(/\s+/g,' ').trim()).filter(t=>t&&t.length<400);
  let doi=null,fund=null,clc=null,album=null,topic=null;
  for(const t of rows){
    if(/^DOI/.test(t)) doi=(t.match(/DOI[：:]\s*([^\s]+)/)||[])[1]||null;
    if(/^基金/.test(t)) fund=t.replace(/^基金[^：:]*[：:]\s*/,'');
    const m=t.match(/分类号[：:]\s*([A-Za-z0-9\.\-\/]+)/); if(m) clc=m[1];
    const a=t.match(/专辑[：:]\s*([^专]*)/); if(a) album=a[1].trim();
    const s2=t.match(/专题[：:]\s*(.*)$/); if(s2) topic=s2[1].trim();
  }
  return {title:txt('.wx-tit h1'),authors:txt('#authorpart'),
    abstract:txt('#ChDivSummary'),keywords:txt('.keywords'),
    source_line:txt('.top-tip'),doi,fund,clc,album,topic,url:location.href};
}"""


def _clean_detail_field(value):
    if not value:
        return ""
    return re.split(
        r"\s*(?:分类号|专辑|专题|基金|CNKI类型|批次)\s*[：:]", str(value)
    )[0].strip(" ;；")


def build_cn_item(detail, rec, collection_name=None, batch=None):
    batch = batch or time.strftime("%Y-%m-%d")
    document_type = rec.get("dtype", "")
    author_text = rec.get("authors") or detail.get("authors") or ""
    creators = [
        {"creatorType": "author", "name": author}
        for author in clean_authors(author_text)
    ]
    extra = []
    for label, value in (("被引", rec.get("cited")), ("下载", rec.get("downloads"))):
        if str(value).isdigit():
            extra.append(f"{label}: {value}")
    for label, field in (
        ("分类号", "clc"), ("专辑", "album"), ("专题", "topic"), ("基金", "fund")
    ):
        value = _clean_detail_field(detail.get(field))
        if value:
            extra.append(f"{label}: {value}")
    extra += [f"CNKI类型: {document_type}", "来源: CNKI", f"批次: {batch}"]

    tags = [{"tag": f"批次:{batch}"}]
    if collection_name:
        tags.append({"tag": collection_name})
    keywords = (detail.get("keywords") or "").replace("关键词：", "")
    for keyword in re.split(r"[;；]", keywords):
        keyword = keyword.strip()
        if keyword and len(keyword) < 30:
            tags.append({"tag": keyword})

    item = {
        "itemType": "thesis" if document_type in ("博士", "硕士") else "journalArticle",
        "title": detail.get("title") or rec.get("title", ""),
        "creators": creators,
        "date": (rec.get("date") or "")[:10],
        "language": "zh-CN",
        "libraryCatalog": "CNKI",
        "url": detail.get("url") or rec.get("href") or "",
        "abstractNote": detail.get("abstract") or "",
        "extra": "\n".join(extra),
        "tags": tags,
    }
    if document_type in ("博士", "硕士"):
        item["thesisType"] = "博士学位论文" if document_type == "博士" else "硕士学位论文"
        item["university"] = re.sub(
            r"(211|985)工程院校|教育部直属院校|一流大学", "", rec.get("source", "")
        ).strip()
    else:
        item["publicationTitle"] = rec.get("source", "")
        source_line = (
            (detail.get("source_line") or "")
            .replace("查看该刊数据库收录来源", "")
            .strip()
        )
        match = re.match(
            r"^(.*?)\s*[.．]\s*(\d{4})(?:\s*[,，]\s*(\d+))?\s*[（(]([^）)]*)[）)]\s*[:：]\s*([\d\-+]+)",
            source_line,
        )
        if match:
            item["publicationTitle"] = match.group(1).strip()
            if match.group(3):
                item["volume"] = match.group(3).strip()
            item["issue"] = match.group(4).strip()
            item["pages"] = match.group(5).strip()
        if detail.get("doi"):
            item["DOI"] = normalize_doi(detail["doi"])
    return item


_CROSSREF_H = {
    "User-Agent": os.environ.get(
        "ZOT_CROSSREF_USER_AGENT",
        "Zotero-LitFetch/4.2",
    )
}


class CrossrefLookupError(RuntimeError):
    """The request failed, so the DOI's presence is unknown."""


def crossref(doi):
    normalized = normalize_doi(doi)
    encoded = quote(normalized, safe="")
    for attempt in range(3):
        delay = 2
        try:
            response = httpx.get(
                f"https://api.crossref.org/works/{encoded}", headers=_CROSSREF_H,
                timeout=30, trust_env=False,
            )
            if response.status_code == 200:
                message = response.json()["message"]
                fields = crossref_fields(message, normalized)
                if fields["doi"] != normalized:
                    raise CrossrefLookupError("Crossref 响应的 DOI 不一致，请人工核对")
                return fields
            if response.status_code == 404:
                return None
            if response.status_code == 429:
                reason = "Crossref 请求过于频繁（HTTP 429），请稍后再试"
                delay = 8
            elif 500 <= response.status_code < 600:
                reason = f"Crossref 服务暂不可用（HTTP {response.status_code}），请稍后再试"
            else:
                raise CrossrefLookupError(f"Crossref 请求失败（HTTP {response.status_code}），请检查访问权限和请求")
        except httpx.HTTPError:
            reason = "无法连接 Crossref，请检查网络或代理后重试。尚未核实这个 DOI"
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            reason = "Crossref 返回的数据格式异常，请稍后重试或人工核对"
        if attempt < 2:
            time.sleep(delay)
    raise CrossrefLookupError(reason)


def build_en_item(meta, collection_name=None, ref_id="", batch=None):
    batch = batch or time.strftime("%Y-%m-%d")
    creators = []
    for author in meta.get("authors", []):
        if author.get("family"):
            creators.append({
                "creatorType": "author", "firstName": author.get("given", ""),
                "lastName": author["family"],
            })
        elif author.get("name"):
            creators.append({"creatorType": "author", "name": author["name"]})
    extra = [f"Crossref被引: {meta.get('cited', 0)}"]
    if ref_id:
        extra.insert(0, f"文献编号: {ref_id}")
    extra += ["来源: Crossref", f"批次: {batch}"]
    tags = [{"tag": f"批次:{batch}"}]
    if collection_name:
        tags.append({"tag": collection_name})
    if ref_id:
        tags.append({"tag": ref_id})
    return {
        "itemType": "journalArticle",
        "title": meta.get("title", ""),
        "creators": creators,
        "publicationTitle": meta.get("journal", ""),
        "volume": meta.get("volume", ""),
        "issue": meta.get("issue", ""),
        "pages": meta.get("page", ""),
        "date": str(meta.get("year") or ""),
        "DOI": normalize_doi(meta.get("doi", "")),
        "url": meta.get("url") or f"https://doi.org/{normalize_doi(meta.get('doi', ''))}",
        "abstractNote": meta.get("abstract", ""),
        "language": "en",
        "libraryCatalog": "Crossref",
        "extra": "\n".join(extra),
        "tags": tags,
    }


def pdf_urls(doi):
    normalized = normalize_doi(doi)
    prefix = normalized.split("/")[0] if "/" in normalized else ""
    encoded = quote(normalized, safe="/")
    table = {
        "10.1111": f"https://onlinelibrary.wiley.com/doi/pdfdirect/{encoded}?download=true",
        "10.1002": f"https://onlinelibrary.wiley.com/doi/pdfdirect/{encoded}?download=true",
        "10.1177": f"https://journals.sagepub.com/doi/pdf/{encoded}",
        "10.1080": f"https://www.tandfonline.com/doi/pdf/{encoded}",
        "10.1207": f"https://www.tandfonline.com/doi/pdf/{encoded}",
        "10.1108": f"https://www.emerald.com/insight/content/doi/{encoded}/full/pdf",
        "10.1146": f"https://www.annualreviews.org/doi/pdf/{encoded}",
        "10.2307": f"https://journals.aom.org/doi/pdf/{encoded}",
        "10.5465": f"https://journals.aom.org/doi/pdf/{encoded}",
    }
    url = table.get(prefix)
    return [url] if url else []
