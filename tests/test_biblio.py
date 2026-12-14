"""先行研究の実在確認。ネットワークは使わず、照合先の応答を偽物に差し替えて試す。"""
import json
import tempfile
import unittest
from pathlib import Path

from leanreview import biblio, pipeline, report

EMPTY_RSS = '<rss version="2.0"><channel></channel></rss>'


def fake_get(url):
    if "api.crossref.org/works/" in url and "?" not in url:
        if "10.1000%2Freal" in url:
            return 200, json.dumps({"message": {"title": ["Real Article"], "author": [{"given": "Ann", "family": "Lee"}],
                                                "issued": {"date-parts": [[2020]]}, "DOI": "10.1000/real"}})
        return 404, ""
    if "api.crossref.org" in url:
        items = []
        if "Practice" in url:
            items = [{"title": ["The Practice of Management"], "author": [{"given": "Peter", "family": "Drucker"}],
                      "issued": {"date-parts": [[2012]]}, "DOI": "10.4324/x"}]
        return 200, json.dumps({"message": {"items": items}})
    if "openlibrary.org" in url:
        docs = []
        if "Practice" in url:
            docs = [{"title": "The Practice of Management", "author_name": ["Peter F. Drucker"], "first_publish_year": 1954, "key": "/works/OL1W"}]
        return 200, json.dumps({"docs": docs})
    if "cir.nii.ac.jp" in url:
        items = []
        if "%E7%9C%9F%E6%91%AF" in url:  # 真摯
            items = [{"title": "真摯さとインテグリティ", "dc:creator": ["中島 隆博"], "prism:publicationDate": "2025-12",
                      "link": {"@id": "https://cir.nii.ac.jp/crid/1"}}]
        return 200, json.dumps({"items": items})
    if "ndlsearch" in url:
        return 200, EMPTY_RSS
    if "openalex" in url:
        return 200, json.dumps({"results": []})
    return 0, ""


def offline(url):
    return 0, ""


class MatchTest(unittest.TestCase):
    def test_title_score_allows_subtitle_and_width_differences(self):
        self.assertGreater(biblio.title_score("マネジメント：基本と原則", "マネジメント : 基本と原則"), 0.95)
        self.assertGreater(biblio.title_score("The Practice of Management", "The practice of management: a study"), 0.88)
        self.assertLess(biblio.title_score("真摯さの系譜学", "日本的センスの経営学"), 0.5)

    def test_author_names_are_compared_only_in_the_same_script(self):
        self.assertEqual(biblio._name_keys("ピーター・F・ドラッカー、上田 惇生"), ["ドラッカー", "上田"])
        self.assertTrue(biblio.author_match("Peter F. Drucker", ["Drucker, Peter Ferdinand"]))
        self.assertFalse(biblio.author_match("John Smith", ["Drucker, Peter"]))
        self.assertIsNone(biblio.author_match("P.F.ドラッカー", ["Drucker, Peter Ferdinand"]))


class VerifyTest(unittest.TestCase):
    def verify(self, **work):
        work.setdefault("doi", "")
        return biblio.verify_work(work, get=fake_get, pause=0)

    def test_prefers_a_record_whose_year_matches(self):
        r = self.verify(authors="Peter F. Drucker", year="1954", title="The Practice of Management")
        self.assertEqual((r["status"], r["source"], r["notes"]), ("found", "Open Library", []))

    def test_doi_lookup(self):
        r = self.verify(authors="Ann Lee", year="2020", title="Real Article", doi="https://doi.org/10.1000/real")
        self.assertEqual((r["status"], r["source"]), ("found", "Crossref (DOI)"))
        r = self.verify(authors="Ann Lee", year="2020", title="Made Up", doi="10.1000/fake")
        self.assertEqual(r["status"], "not_found")
        self.assertIn("Crossref に登録がありません", r["errors"][0])

    def test_wrong_author_is_only_a_partial_match(self):
        r = self.verify(authors="John Smith", year="1954", title="The Practice of Management")
        self.assertEqual(r["status"], "partial")
        self.assertIn("著者が一致しません", r["notes"])

    def test_invented_work_is_not_found(self):
        r = self.verify(authors="山田 太郎", year="2019", title="架空の系譜学")
        self.assertEqual(r["status"], "not_found")

    def test_network_down_is_reported_as_error(self):
        r = biblio.verify_work({"authors": "A", "year": "", "title": "Anything", "doi": ""}, get=offline, pause=0)
        self.assertEqual(r["status"], "error")


class PriorStageTest(unittest.TestCase):
    def test_check_prior_and_report(self):
        root = Path(tempfile.mkdtemp())
        paper = root / "paper.txt"
        paper.write_text("真摯さとは何か\n\nドラッカーは『現代の経営』で真摯さを論じた。\n真摯さの重心は部下の育成にある。\n", encoding="utf-8")
        run = pipeline.create_run(paper, "general", root / "runs", "テスト")
        self.assertIn("{{CLAIMS}}", (Path(pipeline.__file__).parent.parent / "prompts" / "prior.md").read_text(encoding="utf-8"))
        _, user, _ = run.prompt("prior")
        self.assertIn("まだありません", user)
        run.write_json("prior.json", {
            "claims": [{"id": "C1", "claim": "真摯さの重心は育成にある", "quote": "真摯さの重心は部下の育成にある",
                        "novelty": "違いの説明が要る", "comment": "W1 と近い"}],
            "works": [
                {"id": "W1", "claim_ids": ["C1"], "authors": "Peter F. Drucker", "year": "1954", "title": "The Practice of Management",
                 "container": "Harper", "doi": "", "url": "https://example.org/w1", "relation": "同じ主張",
                 "relevance": "integrity を論じた", "paper_quote": "ドラッカーは『現代の経営』で真摯さを論じた"},
                {"id": "W2", "claim_ids": ["C1"], "authors": "山田 太郎", "year": "2019", "title": "架空の系譜学",
                 "container": "", "doi": "", "url": "", "relation": "反対・緊張", "relevance": "存在しない", "paper_quote": ""},
            ],
            "questions_for_author": [
                {"question": "Drucker（1954）との違いは何ですか", "work_ids": ["W1"]},
                {"question": "山田（2019）にどう答えますか", "work_ids": ["W2"]},
            ],
            "search_queries": ["Drucker integrity"],
        })
        data = pipeline.check_prior(run, get=fake_get, pause=0)
        self.assertEqual([w["verify"]["status"] for w in data["works"]], ["found", "not_found"])
        self.assertTrue(data["works"][0]["paper_quote_found"])
        self.assertEqual([q["grounded"] for q in data["questions"]], [True, False])
        self.assertTrue(data["claims"][0]["quote_found"])

        text = Path(report.build(run)).read_text(encoding="utf-8")
        for needle in ["先行研究との比較", "実在を確かめた先行研究", "実在を確かめられなかった文献", "先行研究についての問い",
                       "Drucker（1954）との違いは何ですか", "載せていません", "1 ／ 2"]:
            self.assertIn(needle, text)
        self.assertNotIn("山田（2019）にどう答えますか", text)


if __name__ == "__main__":
    unittest.main()
