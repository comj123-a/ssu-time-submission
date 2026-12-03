"""Isolated authored data only. CPU integration tests opt in; never login to a school."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.main import app, database
from backend.app.storage import Store
from backend.app.synthetic_review_demo import ROOT, context, documents, scenarios, validate_database
from backend.app.prepared_data import PreparedStore
from backend.app.review_audit import review_version
from backend.app.reviews import rule_votes


class FakeEmbedder:
    model_name = 'mock-only-model'
    model_revision = 'mock-only-v1'
    def encode(self, texts):
        return [[.1, .2, .3] for _ in texts]
    def vote(self, text, feature):
        return []


class SyntheticReviewDemoTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'artifacts').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'artifacts')
        self.path = Path(self.temp.name) / 'synthetic-review-test.sqlite3'
        self.store = Store(self.path)
    def tearDown(self):
        self.temp.cleanup()

    def test_authored_fixture_is_exactly_mapped_without_injected_features(self):
        catalog, reviews = documents()
        self.assertEqual(catalog.provenance.kind, 'synthetic')
        self.assertTrue(all('features' not in s.model_dump() for c in catalog.courses for s in c.sections))
        self.assertEqual(len(reviews['reviews']), 15)
        self.assertEqual(len({r['id'] for r in reviews['reviews']}), 15)
        prepared = PreparedStore(self.store)
        prepared.import_catalog(catalog.model_dump_json())
        meta = prepared.import_reviews(json.dumps(reviews), analyzer='rules')
        self.assertEqual(meta['reviewCount'], 15)
        a = prepared.analysis(meta['analysisId'], meta['catalogFingerprint'])
        self.assertEqual(a['profiles']['synthetic-web-A']['features']['assignment'], .1)
        self.assertEqual(a['profiles']['synthetic-web-B']['features']['assignment'], .9)
        self.assertEqual(a['profiles']['synthetic-web-C']['featureProfiles']['assignment']['status'], 'mixed')
        self.assertIsNone(a['profiles']['synthetic-web-C']['features']['assignment'])
        self.assertIsNone(a['profiles']['synthetic-web-D']['features']['assignment'])
        probe = next(r['text'] for r in reviews['reviews'] if r['id'] == 'syn-a-3')
        self.assertEqual([v['value'] for v in rule_votes(probe, 'assignment')[0]], [.1])

    def test_context_is_synthetic_and_reopened_database_reuses_analysis(self):
        model = FakeEmbedder()
        first = context(self.store, embedder=model)
        with patch.object(model, 'encode', side_effect=AssertionError('no cache recomputation')):
            second = context(Store(self.path), embedder=model)
        self.assertEqual(first['meta']['analysisId'], second['meta']['analysisId'])
        self.assertTrue(second['meta']['reviewAnalysis']['cached'])
        self.assertTrue(second['meta']['sample'])
        self.assertFalse(second['meta']['academicConnected'])
        self.assertFalse(second['meta']['sourceVerified'])
        self.assertFalse(second['meta']['eligibilityVerifiedBySchool'])

    def test_default_or_private_database_refused_before_fixture_writes(self):
        for path in (ROOT / 'data/private/ssu-time.sqlite3', ROOT / 'artifacts/ordinary.sqlite3'):
            with self.assertRaises(ValueError): validate_database(path)
        env = {'SSU_SYNTHETIC_REVIEW_DEMO': '1', 'SSU_DATABASE_PATH': str(ROOT / 'data/private/ssu-time.sqlite3')}
        with patch.dict(os.environ, env), patch('backend.app.main.database') as factory, TestClient(app) as client:
            response = client.get('/api/health')
            self.assertEqual(response.status_code, 503)
            factory.assert_not_called()

    def test_school_identity_or_non_synthetic_dataset_cannot_share_demo_database(self):
        self.store.create_session('usaint', {'name': 'FAKE ONLY'})
        with self.assertRaises(ValueError): context(self.store, embedder=FakeEmbedder())
        with self.store.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='prepared_reviews'").fetchone())

    def test_mixed_sources_rejected_and_expected_cases_do_not_mutate_fixture(self):
        catalog, reviews = documents()
        prepared = PreparedStore(self.store)
        prepared.import_catalog(catalog.model_dump_json())
        reviews['provenance']['kind'] = 'authorized-provided'
        with self.assertRaises(ValueError): prepared.import_reviews(json.dumps(reviews), analyzer='rules')
        first = scenarios()
        copy = deepcopy(first)
        first[0]['request']['preferences']['targets']['assignment']['value'] = .9
        self.assertEqual(scenarios(), copy)

    def test_non_synthetic_preparation_database_refused(self):
        catalog, _ = documents()
        other = catalog.model_dump(mode='json')
        other['provenance']['kind'] = 'authorized-provided'
        # Deliberately fake provenance to exercise rejection, not actual school data.
        PreparedStore(self.store).import_catalog(json.dumps(other))
        with self.assertRaises(ValueError): context(self.store, embedder=FakeEmbedder())

    def test_demo_route_forbids_school_login_even_if_school_flag_is_on(self):
        with (patch.dict(os.environ, {'SSU_SYNTHETIC_REVIEW_DEMO': '1', 'SSU_ENABLE_USAINT': '1'}),
              patch('backend.app.main.fetch_academic') as native, TestClient(app) as client):
            response = client.post('/api/auth/usaint', json={'studentId': '20260001', 'password': 'FAKE_ONLY'})
            self.assertEqual(response.status_code, 403)
            native.assert_not_called()
            self.assertNotIn('FAKE_ONLY', response.text)

    def test_team_recording_lifecycle_uses_authored_reviews_without_models(self):
        variables = {
            'SSU_DATABASE_PATH': str(self.path),
            'SSU_ENABLE_USAINT': '0',
            'SSU_PRIVATE_REVIEW_PILOT': '0',
            'SSU_SYNTHETIC_REVIEW_DEMO': '1',
            'SSU_SYNTHETIC_REVIEW_FIXTURE': 'recording',
            'SSU_JOURNEY_SOLVER': 'legacy',
        }
        with (patch.dict(os.environ, variables),
              patch('backend.app.prepared_data.get_embedder', side_effect=AssertionError('model not needed')),
              TestClient(app) as client):
            self.assertEqual(client.post('/api/auth/demo', json={}).status_code, 200)
            headers = {'X-SSU-CSRF': client.get('/api/auth/me').json()['csrf']}
            bootstrap = client.get('/api/journey/bootstrap').json()
            self.assertEqual(bootstrap['student']['maxCredits'], 20)
            self.assertEqual(bootstrap['analyzer'], 'rules')
            direct = [f'recording-{name}' for name in ('algorithms','ml','web','networks','os','cities')]
            request = {'courseIds': direct, 'goalCredits': 20, 'analyzer': 'rules',
                       'general': {'autoAdd': True}, 'preferences': {'priority': 'taste',
                       'targets': {'exam': {'value': .15, 'weight': 3}}}}
            response = client.post('/api/journey/recommend', json=request)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            plan = result['plans'][0]
            self.assertEqual(result['meta']['requiredCredits'], 17)
            self.assertEqual(plan['credits'], 20)
            self.assertEqual(plan['addedCourseIds'], ['recording-art'])
            self.assertIn('recording-algorithms-01', [s['id'] for s in plan['sections']])
            versions = {key: result['meta'][key] for key in ('dataVersion','policyVersion')}
            versions['reviewVersion'] = review_version(result['meta']['reviewAnalysis'])
            response = client.post('/api/journey/evidence', headers=headers, json={
                **versions, 'request': request, 'sectionId': 'recording-algorithms-01'})
            self.assertEqual(response.status_code, 200, response.text)
            evidence = response.json()
            self.assertTrue(evidence['meta']['synthetic'])
            self.assertTrue(evidence['groups'][0]['items'])
            versions['analysisId'] = result['meta']['analysisId']
            response = client.post('/api/journey/plans', headers=headers, json={
                **versions, 'request': request, 'planId': plan['id'],
                'requestId': '1' * 32, 'name': '촬영 예제'})
            self.assertEqual(response.status_code, 200, response.text)
            versions.pop('analysisId')
            response = client.post('/api/journey/compare-taste', headers=headers, json={
                **versions, 'request': request, 'planId': plan['id'],
                'feature': 'exam', 'value': .5, 'important': True})
            self.assertEqual(response.status_code, 200, response.text)
            compare = response.json()
            self.assertTrue(compare['sameConditions'])
            new = compare['result']['plans'][0]
            self.assertEqual(new['credits'], 20)
            self.assertEqual(new['addedCourseIds'], ['recording-culture'])
            algorithm_before = next(s for s in plan['sections'] if s['courseId'] == 'recording-algorithms')
            algorithm_after = next(s for s in new['sections'] if s['courseId'] == 'recording-algorithms')
            self.assertEqual(algorithm_after['id'], 'recording-algorithms-02')
            self.assertNotEqual(algorithm_before['meetings'], algorithm_after['meetings'])
            self.assertGreater(new['metrics']['observedFit'], compare['beforeReevaluated']['metrics']['observedFit'])

            with_friday_off = {**request, 'preferences': {**request['preferences'], 'hardFreeDays': [4]}}
            response = client.post('/api/journey/recommend', json=with_friday_off)
            self.assertEqual(response.status_code, 200, response.text)
            friday_free = response.json()['plans'][0]
            self.assertEqual(friday_free['credits'], 20)
            self.assertEqual(friday_free['addedCourseIds'], ['recording-culture'])
            self.assertIn(4, friday_free['metrics']['freeDays'])


@unittest.skipUnless(os.environ.get('SSU_RUN_MODEL_TESTS') == '1', 'real CPU MiniLM opt-in')
class SyntheticReviewRealCpuTests(unittest.TestCase):
    def test_real_cpu_storage_needs_tradeoffs_and_api_save(self):
        from scripts.check_synthetic_reviews import check
        (ROOT / 'artifacts').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'artifacts') as folder:
            path = Path(folder) / 'synthetic-review-cpu.sqlite3'
            with patch('scripts.check_synthetic_reviews.DEMO_DATABASE', path):
                report = check()
        self.assertTrue(report['ok'])
        self.assertEqual(report['checks'], 14)
        self.assertFalse(report['realReviewAccuracyMeasured'])


if __name__ == '__main__': unittest.main()
