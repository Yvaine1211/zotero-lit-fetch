"""Offline checks for the first-run flow, import and safe rollback."""
import contextlib
import io
import json
import pathlib
import posixpath
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check
import browser
import collect
import init
import export
import status
import import_manifest
import manifest
import package_release
import prepare_collections
import review
import rollback
import zotcore
from zotcore import Zotero


class LocalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = pathlib.Path(temp.name)
        self.path = self.directory / "candidates.json"
        self.sample = review.demo_manifest()
        self.save()
        self.out = io.StringIO()
        redirect = contextlib.redirect_stdout(self.out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def save(self):
        manifest.write_json_atomic(self.path, self.sample)

    def test_resume_project_skips_questions_and_keeps_preferences(self):
        rules = self.directory / "rules.json"
        answers = ["屏幕阅读", "教育学", "综述", "阅读研究", "按主题推荐", "外文期刊",
                   "系统综述", "不限", "学龄前", "实验，综述", "2021", "", "y", "", ""]
        with patch.object(init, "RULES", rules), patch("builtins.input", side_effect=answers) as ask:
            self.assertEqual(init.main([]), 0)
            self.assertEqual(ask.call_count, len(answers))
            brief = init.load_rules()
            self.assertTrue(brief["project"]["root_confirmed"])
            brief["project"]["private_note"] = "not-for-display"
            manifest.write_json_atomic(rules, brief)
            saved = rules.read_bytes()
            self.assertEqual(check.main(["--onboarding"]), 0)
            self.assertEqual(init.main([]), 0)
            self.assertEqual(rules.read_bytes(), saved)
        summary = self.out.getvalue()
        for value in ["屏幕阅读", "教育学", "阅读研究", "按主题推荐", "外文期刊", "实验、综述",
                      "系统综述", "学龄前", "2021", "入库需要 PDF"]:
            self.assertIn(value, summary)
        self.assertNotIn("not-for-display", summary)

    def test_onboarding_preserves_damaged_settings(self):
        rules = self.directory / "rules.json"
        rules.write_bytes(b"{")
        with patch.object(init, "RULES", rules), contextlib.redirect_stderr(self.out), \
                patch("builtins.input") as ask:
            self.assertEqual(check.main(["--onboarding"]), 1)
            self.assertEqual(init.main([]), 2)
            self.assertEqual(rules.read_bytes(), b"{")
            ask.assert_not_called()

    def test_late_destination_changes_only_the_requested_scope(self):
        rules = self.directory / "rules.json"
        with patch.object(init, "RULES", rules), contextlib.redirect_stderr(self.out):
            self.assertEqual(init.main(["--topic", "阅读", "--year-min", "2020"]), 0)
            self.sample["project_brief"] = init.load_rules()
            self.assertFalse(self.sample["project_brief"]["project"]["root_confirmed"])
            self.save()
            original = self.path.read_bytes()
            self.assertEqual(init.main(["--confirm-root", "阅读/实证"]), 2)
            self.assertEqual(init.main(["--confirm-root", "阅读研究"]), 0)
            self.assertEqual(manifest.project_root(init.load_rules()), "阅读研究")
            self.assertEqual(self.path.read_bytes(), original)
            settings = rules.read_bytes()
            self.assertEqual(init.main(["--confirm-root", "覆盖"]), 2)
            self.assertEqual(init.main(["--confirm-root", "本批", "--manifest", str(self.path)]), 0)
            self.assertEqual(rules.read_bytes(), settings)
            self.sample["project_brief"]["project"].update(zotero_root_collection="本批", root_confirmed=True)
            self.assertEqual(manifest.load_manifest(self.path), self.sample)

    def test_pending_root_prevents_write_before_access_to_zotero(self):
        self.sample["project_brief"]["project"]["root_confirmed"] = False
        self.save()
        args = ["--manifest", str(self.path)]
        review.review(self.sample, self.path)
        self.assertIn("待确认", self.out.getvalue())
        with patch.object(prepare_collections, "Zotero") as folders, \
                patch.object(import_manifest, "Zotero") as writer, \
                patch.object(zotcore, "Zotero") as preflight, contextlib.redirect_stderr(self.out):
            self.assertEqual(check.main(["--for-import"] + args), 1)
            self.assertEqual(prepare_collections.main(args + ["--apply"]), 1)
            self.assertEqual(import_manifest.main(args), 2)
            for client in (folders, writer, preflight):
                client.assert_not_called()
        self.assertIn(manifest.ROOT_PENDING, self.out.getvalue())
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_pending_root_permits_read_only_duplicate_check(self):
        self.sample["project_brief"]["project"]["root_confirmed"] = False
        self.sample["records"] = self.sample["records"][:1]
        self.save()
        with patch.object(import_manifest, "Zotero") as client:
            client.return_value.find_duplicate.side_effect = [(None, ""), ({"key": "ABC"}, "match")]
            for status, code in (("blocked", 1), ("duplicate", 0)):
                self.assertEqual(import_manifest.main(["--manifest", str(self.path), "--dry-run"]), code)
                client.assert_called_with(read_only=True)
                results = json.loads((self.directory / "dry-run-results.json").read_text(encoding="utf-8"))
                self.assertEqual(results["records"][0]["status"], status)
            client.return_value.resolve_collection.assert_not_called()

    def test_legacy_root_is_retained_and_invalid_flag_rejected(self):
        project = self.sample["project_brief"]["project"]
        self.assertNotIn("root_confirmed", project)
        self.assertEqual(manifest.project_root(self.sample["project_brief"]), "阅读研究")
        with self.assertRaises(ValueError):
            init.confirm_root("新分类", self.path)
        project["root_confirmed"] = "false"
        self.assertTrue(manifest.validate_manifest(self.sample))

    def test_preview_reproduces_user_decisions_and_rule_failure_without_changes(self):
        original = self.path.read_bytes()
        counts = review.review(manifest.load_manifest(self.path), self.path)
        self.assertEqual(counts, {"approved": 1, "blocked": 1, "needs_review": 1})
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_release_extracts_to_canonical_folder_and_runs_without_packages(self):
        root = self.directory / "download-main"
        for file in package_release.release_files():
            new = root / file.relative_to(ROOT)
            new.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, new)
        marker = secrets.token_hex(24)
        for private in ("rules.json", "scripts/data/api_key.txt", "references/notes.md",
                        "scripts/private.py", "tests/local.py", "scripts/libs/lib.py"):
            file = root / private
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(marker, encoding="utf-8")
        archive = self.directory / "test.zip"
        subprocess.run([sys.executable, "-B", "-S", str(root / "scripts/package_release.py"),
                        "--output", str(archive)], check=True, capture_output=True)
        with zipfile.ZipFile(archive) as z:
            expected = {"zotero-lit-fetch/" + p for p in package_release.RELEASE_FILES}
            self.assertEqual(set(z.namelist()), expected)
            self.assertTrue(all(marker.encode() not in z.read(p) for p in z.namelist()))
            z.extractall(self.directory)
        clean = self.directory / "zotero-lit-fetch"
        initial = subprocess.run([sys.executable, "-B", "-S", "-X", "utf8",
                                  "scripts/check.py", "--onboarding"],
                                 cwd=clean, check=True, capture_output=True, encoding="utf-8")
        self.assertIn("尚未建立项目", initial.stdout)
        subprocess.run([sys.executable, "-B", "-S", "scripts/review.py", "--demo"],
                       cwd=clean, check=True, capture_output=True)
        self.assertFalse((clean / "rules.json").exists())
        self.assertFalse((clean / "scripts/data").exists())

    def test_crossref_network_failure_is_distinct_from_missing_record(self):
        timeout = zotcore.httpx.ReadTimeout("timeout")
        missing = Mock(status_code=404)
        found = Mock(status_code=200)
        found.json.return_value = {"message": {"title": ["Example"], "DOI": "10.1000/test"}}
        with patch("zotcore.httpx.get", side_effect=[timeout, timeout, timeout, missing, found]), \
                patch("zotcore.time.sleep"), patch("collect.browser_session") as browser:
            records = collect.collect_en(
                ["10.1000/a", "10.1000/b", "10.1000/test"], "demo", self.directory,
                None, True, lambda rows: None,
            )
        browser.assert_not_called()
        self.assertIn("网络", records[0]["errors"][0])
        self.assertIn("404", records[1]["errors"][0])
        self.assertEqual([r["decision"]["status"] for r in records],
                         ["needs_review", "needs_review", "pending"])
        self.assertEqual(records[2]["metadata"]["title"], "Example")

    def test_installer_includes_local_banner_and_excludes_build_notes(self):
        import xml.etree.ElementTree as ET

        target = self.directory / "guide.zip"
        self.assertEqual(package_release.main(["--install", "--output", str(target)]), 0)
        with zipfile.ZipFile(target) as archive:
            root = "zotero-lit-fetch/"
            guide = archive.read(root + "README.md").decode("utf-8")
            self.assertNotIn("## 维护者", guide)
            self.assertIn("(references/litfetch.svg)", guide)
            svg = ET.fromstring(archive.read(root + "references/litfetch.svg"))
            self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")
            self.assertFalse(any(e.tag.endswith("script") for e in svg.iter()))
            self.assertFalse(any(name.endswith(".zip") for name in archive.namelist()))

    def test_install_guide_links_demos_and_private_files(self):
        target = self.directory / "install.zip"
        self.assertEqual(package_release.main(["--install", "--output", str(target)]), 0)
        with zipfile.ZipFile(target) as archive:
            names = set(archive.namelist())
            self.assertTrue(all("/tests/" not in name and "/data/" not in name and
                                not name.endswith("/package_release.py") for name in names))
            for name in names:
                if not name.endswith(".md"):
                    continue
                text = archive.read(name).decode("utf-8")
                for link in re.findall(r"\[[^]]*\]\(([^)]+)\)", text):
                    if "://" not in link:
                        path = posixpath.join(posixpath.dirname(name), link.split("#")[0])
                        self.assertIn(posixpath.normpath(path), names)
                for command in re.findall(r"python (scripts/[\w-]+\.py)", text):
                    self.assertIn("zotero-lit-fetch/" + command, names)
            archive.extractall(self.directory)
        clean = self.directory / "zotero-lit-fetch"
        for command in (["review.py", "--demo"], ["shortlist.py", "--demo"], ["browser.py", "--help"]):
            subprocess.run([sys.executable, "-B", "-S", "scripts/" + command[0], command[1]],
                           cwd=clean, check=True, capture_output=True, timeout=15)
        self.assertFalse((clean / "scripts/data").exists())
        self.assertFalse((clean / "rules.json").exists())

    def test_launch_only_when_requested(self):
        with patch.object(browser.subprocess, "Popen") as open_window, \
                patch.object(browser, "find_browser", return_value="example"), \
                patch.object(browser, "DATA", self.directory), \
                patch.object(browser.time, "sleep"), patch.object(zotcore.httpx, "get") as ping:
            with self.assertRaises(SystemExit) as result:
                browser.main(["--help"])
            self.assertEqual(result.exception.code, 0)
            open_window.assert_not_called()
            ping.assert_not_called()
            ping.return_value.status_code = 200
            ping.return_value.json.return_value = {"webSocketDebuggerUrl": "local"}
            with patch.object(browser, "browser_port", return_value=9333):
                self.assertEqual(browser.main([]), 0)
            open_window.assert_called_once()
            self.assertIn("--remote-debugging-address=127.0.0.1", open_window.call_args.args[0])

    def test_local_reports_are_read_only_and_use_the_correct_project(self):
        history = self.directory / "demo" / "candidates.json"
        manifest.write_json_atomic(history, self.sample)
        with patch.object(zotcore, "RUNS_DIR", self.directory), \
                patch.object(zotcore, "Zotero") as client, \
                patch.object(export, "EXPORT", self.directory / "report"), \
                patch.dict("os.environ", {"ZOT_ROOT": "other"}):
            z = client.return_value
            z.resolve_root.return_value = {"key": "ROOT"}
            z.descendants.return_value = []
            z.items_in.return_value = []
            self.assertEqual(status.main(["--run-id", "demo"]), 0)
            z.resolve_root.assert_called_once_with(self.sample["project_brief"]["project"]["zotero_root_collection"])
            self.assertEqual(export.main([]), 0)
            z.resolve_root.assert_called_with("other")
            self.assertEqual(client.call_count, 2)
            for call in client.call_args_list:
                self.assertEqual(call.kwargs, {"read_only": True})

    def test_review_includes_citation_metadata_without_network(self):
        item = self.sample["records"][0]["zotero_item"]
        item.update(creators=[{"firstName": "Alex", "lastName": "River"}],
                    publicationTitle="Sample Journal", DOI="10.1000/mock")
        review.review(self.sample, self.path)
        for field in ("Alex River", "Sample Journal", "10.1000/mock"):
            self.assertIn(field, self.out.getvalue())

    def test_duplicate_visible_before_collection_exists(self):
        self.sample["records"][2]["zotero_item"]["date"] = "2022"
        self.save()
        with patch.object(import_manifest, "Zotero") as client:
            z = client.return_value
            z.find_duplicate.side_effect = [({"key": "OLD00001"}, "DOI"), (None, None)]
            z.resolve_collection.side_effect = ValueError("missing")
            self.assertEqual(import_manifest.main(["--manifest", str(self.path), "--dry-run"]), 1)
            client.assert_called_once_with(read_only=True)
            z.resolve_collection.assert_called_once()
            z.push_approved.assert_not_called()
        outcomes = json.loads((self.directory / "dry-run-results.json").read_text("utf-8"))["records"]
        self.assertEqual([x["status"] for x in outcomes], ["duplicate", "blocked"])
        self.assertTrue(outcomes[1]["duplicate_checked"])

    def test_input_mode_mismatch_never_contacts_a_provider(self):
        with patch.object(collect, "collect_cn") as cn, patch.object(collect, "collect_en") as en:
            for args, flag in [(["en", "--titles", "title"], "--dois"), (["cn", "--dois", "10.1234/a"], "--titles")]:
                with contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
                    collect.main(args)
                self.assertIn(flag, errors.getvalue().splitlines()[-1])
            cn.assert_not_called()
            en.assert_not_called()

    def test_invalid_settings_rejected_before_collecting_or_installing(self):
        import setup
        with patch.object(setup.subprocess, "run") as installer, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                setup.main(["--topic", "x", "--year-min", "2026", "--year-max", "2023"])
            installer.assert_not_called()
        brief = self.sample["project_brief"]
        brief["script_guardrails"]["journal_allowlist"] = ["Journal", None]
        rules = self.directory / "rules.json"
        manifest.write_json_atomic(rules, brief)
        with patch.object(init, "RULES", rules), self.assertRaises(RuntimeError):
            init.load_rules()

    def test_crossref_rate_limit_has_bounded_retries(self):
        with patch("zotcore.httpx.get", return_value=Mock(status_code=429)) as get, \
                patch("zotcore.time.sleep") as sleep:
            with self.assertRaisesRegex(zotcore.CrossrefLookupError, "429"):
                zotcore.crossref("10.1000/test")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_doi_check_does_not_need_browser_or_zotero(self):
        with patch.object(check, "load_brief", return_value=self.sample["project_brief"]), \
                patch.object(check, "check_browser") as browser, \
                patch.object(check, "check_zotero") as zotero:
            self.assertEqual(check.main(["--for-doi"]), 0)
        browser.assert_not_called()
        zotero.assert_not_called()

    def test_import_preflight_uses_manifest_project(self):
        with patch.object(check, "load_brief") as local, \
                patch.object(check, "check_zotero") as zotero:
            self.assertEqual(check.main(["--for-import", "--manifest", str(self.path)]), 0)
        local.assert_not_called()
        self.assertEqual(zotero.call_args.args[2], self.sample["project_brief"])

    def test_missing_path_or_html_cannot_satisfy_pdf_requirement(self):
        record = self.sample["records"][0]
        brief = self.sample["project_brief"]
        brief["script_guardrails"]["require_pdf"] = True
        file = self.directory / "article.pdf"
        file.write_bytes(b"<html>login</html>")
        for name in (None, file.name, "missing.pdf", "../outside.pdf"):
            record["pdf"] = {"status": "downloaded", "path": name}
            errors, path = manifest.check_candidate(self.path, record, brief)
            self.assertTrue(errors)
            self.assertIsNone(path)
        file.write_bytes(b"%PDF-1.7\n")
        record["pdf"]["path"] = file.name
        self.assertEqual(manifest.check_candidate(self.path, record, brief), ([], file.resolve()))

    def test_import_dry_run_preserves_previous_results_and_never_writes_to_zotero(self):
        prior = self.directory / "import-results.json"
        prior.write_bytes(b'{"run_id":"demo","records":[]}')
        before = prior.read_bytes()
        with patch.object(import_manifest, "Zotero") as zotero:
            client = zotero.return_value
            client.find_duplicate.return_value = (None, None)
            code = import_manifest.main(["--manifest", str(self.path), "--dry-run"])
        self.assertEqual(code, 1)  # One approved item is outside the year range.
        client.push_approved.assert_not_called()
        self.assertEqual(client.find_duplicate.call_count, 1)
        result = json.loads((self.directory / "dry-run-results.json").read_text("utf-8"))
        self.assertEqual([r["status"] for r in result["records"]], ["validated", "blocked"])
        self.assertEqual(prior.read_bytes(), before)
        self.assertFalse(list(self.directory.glob("import-results-history-*.json")))

    def test_new_item_key_persists_when_next_item_is_interrupted(self):
        self.sample["records"][2]["zotero_item"]["date"] = "2021"
        self.save()
        with patch.object(import_manifest, "Zotero") as zotero:
            client = zotero.return_value
            client.resolve_collection.return_value = {"key": "DEMOCOLL"}
            client.find_duplicate.side_effect = [(None, None), KeyboardInterrupt()]
            client.push_approved.return_value = {
                "item_created": True, "collection_assigned": True, "collection_clean": True,
                "attachment_requested": False, "item_key": "DEMO0001",
            }
            with self.assertRaises(KeyboardInterrupt):
                import_manifest.main(["--manifest", str(self.path)])
        _, created = rollback.load_result_history(self.directory, "demo")
        self.assertEqual([r["item_key"] for r in created], ["DEMO0001"])

    def test_cnki_detail_verification_stops_the_batch(self):
        page, engine = Mock(), Mock()
        page.url = "https://example.invalid/verify/"
        saved = []
        with patch.object(collect, "browser_session", return_value=(engine, None, page)), \
                patch.object(collect, "search_cn", return_value={"href": "https://example.invalid"}) as search:
            with self.assertRaises(collect.VerificationRequired):
                collect.collect_cn(["A", "B"], "demo", self.directory, None, True, saved.extend)
        search.assert_called_once()
        engine.stop.assert_called_once()
        self.assertEqual([r["decision"]["status"] for r in saved], ["needs_review"])

    def test_rollback_checks_key_and_tag_and_requires_opt_in(self):
        run = self.directory / "demo"
        manifest.write_json_atomic(run / "import-results.json", {
            "run_id": "demo", "records": [
                {"id": "a", "item_key": "DEMO0001", "item_created": True, "status": "complete"},
                {"id": "b", "item_key": "DEMO0002", "item_created": False, "status": "duplicate"},
            ],
        })
        item = {"key": "DEMO0001", "data": {"tags": [{"tag": "litfetch:demo:a"}]}}
        with patch.object(rollback, "RUNS_DIR", self.directory), patch.object(rollback, "Zotero") as zotero:
            client = zotero.return_value
            client.get.return_value = item
            client.find_by_tag.return_value = [item]
            self.assertEqual(rollback.main(["--run-id", "demo"]), 0)
            zotero.assert_called_once_with(read_only=True)
            self.assertTrue((run / "rollback-preview.json").is_file())
            self.assertFalse((run / "rollback-results.json").exists())
            client.trash_item.assert_not_called()
            client.find_by_tag.return_value = [item, item]
            self.assertEqual(rollback.main(["--run-id", "demo", "--yes"]), 1)
            client.trash_item.assert_not_called()
            client.find_by_tag.return_value = [item]
            client.trash_item.return_value = (True, "moved_to_trash")
            self.assertEqual(rollback.main(["--run-id", "demo", "--yes"]), 0)
            client.trash_item.assert_called_once_with(item)
            previous = (run / "rollback-results.json").read_bytes()
            self.assertEqual(rollback.main(["--run-id", "demo"]), 0)
            self.assertEqual((run / "rollback-results.json").read_bytes(), previous)

    def test_partial_rollback_shows_title_and_only_processes_selected_new_key(self):
        run = self.directory / "demo"
        manifest.write_json_atomic(run / "import-results.json", {
            "run_id": "demo", "records": [
                {"id": k, "item_key": k, "item_created": True, "status": "complete"}
                for k in ["DEMO0001", "DEMO0002"]
            ],
        })
        item = {"key": "DEMO0002", "data": {
            "title": "Test article", "tags": [{"tag": "litfetch:demo:DEMO0002"}],
        }}
        args = ["--run-id", "demo", "--item-key", "DEMO0002"]
        with patch.object(rollback, "RUNS_DIR", self.directory), patch.object(rollback, "Zotero") as zotero:
            client = zotero.return_value
            client.get.return_value = item
            client.find_by_tag.return_value = [item]
            client.trash_item.return_value = (True, "moved_to_trash")
            self.assertEqual(rollback.main(args), 0)
            self.assertIn("Test article", self.out.getvalue())
            client.get.assert_called_once_with("/items/DEMO0002")
            client.trash_item.assert_not_called()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rollback.main(args + ["--item-key", "OTHER001", "--yes"]), 2)
            client.trash_item.assert_not_called()
            self.assertEqual(rollback.main(args + ["--yes"]), 0)
            client.trash_item.assert_called_once_with(item)

    def test_unconfirmed_trash_and_version_conflicts_never_trigger_deletion(self):
        client = object.__new__(Zotero)
        client.h = {}
        item = {"key": "DEMO0001", "version": 2}
        with patch("zotcore.httpx.patch") as update, patch("zotcore.httpx.delete") as erase, \
                patch.object(client, "get", return_value=item) as read:
            update.return_value.status_code = 412
            self.assertFalse(client.trash_item(item)[0])
            read.assert_not_called()
            update.return_value.status_code = 204
            self.assertFalse(client.trash_item(item)[0])
            erase.assert_not_called()


if __name__ == "__main__":
    unittest.main()
