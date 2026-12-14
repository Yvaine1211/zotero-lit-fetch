"""Offline integration tests for discovery, open copies and scoped collection creation."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bibliography as bib
import authorize
import check
import collect
import discover
import import_manifest
import init
import manifest
import open_access as oa
import prepare_collections as pc
import review
import shortlist
from zotcore import Zotero, httpx

DOI = "10.1234/example"
META = {"doi": DOI, "title": "Light from a planet", "authors": [{"family": "García"}],
        "year": 2025, "journal": "Test Journal"}
PDF = b"%PDF-1.7\ncontent\n%%EOF\n"
ID = "2401.12345"


def citation(doi=DOI, author="Garcia", title=META["title"]):
    fields = {"doi": doi, "author": author + ", A", "title": title, "arxiv_id": ID}
    return "".join(f'<meta name="citation_{k}" content="{v}">' for k, v in fields.items())


class Local(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.path = self.root / "candidates.json"
        self.pdf = self.root / "file.pdf"
        for call in [contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
                     patch("open_access._pace"), patch("collect.pause"), patch("zotcore.time.sleep")]:
            call.__enter__()
            self.addCleanup(call.__exit__, None, None, None)

    def test_authorize_never_prints_keys_and_does_not_save_one_time_response(self):
        path = self.root / "local.txt"
        token = "synthetic-private-value"
        stream = io.StringIO()
        reply = Mock()
        with patch.object(authorize, "KEY_FILE", path), patch.object(httpx, "get", return_value=Mock(
                status_code=200, headers={"zotero-server-id": "test"})), \
                patch.object(httpx, "post", return_value=reply) as post, contextlib.redirect_stdout(stream):
            reply.json.return_value = {"remember": False, "key": token}
            self.assertEqual(authorize.main([]), 1)
            self.assertFalse(path.exists())
            reply.json.return_value = {"remember": True, "key": token}
            self.assertEqual(authorize.main([]), 0)
            self.assertEqual(path.read_text("utf-8"), token)
            self.assertEqual(authorize.main([]), 0)
            self.assertEqual(post.call_count, 2)
            reply.json.return_value = {"remember": False, "key": "different"}
            self.assertEqual(authorize.main(["--renew"]), 1)
            self.assertEqual(path.read_text("utf-8"), token)
        self.assertNotIn(token, stream.getvalue())

    def test_whitelist_excludes_similar_journal_at_import(self):
        brief = {"script_guardrails": {"journal_allowlist": ["Journal of Stars"]}}
        row = {"zotero_item": {"publicationTitle": "Journal of Stars and Galaxies"}}
        self.assertTrue(manifest.guardrail_errors(row, brief))
        row["zotero_item"]["publicationTitle"] = "JOURNAL  OF STARS"
        self.assertEqual(manifest.guardrail_errors(row, brief), [])

    def test_related_but_incomplete_research_stays_visible_without_automatic_selection(self):
        row = {"id": "a", "authors": "Smith", "publication": "Journal", "date": "2022",
               "doi": DOI, "title": "Planet DMS", "hits": [], "selection": {"status": "pending"}}
        related = dict(row, id="b", doi="10.1234/other", title="Planet haze", references=[DOI])
        rows = [row, related]
        shortlist.rank(rows, {"concepts": [["Planet"], ["DMS"]], "prefer_journals": [], "exclude": []}, {})
        self.assertEqual(related["screen"]["bucket"], "uncertain")
        self.assertEqual(related["screen"]["related_to_inspect"], ["a"])
        self.assertEqual(related["selection"]["status"], "pending")

    def test_quick_init_does_not_overwrite(self):
        dest = self.root / "rules.json"
        with patch.object(init, "RULES", dest):
            self.assertEqual(init.main(["--topic", "topic", "--require-pdf", "--year-min", "2024"]), 0)
            saved = dest.read_bytes()
            self.assertEqual(init.main(["--topic", "other"]), 2)
            self.assertEqual(saved, dest.read_bytes())
            brief = init.load_brief_file(dest)
            self.assertEqual(brief["project"]["zotero_root_collection"], "topic")
            self.assertTrue(brief["script_guardrails"]["require_pdf"])

    def test_science_metadata(self):
        fields = bib.crossref_fields({"title": ["He <scp>I</scp> &amp; CO<sub>2</sub>"],
            "abstract": "<jats:title>Abstract</jats:title><jats:p>a &lt; b</jats:p><jats:p>OK</jats:p>",
            "author": [{"given": "A. \n B.", "family": "<b>García</b>"}], "article-number": "e123"})
        self.assertEqual(fields["title"], "He I & CO₂")
        self.assertEqual(fields["abstract"], "a < b OK")
        self.assertEqual(fields["authors"][0]["family"], "García")
        self.assertEqual(fields["authors"][0]["given"], "A. B.")
        self.assertEqual(fields["page"], "e123")

    def test_math_keeps_one_representation(self):
        math = '<mml:math xmlns:mml="urn:x"><mml:msubsup><mml:mn>5</mml:mn>' \
               '<mml:mn>−2</mml:mn><mml:mn>+7</mml:mn></mml:msubsup></mml:math>'
        self.assertEqual(bib.clean(math), "5₋₂⁺⁷")
        self.assertEqual(bib.clean("<inline-formula><tex-math>x</tex-math>" + math + "</inline-formula>"), "x")
        self.assertEqual(bib.clean("<math><bad/></math>"), "[公式待核对]")

    def test_discovery_and_handoff(self):
        item = {"type": "journal-article", "title": ["Planet"], "issued": {"date-parts": [[2025]]},
                "container-title": ["Journal"], "author": [{"family": "García"}], "abstract": "DMS",
                "reference": [{"DOI": "10.1234/other"}], "DOI": DOI}
        response = Mock()
        response.json.return_value = {"message": {"items": [item, dict(item, DOI="10.1234/other")]}}
        with patch.object(discover.httpx, "get", return_value=response) as get:
            rows = discover.search_crossref("planet", 2, {"year_min": 2024})
            self.assertIn("from-pub-date:2024-01-01", get.call_args.kwargs["params"]["filter"])
        data = {"project_brief": {"project": {"topic": "x"}}, "query": {"text": "planet"},
                "kind": "litfetch_discovery", "run_id": "a", "records": rows}
        merged = shortlist.merge([data, dict(data, run_id="b")])
        self.assertEqual(len(merged), 2)
        shortlist.rank(merged, {"concepts": [["planet"], ["DMS"]], "prefer_journals": [], "exclude": []}, {})
        self.assertEqual(merged[0]["screen"]["bucket"], "inspect")
        self.assertEqual(merged[1]["screen"]["cited_by"], [merged[0]["id"]])
        self.assertEqual(len(merged[0]["hits"]), 2)
        self.assertFalse(shortlist.mentions("DMS", "ADMS"))
        self.assertEqual(merged[0]["selection"]["status"], "pending")
        merged[0]["selection"] = {"status": "selected", "reason": "test"}
        manifest.write_json_atomic(self.path, dict(data, records=merged))
        sources = collect.read_sources(self.path, True)
        self.assertEqual(list(sources), [DOI])
        with patch.object(collect, "crossref", return_value=dict(META, title="Planet")), \
                patch.object(oa, "fetch") as fetch, patch.object(collect, "browser_session") as browser:
            result = collect.collect_en([DOI], "run", self.root, None, True, lambda r: None, sources, "auto")
        self.assertEqual(result[0]["decision"]["status"], "pending")
        self.assertEqual(result[0]["selection_evidence"]["reason"], "test")
        fetch.assert_not_called()
        browser.assert_not_called()

    def test_one_off_discovery_keeps_its_own_project_during_collection(self):
        local = self.root / "rules.json"
        temporary = self.root / "project-brief-temp.json"
        current = review.demo_manifest()["project_brief"]
        manifest.write_json_atomic(local, current)
        original = local.read_bytes()
        brief = review.demo_manifest()["project_brief"]
        brief["project"].update(topic="天文学", zotero_root_collection="天文学", root_confirmed=False)
        brief["script_guardrails"]["year_min"] = 2024
        manifest.write_json_atomic(temporary, brief)
        selected = {"doi": DOI, "source": "Crossref", "title": META["title"],
                    "selection": {"status": "selected", "reason": "test"}}
        with patch.object(init, "RULES", local), patch.object(discover, "RUNS_DIR", self.root), \
                patch.object(collect, "RUNS_DIR", self.root), \
                patch.object(discover, "search_crossref", return_value=[selected]) as search, \
                patch.object(collect, "crossref", return_value=META):
            override = ["--brief", str(temporary)]
            self.assertEqual(check.main(["--for-doi"] + override), 0)
            self.assertEqual(discover.main(["en", "--query", "planet", "--run-id", "a"] + override), 0)
            self.assertEqual(search.call_args.args[2]["year_min"], 2024)
            self.assertEqual(collect.main(["en", "--dois", DOI, "--skip-pdf", "--run-id", "b"] + override), 0)
            temporary.unlink()
            inputs = ["en", "--discovery", str(self.root / "a/discovered.json"), "--skip-pdf"]
            self.assertEqual(collect.main(inputs + ["--run-id", "c"]), 0)
            for folder in ("b", "c"):
                result = manifest.load_manifest(self.root / folder / "candidates.json")
                self.assertEqual(result["project_brief"], brief)
                self.assertEqual(result["records"][0]["decision"]["status"], "pending")
            self.assertEqual(local.read_bytes(), original)

    def test_no_fallback_to_current_project_when_discovery_brief_is_invalid(self):
        inputs = ["cn", "--discovery", str(self.path)]
        batch = {"kind": "litfetch_discovery", "records": [
            {"title": "阅读研究", "selection": {"status": "selected"}}]}
        manifest.write_json_atomic(self.path, batch)
        with patch.object(collect, "load_rules") as current, patch.object(collect, "collect_cn") as cn, \
                patch.object(collect, "RUNS_DIR", self.root):
            with self.assertRaises(SystemExit):
                collect.main(inputs)
            batch["project_brief"] = review.demo_manifest()["project_brief"]
            manifest.write_json_atomic(self.path, batch)
            with self.assertRaises(SystemExit):
                collect.main(inputs + ["--brief", str(self.path)])
            current.assert_not_called()
            cn.assert_not_called()

    def test_sources_reject_ambiguous_or_invalid_input(self):
        for rows in ([{"doi": DOI}, {"doi": "https://doi.org/" + DOI.upper()}],
                     [{"doi": DOI, "arxiv": "https://example.invalid/" + ID}],
                     [{"doi": DOI, "arxiv": "../other"}], []):
            manifest.write_json_atomic(self.path, {"papers": rows})
            with self.assertRaises(RuntimeError):
                collect.read_sources(self.path)

    def test_title_conflict_blocks_before_requesting_pdf(self):
        with patch.object(collect, "crossref", return_value=META), patch.object(oa, "fetch") as fetch:
            rows = collect.collect_en([DOI], "r", self.root, None, False, lambda r: None,
                                      {DOI: {"title": "Different"}}, "auto")
        self.assertEqual(rows[0]["decision"]["status"], "needs_review")
        fetch.assert_not_called()

    def network(self, handler):
        factory = httpx.Client
        return patch.object(httpx, "Client", side_effect=lambda **kw: factory(
            transport=httpx.MockTransport(handler), **kw))

    def test_explicit_arxiv_rejects_doi_author_or_title_conflict(self):
        for html in (citation(doi="10.1234/other"), citation(author="Jones"), citation(title="Similar title")):
            with self.network(lambda req: httpx.Response(200, text=html)), self.assertRaises(oa.Mismatch):
                oa.fetch(META, self.pdf, ID)
            self.assertFalse(self.pdf.exists())

    def test_exact_registered_subtitle_is_supported_without_fuzzy_title_matching(self):
        meta = dict(META, subtitle="A new analysis")
        self.assertTrue(bib.matches_title(meta, "Light from a planet. A new analysis"))
        self.assertTrue(bib.matches_title(meta, META["title"]))
        self.assertFalse(bib.matches_title(meta, "Light from a planet. A new interpretation"))
        self.assertFalse(bib.matches_title(meta, "A new analysis"))

    def test_auto_lookup_rechecks_page_and_downloads_from_fixed_origin(self):
        urls = []

        def handler(req):
            urls.append(str(req.url))
            if req.url.host == "api.openalex.org":
                return httpx.Response(200, json={"doi": "https://doi.org/" + DOI, "locations": [
                    {"landing_page_url": "http://arxiv.org/abs/" + ID, "pdf_url": "https://example.invalid/"}]})
            if "/abs/" in req.url.path:
                return httpx.Response(200, text=citation(doi="10.48550/arxiv." + ID))
            return httpx.Response(200, content=PDF)
        with self.network(handler):
            result = oa.fetch(META, self.pdf)
        self.assertEqual(urls[1:], ["https://arxiv.org/abs/" + ID, "https://arxiv.org/pdf/" + ID])
        self.assertEqual(result["sha256"], hashlib.sha256(PDF).hexdigest())
        self.assertIn("未列期刊 DOI", result["matched_by"])
        result["path"] = self.pdf.name
        self.pdf.write_bytes(PDF + b"changed")
        with self.assertRaises(ValueError):
            manifest.resolve_pdf_path(self.path, {"pdf": result})

    def test_atom_search_requires_a_unique_hit(self):
        entry = f"<entry><id>http://arxiv.org/abs/{ID}</id><title>Light from a planet</title>" \
                "<author><name>Alex Garcia</name></author></entry>"
        client = Mock()
        for many in (False, True):
            other = entry.replace(ID, "2401.55555") if many else ""
            client.get.return_value.content = f'<feed xmlns="http://www.w3.org/2005/Atom">{entry}{other}</feed>'
            if many:
                with self.assertRaises(ValueError):
                    oa.search_arxiv(client, META)
            else:
                self.assertEqual(oa.search_arxiv(client, META)[0], ID)

    def test_europe_pmc_requires_open_matching_record(self):
        row = {"pmcid": "PMC123", "doi": DOI, "isOpenAccess": "Y", "hasPDF": "Y", "title": META["title"]}

        def handler(req):
            if req.url.host == "www.ebi.ac.uk":
                return httpx.Response(200, json={"resultList": {"result": [row]}})
            return httpx.Response(200, content=PDF)
        with self.network(handler):
            self.assertEqual(oa.fetch(META, self.pdf, provider="pmc")["source"], "Europe PMC")
            row["isOpenAccess"] = "N"
            self.assertEqual(oa.fetch(META, self.root / "no.pdf", provider="pmc")["status"], "not_downloaded")

    def test_incomplete_pdf_login_redirect_and_denial_leave_no_file(self):
        for status, body in [(200, b"%PDF-truncated"), (200, b"<html>"), (302, PDF), (403, PDF)]:
            with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(status, content=body))) as client:
                with self.assertRaises((ValueError, httpx.HTTPError)):
                    oa.download(client, "https://example.invalid", self.pdf)
            self.assertFalse(list(self.root.iterdir()))

    def test_collection_scope_and_idempotence(self):
        state = [{"key": "A", "data": {"name": "Elsewhere"}},
                 {"key": "B", "data": {"name": "Child", "parentCollection": "A"}}]
        z = Mock()
        z.all_collections.side_effect = lambda: state.copy()
        def post(method, path, json):
            self.assertEqual((method, path), ("POST", "/collections"))
            key = str(len(state))
            state.append({"key": key, "data": json[0]})
            resp = Mock()
            resp.json.return_value = {"successful": {"0": {"key": key}}}
            return resp
        z._request.side_effect = post
        pc.prepare(z, "Root", ["Child"])
        z._request.assert_not_called()
        self.assertEqual(pc.prepare(z, "Root", ["Child"], True), ["2", "3"])
        self.assertEqual(state[-1]["data"]["parentCollection"], "2")
        self.assertEqual(pc.prepare(z, "Root", ["Child"], True), [])
        self.assertEqual(z._request.call_count, 2)

    def test_ambiguous_names_stop_before_any_write(self):
        z = Mock()
        z.all_collections.return_value = [{"key": "A", "data": {"name": "Root"}}] + [
            {"key": k, "data": {"name": "Child", "parentCollection": "A"}} for k in ["B", "C"]]
        with self.assertRaises(ValueError):
            pc.prepare(z, "Root", ["New", "Child"], True)
        z._request.assert_not_called()

    def test_failed_creation_or_inconsistent_readback_stops(self):
        for result in ({"failed": {"0": "oops"}}, {"success": {"0": "KEY"}}):
            z = Mock()
            z.all_collections.return_value = []
            z._request.return_value.json.return_value = result
            with self.assertRaises(ValueError):
                pc.prepare(z, "Root", ["Child"], True)
            z._request.assert_called_once()

    def test_targets_only_approved_and_guarded(self):
        data = review.demo_manifest()
        manifest.write_json_atomic(self.path, data)
        with self.assertRaises(ValueError):
            pc.targets(self.path)
        data["records"][-1]["decision"]["status"] = "rejected"
        manifest.write_json_atomic(self.path, data)
        self.assertEqual(pc.targets(self.path), ("阅读研究", ["阅读行为"]))

    def test_read_only_never_reads_key_or_writes(self):
        with patch.object(Zotero, "_sid", return_value="server"), patch.object(httpx, "post") as post:
            z = Zotero(read_only=True)
            self.assertNotIn("Authorization", z.h)
            with self.assertRaises(RuntimeError):
                z._request("POST", "/collections")
            with self.assertRaises(RuntimeError):
                z.push_approved({}, "B", marker="marker")
            post.assert_not_called()

    def test_attachment_verification_needs_same_parent_and_bytes(self):
        self.pdf.write_bytes(PDF)
        data = {"itemType": "attachment", "contentType": "application/pdf", "parentItem": "A",
                "md5": manifest.file_digest(self.pdf, "md5")}
        z = Mock()
        z.children.return_value = [{"data": data}]
        self.assertTrue(Zotero.verify_pdf(z, "A", self.pdf))
        self.assertFalse(Zotero.verify_pdf(z, "B", self.pdf))
        self.pdf.write_bytes(PDF + b"changed")
        self.assertFalse(Zotero.verify_pdf(z, "A", self.pdf))

    def test_approximate_tag_does_not_identify_a_new_item(self):
        z = Mock()
        z.get_all.return_value = [{"key": "old", "data": {"tags": [{"tag": "litfetch:run:10"}]}}]
        self.assertEqual(Zotero.find_by_tag(z, "litfetch:run:1"), [])

    def test_local_protocol_preview_create_import_verify_and_skip_duplicate(self):
        self.pdf.write_bytes(PDF)
        data = review.demo_manifest()
        data["records"] = data["records"][:1]
        record = data["records"][0]
        record["zotero_item"].update(DOI=DOI, url="https://doi.org/" + DOI)
        record["pdf"] = {"status": "downloaded", "path": self.pdf.name,
                         "sha256": manifest.file_digest(self.pdf)}
        manifest.write_json_atomic(self.path, data)
        key = self.root / "temporary.txt"
        collections, items, attachments, sessions = [], [], [], []

        def local(method, url, **kw):
            path = url.split("/api/users/0")[-1]
            reply = Mock(status_code=200)
            if method == "POST" and path == "/collections":
                self.assertIn("Authorization", kw["headers"])
                code = "C" + str(len(collections))
                collections.append({"key": code, "data": kw["json"][0]})
                reply.json.return_value = {"success": {"0": code}}
            elif method == "GET":
                reply.json.return_value = {"/collections": collections, "/items": items,
                                           "/items/NEW/children": attachments}[path]
            else:
                self.fail(url)
            return reply

        def connector(url, **kw):
            self.assertNotIn("Authorization", kw["headers"])
            if url.endswith("/saveItems"):
                sessions.append(kw["json"])
                item = dict(kw["json"]["items"][0], collections=["C1"])
                items.append({"key": "NEW", "version": 1, "data": item})
            elif url.endswith("/saveAttachment"):
                self.assertEqual(kw["params"]["sessionID"], sessions[0]["sessionID"])
                self.assertEqual(json.loads(kw["headers"]["X-Metadata"])["parentItemID"],
                                 sessions[0]["items"][0]["id"])
                self.assertEqual(kw["content"], PDF)
                attachments.append({"data": {"itemType": "attachment", "parentItem": "NEW",
                                    "contentType": "application/pdf", "md5": manifest.file_digest(self.pdf, "md5")}})
            else:
                self.fail(url)
            return Mock(status_code=201)

        args = ["--manifest", str(self.path)]
        with patch("zotcore.KEY_FILE", key), patch.object(Zotero, "_sid", return_value="server"), \
                patch.object(httpx, "request", side_effect=local), patch.object(httpx, "post", side_effect=connector), \
                patch.object(httpx, "patch", side_effect=AssertionError("unexpected change")):
            self.assertEqual(pc.main(args), 0)
            self.assertEqual(collections, [])
            key.write_text("test", encoding="utf-8")
            self.assertEqual(pc.main(args + ["--apply"]), 0)
            self.assertEqual(collections[1]["data"]["parentCollection"], "C0")
            key.unlink()
            self.assertEqual(import_manifest.main(args + ["--dry-run"]), 0)
            self.assertFalse(items)
            key.write_text("test", encoding="utf-8")
            self.assertEqual(import_manifest.main(args), 0)
            report = self.root / "import-results.json"
            outcome = json.loads(report.read_text("utf-8"))["records"][0]
            self.assertEqual(outcome["status"], "complete")
            self.assertTrue(outcome["attachment_verified"])
            self.assertEqual(import_manifest.main(args), 0)
            self.assertEqual(json.loads(report.read_text("utf-8"))["records"][0]["status"], "duplicate")
            self.assertEqual(len(sessions), 1)
            self.assertEqual(len(attachments), 1)


if __name__ == "__main__":
    unittest.main()
