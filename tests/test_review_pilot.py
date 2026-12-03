"""Fictional private-pilot records only. No real review texts or school connections."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.main import app, database, session_cookie
from backend.app.review_pilot import ReviewPilotStore, parse_document, validate_database, SOURCE
from backend.app.storage import Store, COOKIE

ROOT = Path(__file__).resolve().parents[1]


def document():
    return {'schemaVersion':'ssu-private-review-pilot-v1','scope':'private-local-evaluation',
        'courseName':'가상 검수 과목','professors':['가상 검수 교수'],
        'professorAttribution':'user-specified-unverified','referenceTerm':{'year':2026,'semester':'2'},
        'storageConsent':True,'rightsConfirmed':False,'transcriptionVerifiedByUser':False,
        'reviews':[{'id':'r1','text':'가상 문장입니다. 시험은 어려워요.',
                    'term':{'year':2025,'semester':'1'},'sourceImages':['fake-image']},
                   {'id':'r2','text':'가상 검증 내용입니다. 과제가 적어요.',
                    'term':{'year':2026,'semester':'2'},'sourceImages':['fake-image']}]}


class FakeModel:
    model_name = 'fictional-pilot-model'
    model_revision = 'fictional-pilot-revision'
    def vote(self,*_): return []
    def encode(self,texts): return [[1.0]+[0.0]*383 for _ in texts]
    def vector(self,text): return self.encode([text])[0]


class PrivateReviewPilotTests(unittest.TestCase):
    def setUp(self):
        (ROOT/'artifacts').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT/'artifacts')
        self.path = Path(self.temp.name)/'review-pilot-fictional.sqlite3'
        self.store = Store(self.path)
        self.pilot = ReviewPilotStore(self.store)
        self.model = FakeModel()
        self.raw = json.dumps(document())

    def tearDown(self):
        database.cache_clear()
        self.temp.cleanup()

    def test_original_terms_are_preserved_but_all_terms_are_analyzed_together(self):
        meta = self.pilot.prepare(self.raw,embedder=self.model)
        self.assertEqual(meta['reviewCount'],2)
        self.assertEqual(meta['originalTerms'],{'2025-1':1,'2026-2':1})
        self.assertFalse(meta['rightsConfirmed']); self.assertFalse(meta['sourceVerified'])
        self.assertFalse(meta['realOfferingVerified'])
        with patch.object(self.model,'encode',side_effect=AssertionError('cache re-encoded')):
            self.assertTrue(self.pilot.prepare(self.raw,embedder=self.model)['cached'])
        reopened = ReviewPilotStore(Store(self.path)).summary()
        self.assertEqual(reopened['datasetId'],meta['datasetId'])

    def test_private_rights_state_and_identity_are_not_silently_upgraded(self):
        for key, value in (('rightsConfirmed',True),('storageConsent',False),('professorAttribution','verified')):
            data = document(); data[key] = value
            with self.subTest(key=key),self.assertRaises(ValueError): parse_document(json.dumps(data))
        data = document(); data['reviews'][0]['authorName'] = 'PRIVATE_FAKE'
        with self.assertRaises(ValueError): parse_document(json.dumps(data))

    def test_personal_database_aliases_and_school_users_are_refused(self):
        for path in (ROOT/'data/private/ssu-time.sqlite3',ROOT/'review-pilot-wrong.sqlite3'):
            with self.assertRaises(ValueError): validate_database(path)
        self.store.create_session('usaint',{'name':'FAKE ONLY'})
        with self.assertRaises(ValueError): ReviewPilotStore(self.store)

    def test_invalid_vectors_leave_no_review_batch(self):
        for output in ([],[[float('nan')]*384],[[.1]*383],[[0.0]*384]*2):
            with patch.object(self.model,'encode',return_value=output),self.assertRaises((ValueError,RuntimeError)):
                self.pilot.prepare(self.raw,embedder=self.model)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM review_batches').fetchone()[0],0)

    def test_web_owner_scopes_sources_terms_vectors_and_save(self):
        self.pilot.prepare(self.raw,embedder=self.model)
        env = {'SSU_DATABASE_PATH':str(self.path),'SSU_PRIVATE_REVIEW_PILOT':'1',
               'SSU_ENABLE_USAINT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0'}
        with (patch.dict(os.environ,env),
              patch('backend.app.main.fetch_academic',side_effect=AssertionError('school called')),
              patch('backend.app.main.get_embedder',return_value=self.model),
              patch('backend.app.review_vectors.rerank_candidates',side_effect=lambda q,rows:(rows,{'status':'disabled'})),
              TestClient(app) as client):
            self.assertNotEqual(session_cookie(),COOKIE)
            self.assertNotEqual(session_cookie(),COOKIE+'_synthetic')
            client.post('/api/auth/demo',json={})
            me = client.get('/api/auth/me').json(); headers = {'X-SSU-CSRF':me['csrf']}
            bootstrap = client.get('/api/journey/bootstrap').json()
            self.assertTrue(bootstrap['privateReviewPilot'])
            self.assertEqual(len(bootstrap['catalog']),1)
            req = {'courseIds':[bootstrap['catalog'][0]['id']],'goalCredits':3,'analyzer':'sbert-hybrid',
                'general':{'autoAdd':False},'preferences':{'targets':{'exam':{'value':.85,'weight':3}}}}
            answer = client.post('/api/journey/recommend',json=req).json()
            self.assertTrue(answer['plans']); meta = answer['meta']['reviewAnalysis']
            self.assertEqual(meta['source'],SOURCE); self.assertEqual(meta['reviewCount'],2)
            self.assertFalse(meta['rightsConfirmed'])
            self.assertNotIn(document()['reviews'][0]['text'],json.dumps(answer,ensure_ascii=False))
            response = client.post('/api/journey/evidence',headers=headers,json={
                'request':req,'sectionId':answer['plans'][0]['sections'][0]['id'],
                'dataVersion':answer['meta']['dataVersion'],'reviewVersion':meta['fingerprint']})
            self.assertEqual(response.status_code,200,response.text)
            evidence = response.json()
            self.assertFalse(evidence['meta']['synthetic'])
            item = evidence['groups'][0]['items'][0]
            self.assertEqual(item['reviewTerm'],{'year':2025,'semester':'1'})
            self.assertTrue(item['historical'])
            saved = client.post('/api/journey/plans',headers=headers,json={'requestId':'e'*32,
                'request':req,'planId':answer['plans'][0]['id'],'name':'가상 검수',
                'dataVersion':answer['meta']['dataVersion']})
            self.assertEqual(saved.status_code,200,saved.text)
            self.assertEqual(client.post('/api/reviews/analyze',json={}).status_code,403)
            self.assertEqual(client.post('/api/auth/usaint',json={'studentId':'20260000','password':'FAKE_ONLY'}).status_code,403)
            with TestClient(app) as other:
                other.post('/api/auth/demo',json={})
                other_user = other.get('/api/auth/me').json()['user']
                self.assertIsNone(self.store.batch(meta['batchId'],other_user['id']))


if __name__ == '__main__': unittest.main()
