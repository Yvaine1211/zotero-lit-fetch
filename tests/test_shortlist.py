"""Offline scenarios for narrowing a topic without making acquisition decisions."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import shortlist as sl
from collect import selected_discovery_titles, select_cn_hit
from discover import discovery_record


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.plan = {"concepts": [["大学生", "本科生"], ["电子书", "数字阅读"]],
                     "prefer_journals": [], "exclude": []}
        self.rules = {"year_min": 2020}
        self.item = {"title": "本科生使用电子书的行为", "authors": "甲;乙", "date": "2023",
                     "source": "研究示例", "cited": "2", "dtype": "期刊",
                     "href": "https://kns.cnki.net/kcms2/article/abstract?v=test"}
        self.record = discovery_record(self.item, 1, 1, 1, "https://example.org")
        self.batch = {"run_id": "A", "kind": "litfetch_discovery", "query": {"text": "电子书"},
                      "project_brief": {"project": {"topic": "阅读"}, "script_guardrails": self.rules},
                      "records": [self.record]}

    def test_merge_tracks_both_searches_but_separates_different_publications(self):
        other = deepcopy(self.batch)
        other.update(run_id="B", query={"text": "本科生"})
        other["records"].append(dict(self.record, publication="另一刊物"))
        rows = sl.merge([self.batch, other])
        self.assertEqual(len(rows), 2)
        self.assertEqual([hit["batch"] for hit in rows[0]["hits"]], ["A", "B"])
        self.assertNotIn("hits", self.record)
        self.assertTrue(all(r["selection"]["status"] == "pending" for r in rows))

    def test_no_rewriting_decisions_or_mixing_projects(self):
        other = deepcopy(self.batch)
        other["project_brief"]["project"]["topic"] = "其他主题"
        with self.assertRaises(ValueError):
            sl.merge([self.batch, other])
        self.record["selection"]["status"] = "selected"
        with self.assertRaises(ValueError):
            sl.merge([self.batch])

    def test_preferred_venue_and_high_citations_cannot_replace_a_missing_concept(self):
        self.plan["prefer_journals"] = ["偏好刊物"]
        self.batch["records"].insert(0, dict(self.record, title="电子书广告投放",
                                            publication="偏好刊物", cited="9999"))
        rows = sl.merge([self.batch])
        sl.rank(rows, self.plan, self.rules)
        self.assertEqual(rows[0]["title"], self.item["title"])
        self.assertEqual(rows[1]["screen"]["bucket"], "uncertain")
        self.assertEqual(rows[1]["screen"]["missing"], ["大学生 / 本科生"])

    def test_abstract_can_supply_an_absent_concept_without_approval(self):
        self.record.update(title="数字阅读的行为研究")
        rows = sl.merge([self.batch])
        sl.rank(rows, self.plan, self.rules)
        self.assertEqual(rows[0]["screen"]["bucket"], "uncertain")
        rows[0]["evidence"] = {"abstract": "访谈了本科生。"}
        sl.rank(rows, self.plan, self.rules)
        self.assertEqual(rows[0]["screen"]["bucket"], "inspect")
        self.assertEqual(rows[0]["screen"]["hits"]["大学生 / 本科生"]["field"], "摘要")
        self.assertEqual(rows[0]["selection"]["status"], "pending")

    def test_year_and_explicit_journal_rules_and_ambiguity(self):
        self.rules["journal_allowlist"] = ["研究示例"]
        for changes, expected in [({"date": "2019"}, "outside"), ({"date": ""}, "uncertain"),
                                  ({"publication": "研究示例快报"}, "outside"), ({}, "inspect")]:
            result = sl.assess(dict(self.record, **changes), self.plan, self.rules)
            self.assertEqual(result["bucket"], expected)
        self.plan["exclude"] = ["行为"]
        self.assertEqual(sl.assess(self.record, self.plan, self.rules)["bucket"], "uncertain")

    def test_detail_is_only_used_with_matching_title_and_safe_address(self):
        page = Mock()
        page.url = self.item["href"]
        for link in ("https://example.org/detail/abc", "file:///a", "https://kns.cnki.net/x.pdf"):
            self.assertIn("error", sl.verify_metadata(page, dict(self.record, url=link), ""))
        page.goto.assert_not_called()
        page.evaluate.return_value = {"title": "另一篇", "abstract": "不应采用"}
        self.assertNotIn("abstract", sl.verify_metadata(page, self.record, ""))
        page.evaluate.return_value = {"title": self.item["title"], "abstract": "有效"}
        self.assertEqual(sl.verify_metadata(page, self.record, "")["abstract"], "有效")

    def test_captcha_stops_remaining_details(self):
        driver, context = Mock(), Mock()
        page = context.new_page.return_value
        page.url = "https://kns.cnki.net/verify/"
        self.batch["records"].append(dict(self.record, title="另一篇本科生电子书研究"))
        rows = sl.merge([self.batch])
        sl.rank(rows, self.plan, self.rules)
        with patch("collect.browser_session", return_value=(driver, context, None)):
            self.assertTrue(sl.enrich(rows, 2))
        page.goto.assert_called_once()
        page.evaluate.assert_not_called()
        driver.stop.assert_called_once()

    def test_shortlist_continues_to_precise_collection_only_after_selection(self):
        with tempfile.TemporaryDirectory() as temp, redirect_stdout(io.StringIO()):
            source = Path(temp) / "discovered.json"
            raw = json.dumps(self.batch)
            source.write_text(raw, encoding="utf-8")
            with patch.object(sl, "RUNS", Path(temp)), patch("collect.browser_session") as browser:
                self.assertEqual(sl.main(["--input", str(source), "--concept", "本科生",
                                          "--concept", "电子书|数字阅读"]), 0)
                browser.assert_not_called()
            output, = Path(temp).glob("shortlist-*/shortlist.json")
            self.assertEqual(selected_discovery_titles(output), [])
            data = json.loads(output.read_text(encoding="utf-8"))
            data["records"][0]["selection"].update(status="selected", reason="用户确认")
            output.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(selected_discovery_titles(output), [self.item["title"]])
            self.assertEqual(source.read_text(encoding="utf-8"), raw)

    def test_same_title_wrong_year_journal_or_author_is_not_downloaded(self):
        others = [dict(self.item, source="相似来源"), dict(self.item, authors="丙"),
                  dict(self.item, date="2024")]
        self.assertIsNone(select_cn_hit(others, self.item["title"], self.record))
        self.assertIs(select_cn_hit(others + [self.item], self.item["title"], self.record), self.item)
        self.assertIsNone(select_cn_hit(others, self.item["title"]))
        self.assertIs(select_cn_hit([self.item], self.item["title"]), self.item)


if __name__ == "__main__":
    unittest.main()
