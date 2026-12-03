"""Authored reviews only. No school network, credentials or personal database."""
from copy import deepcopy
import importlib.util
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.main import app, database
from backend.app.academic import LoginGate
from backend.app.prepared_data import PreparedStore
from backend.app.storage import Store
from backend.app.synthetic_review_demo import documents, scenarios, context, ROOT
from backend.app.review_vectors import ReviewVectorStore, VectorSearchUnavailable, sentences, vector_blob
from backend.app.reviews import rule_votes

HAS_VEC = importlib.util.find_spec('sqlite_vec') is not None


class FakeEmbedder:
    """Deterministic test vectors, never a claim of semantic/model quality."""
    model_name = 'fake-384-test-only'
    model_revision = 'fake-v1'
    def __init__(self): self.encodes = 0
    def vector(self, text):
        votes, _ = rule_votes(text, 'assignment')
        value = votes[0]['value'] if votes else .5
        return [1-value, value, .01] + [0.] * 381
    def encode(self, texts):
        self.encodes += 1
        return [self.vector(text) for text in texts]
    def vote(self, text, feature): return []


class VectorValidationTests(unittest.TestCase):
    def test_exact_sentences_and_negation_are_not_truncated(self):
        raw = ' 과제가 적지는 않아요. 팀플은 없습니다!\n과제가 적지는 않아요.'
        parts = list(sentences(raw))
        self.assertEqual(parts, ['과제가 적지는 않아요.', '팀플은 없습니다!'])
        self.assertTrue(all(p in raw for p in parts))
        self.assertEqual(list(sentences('과제' + '가' * 650 + ' 없지는 않습니다.')), [])

    def test_invalid_dimensions_nan_zero_and_booleans_are_rejected(self):
        for row in ([.1]*3, [0.]*384, [True]*384, [float('nan')]*384, [float('inf')]*384):
            with self.assertRaises(VectorSearchUnavailable): vector_blob(row)
        self.assertEqual(len(vector_blob([.1]*384)), 1536)

    def test_optional_extension_missing_is_explicit_not_fake_success(self):
        with patch.dict('sys.modules', {'sqlite_vec': None}):
            from backend.app.review_vectors import load_extension
            import sqlite3
            with sqlite3.connect(':memory:') as db:
                with self.assertRaises(VectorSearchUnavailable): load_extension(db)


@unittest.skipUnless(HAS_VEC, 'optional sqlite-vec not installed')
class ReviewVectorTests(unittest.TestCase):
    def setUp(self):
        # Structural tests must not load an optional real CrossEncoder implicitly.
        mode = patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'off'})
        mode.start()
        self.addCleanup(mode.stop)
        (ROOT / 'artifacts').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'artifacts')
        self.path = Path(self.temp.name) / 'synthetic-review-vector-test.sqlite3'
        self.store = Store(self.path)
        self.model = FakeEmbedder()
        catalog, reviews = documents()
        self.prepared = PreparedStore(self.store)
        self.prepared.import_catalog(catalog.model_dump_json())
        self.meta = self.prepared.import_reviews(json.dumps(reviews), embedder=self.model)
        self.analysis = self.prepared.analysis(self.meta['analysisId'], self.meta['catalogFingerprint'])
        self.vector_store = ReviewVectorStore(self.store)
        self.current = {'id': 'test-not-real', 'mode': 'sample'}
        self.rows = self.vector_store.source_rows('prepared', self.meta['analysisId'], self.current)

    def tearDown(self):
        database.cache_clear()
        self.temp.cleanup()

    def index(self):
        return self.vector_store.ensure_index('prepared', self.meta['analysisId'], self.rows, self.analysis, self.model)

    def test_float32_sql_cosine_matches_brute_force_and_scopes_section(self):
        key, cached, count = self.index()
        self.assertFalse(cached)
        self.assertGreater(count, len(self.rows))
        query = self.model.vector('과제가 적어요')
        found = self.vector_store.search(key, 'synthetic-web-A', query, limit=50)
        source = {r['id']: r for r in self.rows if r['sectionId'] == 'synthetic-web-A'}
        self.assertTrue(found)
        distances = []
        for item in found:
            self.assertIn(item['text'], source[item['review_id']]['text'])
            vector = self.model.vector(item['text'])
            cosine = sum(a*b for a,b in zip(query, vector)) / math.sqrt(sum(a*a for a in query)*sum(a*a for a in vector))
            self.assertAlmostEqual(1-item['distance'], cosine, places=5)
            distances.append(item['distance'])
        self.assertEqual(distances, sorted(distances))
        self.assertEqual(self.vector_store.search(key, 'other-section', query), [])
        with self.store.connection() as db:
            self.assertTrue(all(r[0] == 1536 for r in db.execute('SELECT length(embedding) FROM review_sentence_vectors')))

    def test_new_store_reuses_persistent_vectors_without_encoding(self):
        key, _, count = self.index()
        reopened = ReviewVectorStore(Store(self.path))
        with patch.object(self.model, 'encode', side_effect=AssertionError('must reuse vectors')):
            other, cached, stored = reopened.ensure_index('prepared', self.meta['analysisId'], self.rows, self.analysis, self.model)
        self.assertEqual((other, cached, stored), (key, True, count))

    def test_model_revision_change_cannot_silently_reuse_index(self):
        self.index()
        other = FakeEmbedder()
        other.model_revision = 'new-fake-model'
        with self.assertRaises(VectorSearchUnavailable):
            self.vector_store.ensure_index('prepared', self.meta['analysisId'], self.rows, self.analysis, other)

    def test_same_section_id_in_another_analysis_never_leaks(self):
        first, _, _ = self.index()
        _, document = documents()
        document['reviews'][0]['text'] += ' 다른 분석 전용 비공개 표식입니다.'
        meta = self.prepared.import_reviews(json.dumps(document), embedder=self.model)
        analysis = self.prepared.analysis(meta['analysisId'], meta['catalogFingerprint'])
        rows = self.vector_store.source_rows('prepared', meta['analysisId'], self.current)
        second, _, _ = self.vector_store.ensure_index('prepared', meta['analysisId'], rows, analysis, self.model)
        self.assertNotEqual(first, second)
        old = self.vector_store.search(first, 'synthetic-web-A', self.model.vector('과제가 적어요'), limit=50)
        self.assertNotIn('비공개 표식', json.dumps(old, ensure_ascii=False))

    def test_rules_only_demo_does_not_claim_vector_search_or_load_model(self):
        with (patch.dict(os.environ, {'SSU_DATABASE_PATH': str(self.path), 'SSU_SYNTHETIC_REVIEW_DEMO': '0', 'SSU_ENABLE_USAINT': '0'}),
              patch('backend.app.main.get_embedder', side_effect=AssertionError('rules mode must not load model')),
              patch('backend.app.main.evidence_gate', LoginGate(limit=100)), TestClient(app) as client):
            client.post('/api/auth/demo', json={})
            headers = {'X-SSU-CSRF': client.get('/api/auth/me').json()['csrf']}
            request = {'courseIds': ['data-structures'], 'goalCredits': 3,
                       'preferences': {'targets': {'assignment': {'value': .15}}}}
            answer = client.post('/api/journey/recommend', json=request).json()
            response = client.post('/api/journey/evidence', headers=headers, json={
                'request': request, 'sectionId': answer['plans'][0]['sections'][0]['id'],
                'dataVersion': answer['meta']['dataVersion'],
                'reviewVersion': answer['meta']['reviewAnalysis']['fingerprint']})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['status'], 'ready')
            self.assertEqual(response.json()['meta']['engine'], 'analysis-source-quotes')
            self.assertTrue(response.json()['groups'][0]['items'])

    def test_parent_deletion_cascades_without_loading_extension(self):
        self.index()
        with self.store.connection(write=True) as db:
            db.execute('DELETE FROM prepared_analyses WHERE id=?', (self.meta['analysisId'],))
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM review_sentence_vectors').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM review_vector_sets').fetchone()[0], 0)

    def test_evidence_is_quote_not_generated_and_different_is_not_support(self):
        answer = self.vector_store.evidence('prepared', self.meta['analysisId'], self.current, self.analysis,
            {'id': 'synthetic-web-B'}, {'assignment': {'value': .15, 'weight': 3}}, self.model)
        group = answer['groups'][0]
        self.assertTrue(group['items'])
        self.assertTrue(all(i['relation'] != 'aligned' for i in group['items']))
        self.assertTrue(answer['meta']['synthetic'])
        self.assertEqual(answer['meta']['search'], 'exact-cosine')
        other = self.vector_store.evidence('prepared', self.meta['analysisId'], self.current, self.analysis,
            {'id': 'synthetic-web-C'}, {'assignment': {'value': .15, 'weight': 3}}, self.model)
        self.assertEqual(other['groups'][0]['status'], 'mixed')
        self.assertIsNone(other['groups'][0]['actual'])

    def test_missing_topic_and_any_do_not_manufacture_evidence(self):
        answer = self.vector_store.evidence('prepared', self.meta['analysisId'], self.current, self.analysis,
            {'id': 'synthetic-web-D'}, {'assignment': {'value': .15}, 'exam': {'value': None}}, self.model)
        self.assertEqual(len(answer['groups']), 1)
        self.assertEqual(answer['groups'][0]['items'], [])
        self.assertIsNone(answer['groups'][0]['actual'])
        originals = {row['id']: row['text'] for row in self.rows if row['sectionId'] == 'synthetic-web-D'}
        self.assertTrue(answer['referenceItems'])
        self.assertTrue(all(item['quote'] in originals[item['reviewId']] for item in answer['referenceItems']))

    def test_reranking_is_scoped_and_cannot_change_profiles_or_polarity(self):
        before = deepcopy(self.analysis)
        received = []
        def reverse(query, rows):
            received.extend(rows)
            return [dict(row, rerankScore=float(i)) for i, row in enumerate(reversed(rows))], {'status': 'applied'}
        with patch('backend.app.review_vectors.rerank_candidates', side_effect=reverse):
            answer = self.vector_store.evidence('prepared', self.meta['analysisId'], self.current,
                self.analysis, {'id': 'synthetic-web-B'}, {'assignment': {'value': .15}}, self.model)
        self.assertEqual(self.analysis, before)
        sources = {row['id']: row for row in self.rows if row['sectionId'] == 'synthetic-web-B'}
        self.assertTrue(received)
        self.assertTrue(all(row['review_id'] in sources for row in received))
        self.assertTrue(all(row['text'] in sources[row['review_id']]['text'] for row in received))
        self.assertTrue(all(item['relation'] != 'aligned' for item in answer['groups'][0]['items']))
        self.assertEqual(answer['groups'][0]['reranker']['status'], 'applied')

    def test_reranker_fallback_does_not_disable_evidence(self):
        with patch('backend.app.review_vectors.rerank_candidates',
                   side_effect=lambda q, rows: (rows, {'status': 'fallback', 'reason': 'not_prepared'})):
            answer = self.vector_store.evidence('prepared', self.meta['analysisId'], self.current,
                self.analysis, {'id': 'synthetic-web-A'}, {'assignment': {'value': .15}}, self.model)
        self.assertTrue(answer['groups'][0]['items'])
        self.assertEqual(answer['groups'][0]['reranker']['status'], 'fallback')

    def test_recommendation_never_calls_evidence_reranker(self):
        with (self.client_scope(), patch('backend.app.prepared_data.get_embedder', return_value=self.model),
              patch('backend.app.main.synthetic_review_context', side_effect=lambda store: context(store, embedder=self.model)),
              patch('backend.app.review_vectors.rerank_candidates', side_effect=AssertionError('explanation only')),
              TestClient(app) as client):
            client.post('/api/auth/demo', json={})
            self.assertEqual(client.post('/api/journey/recommend', json=scenarios()[0]['request']).status_code, 200)

    def test_private_batch_ownership_is_checked(self):
        _, user_id = self.store.create_session()
        other = {'id': self.store.create_session()[1]}
        user = {'id': user_id}
        sample = self.store.catalog()
        from backend.app.reviews import analyze_reviews
        section = sample[0]['sections'][0]['id']
        rows = [{'id': 'private-test', 'sectionId': section, 'text': '과제가 적어요.'}]
        analysis = analyze_reviews(rows, sample, source='user-provided-unverified')
        saved = self.store.save_batch(rows, analysis, owner_id=user['id'])
        with self.assertRaises(ValueError): self.vector_store.source_rows('batch', saved['meta']['batchId'], other)
        self.assertEqual(len(self.vector_store.source_rows('batch', saved['meta']['batchId'], user)), 1)

    def client_scope(self):
        return patch.dict(os.environ, {'SSU_DATABASE_PATH': str(self.path), 'SSU_SYNTHETIC_REVIEW_DEMO': '1', 'SSU_ENABLE_USAINT': '0'})

    def evidence_body(self):
        return {'request': scenarios()[0]['request'], 'sectionId': 'synthetic-web-A',
                'dataVersion': self.meta['catalogFingerprint'], 'reviewVersion': self.meta['analysisId']}

    def test_api_auth_csrf_versions_and_no_review_leak_in_plans(self):
        with (self.client_scope(), patch('backend.app.prepared_data.get_embedder', return_value=self.model),
              patch('backend.app.main.synthetic_review_context', side_effect=lambda store: context(store, embedder=self.model)),
              patch('backend.app.main.get_embedder', return_value=self.model),
              patch('backend.app.main.evidence_gate', LoginGate(limit=100)), TestClient(app) as client):
            body = self.evidence_body()
            self.assertEqual(client.post('/api/journey/evidence', json=body).status_code, 401)
            client.post('/api/auth/demo', json={})
            self.assertEqual(client.post('/api/journey/evidence', json=body).status_code, 403)
            headers = {'X-SSU-CSRF': client.get('/api/auth/me').json()['csrf']}
            for field in ('dataVersion', 'reviewVersion'):
                response = client.post('/api/journey/evidence', json={**body, field: 'f'*64}, headers=headers)
                self.assertEqual(response.status_code, 409)
                self.assertNotIn('과제가 적', response.text)
            bad = client.post('/api/journey/evidence', json={**body, 'policyVersion': 'f'*64}, headers=headers)
            self.assertEqual(bad.status_code, 409)
            bad = client.post('/api/journey/evidence', json={**body, 'analysisId': 'PRIVATE_TEST_VALUE'}, headers=headers)
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn('PRIVATE_TEST_VALUE', bad.text)
            self.assertEqual(client.post('/api/journey/evidence', json={**body, 'sectionId': 'unrelated'}, headers=headers).status_code, 404)
            answer = client.post('/api/journey/evidence', json=body, headers=headers)
            self.assertEqual(answer.status_code, 200, answer.text)
            quote = answer.json()['groups'][0]['items'][0]['quote']
            self.assertTrue(quote)
            self.assertEqual(answer.headers['cache-control'], 'no-store')
            with patch('backend.app.main.get_embedder', side_effect=AssertionError('stored evidence must not load the model')):
                direct = client.post('/api/journey/evidence', json={**body, 'evidenceSource': 'stored'}, headers=headers)
            self.assertEqual(direct.status_code, 200, direct.text)
            explanation = direct.json()
            self.assertEqual(explanation['meta']['engine'], 'stored-analysis-quotes')
            self.assertTrue(explanation['groups'][0]['items'])
            self.assertTrue(all(e['quote'] in next(r['text'] for r in self.rows if r['id'] == e['reviewId'])
                                for e in explanation['groups'][0]['items']))
            recommendation = client.post('/api/journey/recommend', json=body['request'])
            self.assertEqual(recommendation.status_code, 200)
            self.assertNotIn(quote, recommendation.text)
            cross = client.post('/api/journey/evidence', json=body, headers={**headers, 'Origin': 'https://evil.example'})
            self.assertEqual(cross.status_code, 403)

    def test_empty_targets_and_missing_extension_leave_recommendation_usable(self):
        with (self.client_scope(), patch('backend.app.prepared_data.get_embedder', return_value=self.model),
              patch('backend.app.main.synthetic_review_context', side_effect=lambda store: context(store, embedder=self.model)),
              patch('backend.app.main.get_embedder', return_value=self.model),
              patch('backend.app.main.evidence_gate', LoginGate(limit=100)), TestClient(app) as client):
            client.post('/api/auth/demo', json={})
            headers = {'X-SSU-CSRF': client.get('/api/auth/me').json()['csrf']}
            body = self.evidence_body()
            empty = deepcopy(body)
            empty['request']['preferences']['targets'] = {'assignment': {'value': None}}
            self.assertEqual(client.post('/api/journey/evidence', json=empty, headers=headers).json()['status'], 'empty')
            with patch.dict('sys.modules', {'sqlite_vec': None}):
                response = client.post('/api/journey/evidence', json=body, headers=headers)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()['detail']['code'], 'vector_search_unavailable')
            self.assertEqual(client.post('/api/journey/recommend', json=body['request']).status_code, 200)


@unittest.skipUnless(HAS_VEC and os.environ.get('SSU_RUN_MODEL_TESTS') == '1', 'real MiniLM + sqlite-vec opt-in')
class RealReviewVectorTests(unittest.TestCase):
    def test_real_model_sentence_storage_retrieval_and_restart_cache(self):
        from backend.app.review_embeddings import get_embedder
        from backend.app.synthetic_review_demo import context
        (ROOT / 'artifacts').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'artifacts') as folder:
            store = Store(Path(folder) / 'synthetic-review-vector-real.sqlite3')
            model = get_embedder()
            ctx = context(store, embedder=model)
            meta = ctx['meta']['reviewAnalysis']
            analysis = PreparedStore(store).analysis(meta['analysisId'], meta['catalogFingerprint'])
            vectors = ReviewVectorStore(store)
            current = {'id': 'authored-fixture-only'}
            targets = {'assignment': {'value': .15, 'weight': 3}}
            answer = vectors.evidence('prepared', meta['analysisId'], current, analysis,
                {'id': 'synthetic-web-A'}, targets, model)
            self.assertTrue(answer['groups'][0]['items'])
            self.assertTrue(any(i['relation'] == 'aligned' for i in answer['groups'][0]['items']))
            self.assertFalse(answer['meta']['indexCached'])
            rows = vectors.source_rows('prepared', meta['analysisId'], current)
            with patch.object(model, 'encode', side_effect=AssertionError('persistent cache must skip sentence encoding')):
                _, cached, count = ReviewVectorStore(Store(store.path)).ensure_index(
                    'prepared', meta['analysisId'], rows, analysis, model)
            self.assertTrue(cached)
            self.assertGreater(count, 15)
