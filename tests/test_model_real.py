"""Opt-in real local model tests. Never reported as real-world review accuracy."""
from copy import deepcopy
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from backend.app.engine import recommend
from backend.app.review_embeddings import get_embedder, SbertEmbedder, MODEL_NAME, DEFAULT_MODEL_DIRECTORY
from backend.app.reviews import analyze_reviews, apply_profiles
from backend.app.sample_data import CATALOG
from backend.app.sample_reviews import sample_reviews
from backend.app.storage import Store

@unittest.skipUnless(os.environ.get("SSU_RUN_MODEL_TESTS") == "1" and
    (Path(__file__).resolve().parents[1] / 'models/ko-sroberta-multitask').is_dir(),
    "Optional historical comparison model is not bundled; MiniLM is the project default")
class RealModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep the established Korean comparison regressions independent of the default.
        comparison = Path(__file__).resolve().parents[1] / "models" / "ko-sroberta-multitask"
        with patch.dict(os.environ, {"SSU_EMBEDDING_MODEL_PATH": str(comparison)}):
            cls.model = SbertEmbedder()

    def test_actual_vectors_normalized_and_deterministic(self):
        vectors = self.model.encode(["과제가 적어요.", "과제가 적어요.", "과제가 많아요."])
        self.assertEqual(len(vectors[0]), 768)
        self.assertTrue(all(math.isfinite(v) for row in vectors for v in row))
        self.assertAlmostEqual(sum(v*v for v in vectors[0]), 1, places=5)
        self.assertEqual(vectors[0], vectors[1])
        self.assertNotEqual(vectors[0], vectors[2])

    def test_real_vector_cache_uses_digests_and_recomputes_after_clear(self):
        text = '과제는 한 학기에 손에 꼽을 정도예요. 실제 CPU 캐시 회귀용 자작 문장'
        vector = self.model.vector(text)
        self.assertEqual(len(vector), 768)
        self.assertTrue(all(len(key) == 64 and text not in key for key in self.model.vector_cache.entries))
        self.model.vector_cache.clear()
        self.assertEqual(len(self.model.vector_cache.entries), 0)
        self.assertEqual(self.model.vector(text), vector)

    def test_semantic_fallback_actually_changes_recommendation(self):
        rows = [{"id":"a","sectionId":"ds-A","text":"과제는 한 학기에 손에 꼽을 정도예요."},
                {"id":"b","sectionId":"ds-B","text":"과제가 상당한 분량이에요."},
                {"id":"c","sectionId":"ds-C","text":"과제량은 보통이에요."}]
        body = {"courseIds":["data-structures"],"preferences":{"priority":"taste","targets":{"assignment":{"value":.1,"weight":3}}}}
        rules = analyze_reviews(rows, CATALOG)
        semantic = analyze_reviews(rows, CATALOG, analyzer="sbert-hybrid", embedder=self.model)
        self.assertEqual(recommend(body,apply_profiles(CATALOG,rules))["plans"][0]["id"], "ds-C")
        self.assertEqual(recommend(body,apply_profiles(CATALOG,semantic))["plans"][0]["id"], "ds-A")
        self.assertEqual(semantic["profiles"]["ds-A"]["featureProfiles"]["assignment"]["evidence"][0]["method"], "sbert")
        swapped = deepcopy(rows)
        swapped[0]["text"],swapped[1]["text"] = swapped[1]["text"],swapped[0]["text"]
        analysis = analyze_reviews(swapped,CATALOG,analyzer="sbert-hybrid",embedder=self.model)
        self.assertEqual(recommend(body,apply_profiles(CATALOG,analysis))["plans"][0]["id"], "ds-B")

    def test_real_embedding_storage_and_delete_cascade(self):
        rows = [{"id":"r1","sectionId":"ds-A","text":"과제는 한 학기에 손에 꼽을 정도예요."}]
        analysis = analyze_reviews(rows,CATALOG,analyzer="sbert-hybrid",embedder=self.model)
        vectors = self.model.encode([rows[0]["text"]])
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp)/"test.sqlite3")
            _, owner = store.create_session()
            batch = store.save_batch(rows,analysis,owner,vectors,self.model.model_revision)
            self.assertEqual(Store(store.path).stats()["embeddings"],1)
            self.assertEqual(store.batch(batch["meta"]["batchId"],owner)["meta"]["model"],"jhgan/ko-sroberta-multitask")
            self.assertTrue(store.delete_batch(batch["meta"]["batchId"],owner))
            self.assertEqual(store.stats()["embeddings"],0)

    def test_semantics_abstains_on_hearsay_hypothetical_and_effort(self):
        for feature,text in [("assignment","과제가 많다고 들었어요."),("assignment","과제가 많으면 좋겠어요."),("grading","학점은 노력한 만큼 받을 수 있었어요.")]:
            self.assertEqual(self.model.vote(text,feature),[])

    def test_demo_has_real_semantic_evidence(self):
        result = analyze_reviews(sample_reviews(),CATALOG,analyzer="sbert-hybrid",embedder=self.model)
        self.assertGreater(result["meta"]["modelEvidenceCount"],0)


@unittest.skipUnless(os.environ.get("SSU_RUN_MODEL_TESTS") == "1", "Optional real model tests; set SSU_RUN_MODEL_TESTS=1")
class DefaultMiniLMTests(unittest.TestCase):
    def test_checkpointed_analysis_matches_uncached_and_resumes_without_model_calls(self):
        from backend.app.review_jobs import WorkCache
        model=get_embedder()
        rows=[{'id':'checkpoint-low','sectionId':'ds-A','text':'과제는 한 학기에 손에 꼽을 정도예요. 시험은 어렵지 않아요.'},
              {'id':'checkpoint-mixed','sectionId':'ds-B','text':'중간 시험은 쉽지만 기말은 많이 어려웠어요. 팀플은 없어요.'}]
        plain=analyze_reviews(rows,CATALOG,analyzer='sbert-hybrid',embedder=model)
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/'checkpoint.sqlite3');token,_=store.create_session('sample',{})
            owner=store.session(token)['id'];cache=WorkCache(store,owner,model.analysis_revision,lambda:None)
            progress=[]
            cached=analyze_reviews(rows,CATALOG,analyzer='sbert-hybrid',embedder=model,
                vote_cache=cache,progress=lambda done,total:progress.append((done,total)))
            self.assertEqual(cached,plain)
            self.assertEqual(progress[-1],(14,14))
            with patch.object(model,'prepare',side_effect=AssertionError('checkpoint should reuse votes')),patch.object(model,'vote',side_effect=AssertionError('checkpoint should reuse votes')):
                resumed=analyze_reviews(rows,CATALOG,analyzer='sbert-hybrid',embedder=model,vote_cache=cache)
            self.assertEqual(resumed,plain)

    @classmethod
    def setUpClass(cls):
        cls.model = get_embedder()

    def test_default_model_identity_and_normalized_384_vectors(self):
        self.assertEqual(MODEL_NAME, "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
        self.assertEqual(self.model.model_name, MODEL_NAME)
        self.assertEqual(Path(self.model.directory), Path(os.environ.get('SSU_EMBEDDING_MODEL_PATH', DEFAULT_MODEL_DIRECTORY)).resolve())
        vectors = self.model.encode(["과제가 적어요.", "과제가 적어요.", "과제가 많아요."])
        self.assertEqual(len(vectors[0]), 384)
        self.assertTrue(all(math.isfinite(v) for row in vectors for v in row))
        self.assertAlmostEqual(sum(v*v for v in vectors[0]), 1, places=5)
        self.assertEqual(vectors[0], vectors[1])
        self.assertNotEqual(vectors[0], vectors[2])

    def test_actual_analysis_and_recommendation_keep_minilm_identity(self):
        analysis = analyze_reviews(sample_reviews(), CATALOG, analyzer="sbert-hybrid", embedder=self.model)
        self.assertEqual(analysis["meta"]["model"], MODEL_NAME)
        self.assertEqual(analysis["meta"]["modelRevision"], self.model.model_revision)
        self.assertTrue(analysis["meta"]["embeddingsConnected"])
        result = recommend({"courseIds":["data-structures"], "preferences":{"priority":"taste"}}, apply_profiles(CATALOG,analysis))
        self.assertTrue(result["plans"])
        self.assertGreater(len(self.model.vector_cache.entries), 0)

    def test_actual_vectors_save_and_delete_without_other_model_mixing(self):
        rows = [{"id":"minilm-r1","sectionId":"ds-A","text":"과제가 적어요."}]
        analysis = analyze_reviews(rows, CATALOG, analyzer="sbert-hybrid", embedder=self.model)
        vectors = self.model.encode([rows[0]["text"]])
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp)/"minilm.sqlite3")
            _, owner = store.create_session()
            batch = store.save_batch(rows, analysis, owner, vectors, self.model.model_revision)
            self.assertEqual(store.batch(batch["meta"]["batchId"],owner)["meta"]["model"], MODEL_NAME)
            with store.connection() as db:
                saved_vector = db.execute("SELECT model, dimension, vector FROM embeddings WHERE batch_id=?", (batch["meta"]["batchId"],)).fetchone()
                self.assertEqual(saved_vector["model"], MODEL_NAME)
                self.assertEqual(saved_vector["dimension"], 384)
            self.assertEqual(store.stats()["embeddings"], 1)
            self.assertTrue(store.delete_batch(batch["meta"]["batchId"],owner))
            self.assertEqual(store.stats()["embeddings"], 0)

    def test_unconfirmed_review_statements_remain_abstentions(self):
        self.assertEqual(self.model.vote("과제가 많다고 들었어요.", "assignment"), [])
        self.assertEqual(self.model.vote("학점은 노력한 만큼 받을 수 있었어요.", "grading"), [])
