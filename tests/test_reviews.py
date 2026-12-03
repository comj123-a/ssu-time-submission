from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from backend.app.engine import RecommendationError, recommend
from backend.app.review_embeddings import EmbeddingUnavailable, SbertEmbedder
from backend.app.reviews import analyze_reviews, apply_profiles
from backend.app.sample_data import CATALOG
from backend.app.sample_reviews import sample_reviews


def review(text, identifier="r1", section="ds-A"):
    return {"id": identifier, "sectionId": section, "text": text}


class ReviewTests(unittest.TestCase):
    def test_nonabsence_idioms(self):
        self.assertEqual(self.profile("과제는 제출할 게 끊임없이 생겨요.")["features"]["assignment"], .9)
        self.assertEqual(self.profile("출석을 빠짐없이 체크해요.")["features"]["attendance"], .9)
    def profile(self, *texts):
        return analyze_reviews([review(t, f"r{i}") for i,t in enumerate(texts)], CATALOG)["profiles"]["ds-A"]

    def test_regression_cases(self):
        path=Path(__file__).resolve().parents[1]/"data/examples/review-cases.json"
        for case in json.loads(path.read_text(encoding="utf-8")):
            with self.subTest(text=case["text"],feature=case["feature"]):
                self.assertEqual(self.profile(case["text"])["features"][case["feature"]],case["expected"])

    def test_explicit_topics_no_attribute_leak(self):
        p=self.profile("과제는 적고 시험이 많아요. 팀플은 없어요.")
        self.assertEqual(p["features"]["assignment"],.1)
        self.assertEqual(p["features"]["exam"],.9)
        self.assertEqual(p["features"]["teamwork"],.1)
        self.assertIsNone(p["features"]["grading"])

    def test_conflicting_reviews_not_factual_medium(self):
        p=self.profile("과제가 적어요.","과제가 많아요.")
        self.assertIsNone(p["features"]["assignment"])
        f=p["featureProfiles"]["assignment"]
        self.assertEqual(f["status"],"mixed")
        self.assertEqual(f["support"],2)

    def test_contradictory_single_review_abstains(self):
        p=self.profile("과제는 적어요. 하지만 과제가 많아요.")
        self.assertEqual(p["featureProfiles"]["assignment"]["status"],"mixed")

    def test_duplicate_text_does_not_raise_support(self):
        a=analyze_reviews([review("과제가 적어요.","1"),review("과제가 적어요.","2")],CATALOG)
        self.assertEqual(a["meta"]["duplicatesRemoved"],1)
        self.assertEqual(a["profiles"]["ds-A"]["reviewCount"],1)

    def test_one_vote_per_review_for_same_feature(self):
        p=self.profile("과제가 적어요. 과제는 거의 없어요.")
        self.assertEqual(p["featureProfiles"]["assignment"]["support"],1)

    def test_absent_and_unclear_are_distinct(self):
        p=self.profile("과제는 잘 모르겠어요.")
        self.assertEqual(p["featureProfiles"]["assignment"]["status"],"unclear")
        self.assertEqual(p["featureProfiles"]["teamwork"]["status"],"missing")

    def test_samples_cover_all_features_and_missing_section(self):
        a=analyze_reviews(sample_reviews(),CATALOG)
        self.assertEqual(a["meta"]["reviewCount"],30)
        self.assertTrue(all(v is not None for v in a["profiles"]["ds-A"]["features"].values()))
        self.assertTrue(all(v is None for v in a["profiles"]["human-A"]["features"].values()))

    def test_profiles_replace_manual_values_not_fill_unknowns(self):
        before=deepcopy(CATALOG)
        a=analyze_reviews([review("과제가 많아요.")],CATALOG)
        updated=apply_profiles(CATALOG,a)
        self.assertEqual(updated[0]["sections"][0]["features"]["assignment"],.9)
        self.assertIsNone(updated[0]["sections"][0]["features"]["teamwork"])
        self.assertIsNone(updated[0]["sections"][1]["features"])
        self.assertEqual(CATALOG,before)

    def test_text_change_changes_recommendation(self):
        def run(low_id):
            texts=[review("과제가 적어요." if s["id"]==low_id else "과제가 많아요.",s["id"],s["id"]) for s in CATALOG[0]["sections"]]
            catalog=apply_profiles(CATALOG,analyze_reviews(texts,CATALOG))
            return recommend({"courseIds":["data-structures"],"preferences":{"priority":"taste","targets":{"assignment":{"value":.1,"weight":3}}}},catalog)["plans"][0]
        self.assertEqual(run("ds-A")["id"],"ds-A")
        self.assertEqual(run("ds-B")["id"],"ds-B")

    def test_partial_evidence_reported_in_recommendation(self):
        catalog=apply_profiles(CATALOG,analyze_reviews([review("과제가 적어요.")],CATALOG))
        result=recommend({"courseIds":["data-structures"],"pins":{"data-structures":"ds-A"},"preferences":{"targets":{"assignment":{"value":.1,"weight":1},"teamwork":{"value":.1,"weight":1}}}},catalog)
        metrics=result["plans"][0]["metrics"]
        self.assertEqual(metrics["evidenceCoverage"],50)
        self.assertIn("자료구조",metrics["missingEvidence"])

    def test_invalid_reviews(self):
        invalid=[{},[review("")],[review("x",section="unknown")],[review("x"*2001)], [review("ok", "   ")], [review("bad\ud800")], [review("ok", "bad\udfff")],
                 [review("ok","same"),review("another","same")],[{**review("ok"),"password":"not-a-password"}],
                 [review("ok",str(i)) for i in range(101)]]
        for rows in invalid:
            with self.subTest(rows_type=type(rows)),self.assertRaises(RecommendationError):
                analyze_reviews(rows,CATALOG)

    def test_missing_model_has_no_silent_fallback(self):
        with patch("backend.app.review_embeddings.embedding_status",return_value={"ready":False}):
            with self.assertRaises(EmbeddingUnavailable):SbertEmbedder()

    def test_optional_adapter_contract_with_explicit_fake(self):
        class FakeEmbedder:
            model_name="TEST DOUBLE, NOT A REAL MODEL"
            def vote(self,text,feature):return [{"value":.9,"quote":text,"method":"sbert","similarity":.8,"margin":.2}]
        a=analyze_reviews([review("과제는 감당하기 버거웠어요.")],CATALOG,analyzer="sbert-hybrid",embedder=FakeEmbedder())
        self.assertEqual(a["profiles"]["ds-A"]["features"]["assignment"],.9)
        self.assertEqual(a["meta"]["embeddingEvidenceCount"],1)

    def test_repeatable_fingerprint_tracks_text(self):
        a=analyze_reviews([review("과제가 적어요.")],CATALOG)
        b=analyze_reviews([review("과제가 적어요.")],CATALOG)
        c=analyze_reviews([review("과제가 많아요.")],CATALOG)
        self.assertEqual(a,b)
        self.assertNotEqual(a["meta"]["fingerprint"],c["meta"]["fingerprint"])


if __name__=="__main__":unittest.main()
