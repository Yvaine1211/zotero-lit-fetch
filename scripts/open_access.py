"""Resolve open copies on known repositories. No cookies, arbitrary URLs or write access."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import os
from pathlib import Path
from urllib.parse import quote
import re
import tempfile
import time
from xml.etree import ElementTree as ET

from bibliography import comparable, matches_title
from zotcore import httpx, normalize_doi

ARXIV = re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z][a-zA-Z.-]*/[0-9]{7})(?:v[1-9][0-9]*)?")
LIMIT = 100 * 1024 * 1024
_last_arxiv = None


class Mismatch(ValueError):
    """An explicitly supplied record conflicts with the publisher metadata."""


def arxiv_id(value):
    value = re.sub(r"^(?:arxiv:|https://arxiv\.org/(?:abs|pdf)/)", "", value.strip(), flags=re.I)
    value = re.sub(r"\.pdf$", "", value)
    if not ARXIV.fullmatch(value):
        raise ValueError("arXiv 编号格式不正确")
    return value


def _pace():
    global _last_arxiv
    if _last_arxiv is not None:
        time.sleep(max(0, 3.2 - (time.monotonic() - _last_arxiv)))
    _last_arxiv = time.monotonic()


class Citation(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") and values.get("content"):
            self.fields.setdefault(values["name"].lower(), values["content"])


def match(meta, title, surname, doi):
    doi = normalize_doi(doi)
    if doi.startswith("10.48550/arxiv."):
        doi = ""
    if doi and doi != meta["doi"]:
        raise Mismatch("arXiv 所列期刊 DOI 冲突")
    if not matches_title(meta, title):
        raise Mismatch("arXiv 题名不一致")
    first = next(iter(meta.get("authors") or []), {})
    author = comparable(first.get("family") or first.get("name"))
    if not author or comparable(surname) != author:
        raise Mismatch("arXiv 第一作者不一致或缺失")
    return "期刊 DOI、题名和第一作者" if doi else "题名和第一作者，未列期刊 DOI"


def explicit_arxiv(client, meta, identifier):
    identifier = arxiv_id(identifier)
    _pace()
    response = client.get("https://arxiv.org/abs/" + identifier)
    response.raise_for_status()
    page = Citation()
    page.feed(response.text)
    fields = page.fields
    base = re.sub(r"v\d+$", "", identifier)
    if fields.get("citation_arxiv_id") not in (base, identifier):
        raise Mismatch("arXiv 页面编号不一致或缺失")
    evidence = match(meta, fields.get("citation_title"), fields.get("citation_author", "").split(",")[0],
                     fields.get("citation_doi"))
    return identifier, evidence


def lookup_identifier(client, doi):
    """Use only the arXiv identifier from the matching OpenAlex work."""
    response = client.get("https://api.openalex.org/works/https://doi.org/" + quote(doi, safe="/"),
                          params={"select": "doi,locations"}, timeout=15)
    response.raise_for_status()
    work = response.json()
    if normalize_doi(work.get("doi")) != doi:
        raise ValueError("OpenAlex DOI 不一致")
    codes = set()
    for location in work.get("locations") or []:
        for field in ("landing_page_url", "pdf_url"):
            url = location.get(field) or ""
            if re.match(r"^https?://arxiv\.org/(?:abs|pdf)/", url, re.I):
                try:
                    codes.add(arxiv_id(re.sub("^http:", "https:", url, flags=re.I)))
                except ValueError:
                    continue
    if len(codes) != 1:
        raise ValueError("未找到唯一 arXiv 编号")
    return codes.pop()


def search_arxiv(client, meta):
    words = re.findall(r"[^\W_]+", meta["title"])[:10]
    if len(words) < 3:
        raise ValueError("题名过短，请提供 arXiv 编号")
    _pace()
    response = client.get("https://export.arxiv.org/api/query", params={
        "search_query": 'ti:"' + " ".join(words) + '"', "max_results": 5,
    })
    response.raise_for_status()
    feed = ET.fromstring(response.content)
    atom = "{http://www.w3.org/2005/Atom}"
    if feed.tag != atom + "feed":
        raise ValueError("arXiv 未返回检索结果")
    hits = {}
    for entry in feed.findall(atom + "entry"):
        link = entry.findtext(atom + "id") or ""
        name = entry.findtext(atom + "author/" + atom + "name") or ""
        first = next(iter(meta.get("authors") or []), {})
        parts = len((first.get("family") or first.get("name") or "").split())
        try:
            identifier = arxiv_id(link.split("/abs/")[-1])
            hits[identifier] = match(meta, entry.findtext(atom + "title"),
                                     " ".join(name.split()[-parts:]),
                                     entry.findtext("{http://arxiv.org/schemas/atom}doi"))
        except ValueError:
            continue
    if len(hits) != 1:
        raise ValueError(f"arXiv 匹配 {len(hits)} 条，无法唯一定位")
    return next(iter(hits.items()))


def europe_pmc(client, meta):
    doi = meta["doi"]
    if not re.fullmatch(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", doi):
        raise ValueError("Europe PMC 不支持这个 DOI 格式")
    response = client.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", params={
        "query": f'DOI:"{doi}" AND OPEN_ACCESS:y AND HAS_PDF:y', "format": "json", "pageSize": 5,
    })
    response.raise_for_status()
    items = response.json()["resultList"]["result"]
    hits = {row["pmcid"] for row in items if row.get("isOpenAccess") == "Y"
            and row.get("hasPDF") == "Y" and re.fullmatch(r"PMC[0-9]+", row.get("pmcid") or "")
            and normalize_doi(row.get("doi")) == doi and matches_title(meta, row.get("title"))}
    if len(hits) != 1:
        raise ValueError("Europe PMC 未找到唯一的开放 PDF")
    return hits.pop()


def download(client, url, destination):
    """Keep partial responses out of the run folder, even after interruption."""
    digest = hashlib.sha256()
    size = 0
    next_report = 1024 * 1024
    tail = b""
    destination = Path(destination)
    destination.parent.mkdir(exist_ok=True, parents=True)
    with client.stream("GET", url, timeout=90) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("PDF 响应不完整")
        fd, temp = tempfile.mkstemp(dir=destination.parent, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                for chunk in response.iter_bytes(chunk_size=65536):
                    if not size and not chunk.startswith(b"%PDF-"):
                        raise ValueError("响应不是 PDF")
                    size += len(chunk)
                    if size > LIMIT:
                        raise ValueError("PDF 超过 100 MiB，请人工核对")
                    digest.update(chunk)
                    tail = (tail + chunk)[-4096:]
                    out.write(chunk)
                    if size >= next_report:
                        print(f"  开放 PDF 已接收 {size / 1048576:.1f} MiB", flush=True)
                        next_report += 2 * 1024 * 1024
            if b"%%EOF" not in tail:
                raise ValueError("未检测到完整 PDF 文件尾")
            os.replace(temp, destination)
        finally:
            Path(temp).unlink(missing_ok=True)
    return digest.hexdigest()


def fetch(meta, destination, identifier=None, provider="auto"):
    attempts = []
    channels = ["arxiv"] if identifier else (["arxiv", "pmc"] if provider == "auto" else [provider])
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False,
                      headers={"User-Agent": "Zotero-LitFetch/4.2"}) as client:
        for channel in channels:
            try:
                if channel == "arxiv":
                    if not identifier and provider == "auto":
                        try:
                            identifier = lookup_identifier(client, meta["doi"])
                        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError) as exc:
                            attempts.append(f"OpenAlex 未定位唯一编号（{type(exc).__name__}）")
                    code, evidence = (explicit_arxiv(client, meta, identifier) if identifier
                                      else search_arxiv(client, meta))
                    source = "arXiv"
                    landing = "https://arxiv.org/abs/" + code
                    url = "https://arxiv.org/pdf/" + code
                    _pace()
                else:
                    code = europe_pmc(client, meta)
                    source, evidence = "Europe PMC", "期刊 DOI、题名与开放状态"
                    landing = "https://europepmc.org/articles/" + code
                    url = landing + "?pdf=render"
                checksum = download(client, url, destination)
                return {"status": "downloaded", "source": source, "source_url": landing,
                        "matched_by": evidence, "sha256": checksum, "error": None, "attempts": attempts}
            except Mismatch:
                raise
            except httpx.HTTPStatusError as exc:
                attempts.append(f"{channel} HTTP {exc.response.status_code}")
            except (httpx.HTTPError, ET.ParseError, KeyError, TypeError, AttributeError) as exc:
                attempts.append(f"{channel} 请求或解析失败（{type(exc).__name__}）")
            except ValueError as exc:
                attempts.append(f"{channel} {exc}")
    return {"status": "not_downloaded", "path": None, "attempts": attempts, "error": "；".join(attempts)}
