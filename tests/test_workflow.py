import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import init as init_script
from init import validate_brief
from _runtime import configure_utf8_stdio
from collect import selected_discovery_titles, trigger_cnki_download
from discover import discovery_key, discovery_record, wait_for_cnki_results
from zotcore import collection_scope
from import_manifest import archive_previous_results
from manifest import guardrail_errors, resolve_pdf_path, validate_manifest
from package_release import release_files, validate_release_path
from rollback import created_records, has_exact_tag, load_result_history
from status import item_has_run_tag
from zotcore import Zotero, build_cn_item, normalize_doi


class ManifestTests(unittest.TestCase):
    def base_manifest(self):
        return {
            "schema_version": 1,
            "run_id": "run-1",
            "records": [{
                "id": "record-1",
                "zotero_item": {"title": "Example"},
                "decision": {"status": "pending", "collection": None},
            }],
        }

    def test_approved_record_requires_collection(self):
        data = self.base_manifest()
        data["records"][0]["decision"]["status"] = "approved"
        self.assertTrue(any("没有 collection" in error for error in validate_manifest(data)))

    def test_guardrails_are_deterministic(self):
        record = {
            "zotero_item": {
                "date": "2019", "publicationTitle": "Blocked Journal",
                "itemType": "journalArticle",
            },
            "pdf": {"status": "not_downloaded"},
        }
        brief = {"script_guardrails": {
            "year_min": 2020, "year_max": 2025, "require_pdf": True,
            "journal_allowlist": [], "journal_denylist": ["Blocked"],
            "document_types": ["journalArticle"],
        }}
        errors = guardrail_errors(record, brief)
        self.assertEqual(len(errors), 3)

    def test_pdf_path_cannot_escape_run_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest = pathlib.Path(folder) / "candidates.json"
            manifest.write_text("{}", encoding="utf-8")
            record = {"pdf": {"status": "downloaded", "path": "../secret.pdf"}}
            with self.assertRaises(ValueError):
                resolve_pdf_path(manifest, record)

    def test_noninteractive_brief_validation_and_write(self):
        brief = {
            "schema_version": 1,
            "project": {"topic": "主题", "zotero_root_collection": "根分类"},
            "agent_constraints": {"classification": {}},
            "script_guardrails": {
                "year_min": None, "year_max": None, "require_pdf": False,
                "journal_allowlist": [], "journal_denylist": [], "document_types": [],
            },
        }
        self.assertEqual(validate_brief(brief), [])
        with tempfile.TemporaryDirectory() as folder:
            source = pathlib.Path(folder) / "brief.json"
            target = pathlib.Path(folder) / "rules.json"
            source.write_text(json.dumps(brief), encoding="utf-8")
            with patch.object(init_script, "RULES", target):
                code = init_script.main(["--from-json", str(source), "--force"])
            self.assertEqual(code, 0)
            self.assertTrue(target.is_file())


class MetadataTests(unittest.TestCase):
    def test_cnki_result_page_authors_take_priority(self):
        detail = {"title": "题名", "authors": "叶茂林杜瀛", "url": "https://example"}
        result = {
            "title": "题名", "authors": "叶茂林;杜瀛", "source": "期刊",
            "date": "2020", "dtype": "期刊",
        }
        item = build_cn_item(detail, result)
        self.assertEqual(
            [creator["name"] for creator in item["creators"]], ["叶茂林", "杜瀛"]
        )

    def test_doi_normalization_keeps_nested_suffix(self):
        self.assertEqual(normalize_doi("https://doi.org/10.1000/ABC"), "10.1000/abc")
        self.assertEqual(normalize_doi("doi: 10.1000/A/b:c"), "10.1000/a/b:c")


class CommandLineTests(unittest.TestCase):
    def test_console_streams_are_reconfigured_as_utf8(self):
        class Stream:
            def __init__(self):
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        stdout = Stream()
        stderr = Stream()
        configure_utf8_stdio(stdout=stdout, stderr=stderr)
        self.assertEqual(stdout.calls, [{"encoding": "utf-8", "errors": "replace"}])
        self.assertEqual(stderr.calls, [{"encoding": "utf-8", "errors": "replace"}])

    def test_cnki_download_uses_page_script_and_requires_a_button(self):
        class Page:
            def __init__(self, result):
                self.result = result
                self.script = None

            def evaluate(self, script):
                self.script = script
                return self.result

        page = Page("#cajDown")
        self.assertEqual(trigger_cnki_download(page), "#cajDown")
        self.assertIn("cajDown", page.script)
        with self.assertRaises(RuntimeError):
            trigger_cnki_download(Page(None))

    def test_status_run_filter_requires_exact_run_prefix(self):
        item = {"data": {"tags": [{"tag": "litfetch:run-1:record-1"}]}}
        self.assertTrue(item_has_run_tag(item, "run-1"))
        self.assertFalse(item_has_run_tag(item, "run"))

    def test_discovery_is_deduplicated_and_requires_explicit_selection(self):
        row = {
            "title": "女性形象研究", "authors": "甲;乙", "source": "期刊",
            "date": "2024", "dtype": "期刊", "href": "https://example.test/item",
        }
        self.assertEqual(discovery_key(row), discovery_key(dict(row)))
        record = discovery_record(row, 2, 3, 4, "https://example.test/search")
        self.assertEqual(record["selection"]["status"], "pending")
        self.assertEqual(record["provenance"]["page"], 2)
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "discovered.json"
            data = {
                "kind": "litfetch_discovery",
                "records": [record, {
                    **record,
                    "title": "已选择题名",
                    "selection": {"status": "selected", "reason": "符合主题"},
                }],
            }
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(selected_discovery_titles(path), ["已选择题名"])

    def test_discovery_waits_for_cnki_async_results(self):
        class Page:
            def __init__(self, error=None):
                self.error = error
                self.script = None
                self.timeout = None

            def wait_for_function(self, script, timeout):
                self.script = script
                self.timeout = timeout
                if self.error:
                    raise self.error

        ready_page = Page()
        self.assertTrue(wait_for_cnki_results(ready_page, timeout=1234))
        self.assertIn("result-table-list", ready_page.script)
        self.assertEqual(ready_page.timeout, 1234)
        self.assertFalse(wait_for_cnki_results(Page(TimeoutError()), timeout=1))

    def test_export_includes_root_when_subcollections_exist(self):
        class ZoteroClient:
            def descendants(self, root_key):
                self.root_key = root_key
                return [("子分类", {"key": "CHILD001"})]

        client = ZoteroClient()
        root = {"key": "ROOT0001"}
        scope = collection_scope(client, "根分类", root)
        self.assertEqual(client.root_key, "ROOT0001")
        self.assertEqual(scope, [
            ("根分类", root),
            ("根分类/子分类", {"key": "CHILD001"}),
        ])

    def test_release_allowlist_excludes_local_runtime_data(self):
        relative_paths = {path.relative_to(ROOT).as_posix() for path in release_files(ROOT)}
        self.assertIn("SKILL.md", relative_paths)
        self.assertIn("scripts/package_release.py", relative_paths)
        self.assertNotIn("rules.json", relative_paths)
        self.assertFalse(any(path.startswith("scripts/data/") for path in relative_paths))
        self.assertFalse(any(path.startswith("scripts/libs/") for path in relative_paths))
        with self.assertRaises(ValueError):
            validate_release_path(pathlib.Path("scripts/data/api_key.txt"))


class ZoteroMutationTests(unittest.TestCase):
    def test_new_item_is_left_only_in_approved_collection(self):
        client = object.__new__(Zotero)
        client.h = {"Authorization": "Bearer test"}
        item = {
            "key": "ABC12345", "version": 7,
            "data": {"collections": ["OLD00001"]},
        }

        class Response:
            status_code = 204
            text = ""

        updated = {
            "key": "ABC12345", "version": 8,
            "data": {"collections": ["NEW00001"]},
        }
        with patch("zotcore.httpx.patch", return_value=Response()) as mocked, \
                patch.object(client, "get", return_value=updated):
            result = client.set_exact_collection(item, "NEW00001")
        self.assertTrue(result["assigned"])
        self.assertEqual(result["unexpected_before"], ["OLD00001"])
        self.assertEqual(result["unexpected_after"], [])
        self.assertEqual(
            mocked.call_args.kwargs["json"]["collections"], ["NEW00001"]
        )

    def test_pagination_reads_every_page(self):
        client = object.__new__(Zotero)
        first = [{"key": str(index)} for index in range(100)]
        second = [{"key": "last"}]
        with patch.object(client, "get", side_effect=[first, second]) as mocked:
            items = client.get_all("/items")
        self.assertEqual(len(items), 101)
        self.assertEqual(mocked.call_args_list[1].kwargs["params"]["start"], 100)

    def test_rollback_only_selects_items_created_by_this_run(self):
        results = {"records": [
            {"id": "a", "status": "complete", "item_created": True, "item_key": "AAAA1111"},
            {"id": "b", "status": "partial", "item_created": True, "item_key": "BBBB2222"},
            {"id": "c", "status": "duplicate", "item_created": False, "item_key": "CCCC3333"},
        ]}
        self.assertEqual([r["id"] for r in created_records(results)], ["a", "b"])
        item = {"data": {"tags": [{"tag": "litfetch:run-1:a"}]}}
        self.assertTrue(has_exact_tag(item, "litfetch:run-1:a"))
        self.assertFalse(has_exact_tag(item, "litfetch:run-1"))

    def test_import_history_preserves_created_item_for_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            run_dir = pathlib.Path(folder)
            latest = run_dir / "import-results.json"
            created = {
                "run_id": "run-1",
                "records": [{
                    "id": "a", "status": "complete", "item_created": True,
                    "item_key": "AAAA1111",
                }],
            }
            latest.write_text(json.dumps(created), encoding="utf-8")
            archived = archive_previous_results(latest)
            latest.write_text(json.dumps({
                "run_id": "run-1",
                "records": [{
                    "id": "a", "status": "duplicate", "item_created": False,
                    "item_key": "AAAA1111",
                }],
            }), encoding="utf-8")
            paths, records = load_result_history(run_dir, "run-1")
            self.assertEqual(len(paths), 2)
            self.assertTrue(archived.is_file())
            self.assertEqual([record["item_key"] for record in records], ["AAAA1111"])

    def test_rollback_sets_deleted_flag_with_version_and_checks_result(self):
        client = object.__new__(Zotero)
        client.h = {"Authorization": "Bearer test"}

        class Response:
            status_code = 204
            text = ""

        item = {"key": "AAAA1111", "version": 42}
        updated = {**item, "data": {"deleted": 1}}
        with patch("zotcore.httpx.patch", return_value=Response()) as mocked, \
                patch("zotcore.httpx.delete") as erase, \
                patch.object(client, "get", return_value=updated) as read:
            ok, _message = client.trash_item(item)
        erase.assert_not_called()
        read.assert_called_once_with("/items/AAAA1111")
        self.assertEqual(mocked.call_args.kwargs["json"], {"deleted": 1})
        self.assertTrue(ok)
        self.assertEqual(
            mocked.call_args.kwargs["headers"]["If-Unmodified-Since-Version"], "42"
        )

    def test_attachment_failure_is_not_reported_as_complete(self):
        client = object.__new__(Zotero)
        client.h = {"Authorization": "Bearer test"}

        class Response:
            def __init__(self, status_code):
                self.status_code = status_code
                self.text = ""

        created_item = {"key": "NEWITEM1", "version": 1, "data": {"collections": []}}
        with tempfile.TemporaryDirectory() as folder:
            pdf = pathlib.Path(folder) / "paper.pdf"
            pdf.write_bytes(b"%PDF-test")
            with patch("zotcore.httpx.post", side_effect=[Response(201), Response(500)]), \
                    patch.object(client, "find_by_tag", return_value=[created_item]), \
                    patch.object(client, "set_exact_collection", return_value={
                        "assigned": True, "message": "assigned_exact",
                        "before": [], "after": ["COL00001"],
                        "unexpected_before": [], "unexpected_after": [],
                    }):
                result = client.push_approved(
                    {"title": "Example", "tags": []}, "COL00001", "unique-marker", pdf
                )
        self.assertTrue(result["item_created"])
        self.assertFalse(result["attachment_created"])
        self.assertTrue(result["collection_assigned"])
        self.assertTrue(result["collection_clean"])
        self.assertTrue(any("附件上传失败" in error for error in result["errors"]))


if __name__ == "__main__":
    unittest.main()
