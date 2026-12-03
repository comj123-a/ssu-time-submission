"""No private data/network; model smoke is separately opt-in."""
from collections import OrderedDict
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from threading import Lock
import unittest
from unittest.mock import Mock, patch

from backend.app import review_reranker as rr
from scripts.benchmark_reranker import metrics


class Scores(list):
    def reshape(self, *_):
        return self


def fake_local():
    instance = rr.LocalReranker.__new__(rr.LocalReranker)
    instance.revision = 'test-model-revision'
    instance.directory = str(rr.model_directory().resolve())
    instance.lock, instance.cache = Lock(), OrderedDict()
    instance.model = Mock()
    instance.model.tokenizer.return_value = {'input_ids': [[1, 2], [1, 2]]}
    instance.model.predict.return_value = Scores([.3, .9])
    return instance


class RerankerTests(unittest.TestCase):
    def setUp(self):
        self.mode = patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'auto'})
        self.mode.start()
        self.addCleanup(self.mode.stop)
        self.rows = [{'review_id': 'first', 'text': '과제가 적어요.', 'distance': .1},
                     {'review_id': 'second', 'text': '과제가 많아요.', 'distance': .2}]

    def test_disabled_does_not_load_or_download(self):
        with patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'off'}), patch.object(rr, 'get_reranker') as get:
            rows, meta = rr.rerank_candidates('과제가 적어요', self.rows)
        self.assertEqual(rows, self.rows)
        self.assertEqual(meta['status'], 'disabled')
        get.assert_not_called()

    def test_missing_or_bad_mode_falls_back_without_paths_or_text(self):
        with patch.object(rr, 'get_reranker', side_effect=rr.RerankerUnavailable('not_prepared')):
            rows, meta = rr.rerank_candidates('과제가 적어요', self.rows)
        self.assertEqual(rows, self.rows)
        self.assertEqual(meta['reason'], 'not_prepared')
        with patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'client-model-path'}):
            _, meta = rr.rerank_candidates('과제가 적어요', self.rows)
        self.assertEqual(meta['reason'], 'invalid_configuration')
        self.assertNotIn('client-model-path', json.dumps(meta))

    def test_scores_order_candidates_only_and_do_not_mutate_originals(self):
        old = deepcopy(self.rows)
        model = fake_local()
        with patch.object(rr, 'get_reranker', return_value=model):
            rows, meta = rr.rerank_candidates('과제가 적어요', self.rows)
        self.assertEqual([row['review_id'] for row in rows], ['second', 'first'])
        self.assertEqual(rows[0]['text'], old[1]['text'])
        self.assertEqual(rows[0]['distance'], .2)
        self.assertEqual(self.rows, old)
        self.assertEqual(meta['status'], 'applied')
        self.assertNotIn('probability', meta)

    def test_equal_scores_preserve_cosine_and_source_tiebreak(self):
        model = fake_local()
        model.model.predict.return_value = Scores([5., 5.])
        with patch.object(rr, 'get_reranker', return_value=model):
            rows, _ = rr.rerank_candidates('query', self.rows)
        self.assertEqual([r['review_id'] for r in rows], ['first', 'second'])

    def test_nan_count_and_bool_scores_never_partially_apply(self):
        for scores in ([float('nan'), .2], [.3], [True, .8]):
            model = Mock(revision='test')
            model.score.return_value = (scores, False)
            with patch.object(rr, 'get_reranker', return_value=model):
                rows, meta = rr.rerank_candidates('query', self.rows)
            self.assertEqual(rows, self.rows)
            self.assertEqual(meta['status'], 'fallback')

    def test_token_limit_never_truncates_away_final_negation(self):
        model = fake_local()
        model.model.tokenizer.return_value = {'input_ids': [list(range(513)), [1, 2]]}
        with patch.object(rr, 'get_reranker', return_value=model):
            rows, meta = rr.rerank_candidates('query', self.rows)
        self.assertEqual(rows, self.rows)
        self.assertEqual(meta['reason'], 'input_limit')
        model.model.predict.assert_not_called()

    def test_cpu_errors_are_sanitized(self):
        model = fake_local()
        model.model.predict.side_effect = RuntimeError('PRIVATE REVIEW /secret/model/path')
        with patch.object(rr, 'get_reranker', return_value=model):
            rows, meta = rr.rerank_candidates('query', self.rows)
        self.assertEqual(rows, self.rows)
        self.assertEqual(meta['reason'], 'inference_failed')
        self.assertNotIn('PRIVATE', json.dumps(meta))

    def test_score_cache_digest_only_bounded_and_clearable(self):
        model = fake_local()
        documents = [row['text'] for row in self.rows]
        first, cached = model.score('private query', documents)
        self.assertFalse(cached)
        self.assertEqual(model.score('private query', documents), (first, True))
        model.model.predict.assert_called_once()
        for i in range(140):
            model.score(f'private query {i}', documents)
        self.assertEqual(len(model.cache), 128)
        for key, value in model.cache.items():
            self.assertRegex(key, r'^[a-f0-9]{64}$')
            self.assertTrue(all(type(v) is float for v in value))
        model.clear()
        self.assertFalse(model.cache)

    def test_cache_does_not_reuse_changed_documents_queries_or_model_revision(self):
        model = fake_local()
        docs = ['private one', 'private two']
        for query, documents, revision in [('q', docs, '1'), ('q2', docs, '1'),
            ('q', ['changed', 'private two'], '1'), ('q', docs, '2')]:
            model.revision = revision
            self.assertFalse(model.score(query, documents)[1])
        self.assertEqual(model.model.predict.call_count, 4)

    def test_empty_and_overlarge_candidate_sets_do_not_load(self):
        with patch.object(rr, 'get_reranker') as get:
            self.assertEqual(rr.rerank_candidates('q', [])[1]['status'], 'empty')
            self.assertEqual(rr.rerank_candidates('q', self.rows * 7)[1]['reason'], 'input_limit')
        get.assert_not_called()

    def test_bad_manifest_and_missing_safe_weights_are_not_ready(self):
        parent = Path(__file__).resolve().parents[1] / 'artifacts'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as folder, patch.dict(os.environ, {'SSU_RERANKER_MODEL_PATH': folder}):
            path = Path(folder)
            self.assertFalse(rr.reranker_status()['ready'])
            (path/'model-fingerprint.json').write_text('[]', encoding='utf-8')
            self.assertIsNone(rr.manifest())
            valid = {'model': rr.MODEL_NAME, 'sha256': 'a'*64, 'upstreamRevision': 'b'*40}
            (path/'model-fingerprint.json').write_text(json.dumps(valid))
            (path/'pytorch_model.bin').touch()
            self.assertFalse(rr.reranker_status()['ready'])

    def test_loaded_model_configuration_change_requires_restart(self):
        model = fake_local()
        with (patch.object(rr, '_instance', model),
              patch.object(rr, 'reranker_status', return_value={'ready': True, 'revision': 'changed'})):
            with self.assertRaisesRegex(rr.RerankerUnavailable, 'restart_required'):
                rr.get_reranker()

    def test_load_failure_not_retried_for_each_feature(self):
        with (patch.object(rr, '_instance', None), patch.object(rr, '_failed', None),
              patch.object(rr, 'reranker_status', return_value={'ready': True, 'revision': 'test'}),
              patch.object(rr, 'LocalReranker', side_effect=rr.RerankerUnavailable('load_failed')) as load):
            for _ in range(3):
                with self.assertRaises(rr.RerankerUnavailable):
                    rr.get_reranker()
            load.assert_called_once()

    def test_metrics_treat_opposite_opinions_as_relevant_not_agreement(self):
        values = metrics([{'review_id': key} for key in ['low', 'high', 'uncertain']],
                         {'low': 2, 'high': 2, 'uncertain': 1, 'unrelated': 0})
        self.assertEqual(values['ndcgAt3'], 1)
        self.assertEqual(values['mrrAt3'], 1)
        self.assertEqual(values['directEvidenceAt3'], 2/3)


@unittest.skipUnless(os.environ.get('SSU_RUN_RERANKER_TESTS') == '1', 'optional real CPU reranker opt-in')
class RealRerankerTests(unittest.TestCase):
    def test_real_api_seven_features_scoped_cache_and_plan_invariance(self):
        from fastapi.testclient import TestClient
        from backend.app.main import app, database
        from backend.app.prepared_data import PreparedStore
        from backend.app.review_embeddings import get_embedder
        from backend.app.storage import Store
        from backend.app.sample_reviews import PHRASES
        from backend.app.synthetic_review_demo import context, documents
        parent = Path(__file__).resolve().parents[1] / 'artifacts'
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as folder:
            path = Path(folder) / 'synthetic-review-reranker.sqlite3'
            env = {'SSU_DATABASE_PATH': str(path), 'SSU_ENABLE_USAINT': '0',
                   'SSU_SYNTHETIC_REVIEW_DEMO': '1', 'SSU_SYNTHETIC_REVIEW_FIXTURE': 'baseline'}
            model = get_embedder()
            store = Store(path)
            ctx = context(store, embedder=model)
            metadata = ctx['meta']['reviewAnalysis']
            source = {r['id']: r for r in documents()[1]['reviews'] if r['sectionId'] == 'synthetic-web-B'}
            request = {'courseIds': ['synthetic-web'], 'goalCredits': 3, 'analyzer': 'sbert-hybrid',
                'pins': {'synthetic-web': 'synthetic-web-B'}, 'general': {'autoAdd': False},
                'preferences': {'targets': {feature: {'value': .15} for feature in PHRASES}}}
            body = {'request': request, 'sectionId': 'synthetic-web-B',
                    'dataVersion': metadata['catalogFingerprint'], 'reviewVersion': metadata['analysisId']}
            before = PreparedStore(store).analysis(metadata['analysisId'], metadata['catalogFingerprint'])
            database.cache_clear()
            try:
                with patch.dict(os.environ, env), TestClient(app) as client:
                    client.post('/api/auth/demo', json={})
                    headers = {'X-SSU-CSRF': client.get('/api/auth/me').json()['csrf']}
                    with patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'off'}):
                        plans_before = client.post('/api/journey/recommend', json=request).json()['plans']
                        baseline = client.post('/api/journey/evidence', json=body, headers=headers)
                        self.assertEqual(baseline.status_code, 200, baseline.text)
                        self.assertTrue(all(g['reranker']['status'] == 'disabled' for g in baseline.json()['groups']))
                    with patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'auto'}):
                        response = client.post('/api/journey/evidence', json=body, headers=headers)
                        self.assertEqual(response.status_code, 200, response.text)
                        groups = response.json()['groups']
                        self.assertEqual(len(groups), 7)
                        self.assertTrue(all(g['reranker']['status'] == 'applied' for g in groups))
                        self.assertTrue(all(g['reranker']['candidateCount'] <= 12 for g in groups))
                        items = [item for group in groups for item in group['items']]
                        self.assertTrue(items)
                        self.assertTrue(all(item['reviewId'] in source and
                            item['quote'] in source[item['reviewId']]['text'] for item in items))
                        assignment = next(g for g in groups if g['feature'] == 'assignment')
                        self.assertTrue(assignment['items'])
                        self.assertTrue(all(i['relation'] != 'aligned' for i in assignment['items']))
                        repeat = client.post('/api/journey/evidence', json=body, headers=headers).json()
                        self.assertTrue(all(g['reranker']['cached'] for g in repeat['groups']))
                        self.assertEqual(plans_before, client.post('/api/journey/recommend', json=request).json()['plans'])
                        self.assertTrue(rr.get_reranker().cache)
                        self.assertEqual(client.post('/api/auth/logout', json={}, headers=headers).status_code, 200)
                        self.assertFalse(rr.get_reranker().cache)
                self.assertEqual(before, PreparedStore(store).analysis(metadata['analysisId'], metadata['catalogFingerprint']))
            finally:
                database.cache_clear()

    def test_real_cpu_model_cache_finite_and_local(self):
        with patch.dict(os.environ, {'SSU_REVIEW_RERANKER': 'auto'}):
            model = rr.get_reranker()
            scores, _ = model.score('과제가 적은 수업인가요?', ['과제가 한 번뿐이에요.', '강의실이 넓어요.'])
            self.assertEqual(len(scores), 2)
            self.assertTrue(all(type(score) is float for score in scores))
            self.assertTrue(model.score('과제가 적은 수업인가요?', ['과제가 한 번뿐이에요.', '강의실이 넓어요.'])[1])
            rr.clear_reranker_cache()
            self.assertFalse(model.cache)
