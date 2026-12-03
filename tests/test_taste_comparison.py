"""Same-condition comparison, authored reviews, temporary DB, no external models."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app, database, JourneyRequest, journey_inputs, compute_journey
from backend.app.academic import LoginGate
from backend.app.review_audit import review_version


class TasteComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'test.sqlite3'),
            'SSU_ENABLE_USAINT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0','SSU_PRIVATE_REVIEW_PILOT':'0',
            'SSU_JOURNEY_SOLVER':'legacy'})
        self.env.start();database.cache_clear()
        self.gates=[patch('backend.app.main.'+name,LoginGate(limit=1000)) for name in ('action_gate','journey_gate','evidence_gate')]
        for gate in self.gates:gate.start()
        self.client=TestClient(app);self.client.__enter__()
        self.client.post('/api/auth/demo',json={})
        self.me=self.client.get('/api/auth/me').json()
        self.headers={'X-SSU-CSRF':self.me['csrf']}
        self.request=JourneyRequest.model_validate({'courseIds':['data-structures'],'goalCredits':3,
            'general':{'autoAdd':False},'preferences':{'priority':'taste',
            'targets':{'assignment':{'value':.15,'weight':1}}}}).model_dump()
        self.answer=self.client.post('/api/journey/recommend',json=self.request).json()
        self.plan=self.answer['plans'][0]
        self.body={'request':self.request,'planId':self.plan['id'],'dataVersion':self.answer['meta']['dataVersion'],
            'policyVersion':self.answer['meta'].get('policyVersion'),
            'reviewVersion':review_version(self.answer['meta'].get('reviewAnalysis')),
            'feature':'assignment','value':.85,'important':True}

    def tearDown(self):
        self.client.__exit__(None,None,None)
        database.cache_clear()
        for gate in self.gates:gate.stop()
        self.env.stop();self.temp.cleanup()

    def post(self,**change):
        return self.client.post('/api/journey/compare-taste',headers=self.headers,json={**self.body,**change})

    def test_old_combination_is_recomputed_under_new_taste_and_other_conditions_preserved(self):
        original=deepcopy(self.request)
        response=self.post();self.assertEqual(response.status_code,200,response.text)
        value=response.json();expected=deepcopy(self.request)
        expected['preferences']['targets']['assignment']={'value':.85,'weight':3}
        self.assertEqual(value['request'],expected)
        self.assertEqual(self.request,original)
        self.assertEqual(value['before']['id'],value['beforeReevaluated']['id'])
        self.assertNotEqual(value['before']['metrics']['observedFit'],value['beforeReevaluated']['metrics']['observedFit'])
        self.assertGreater(value['result']['plans'][0]['metrics']['observedFit'],value['beforeReevaluated']['metrics']['observedFit'])
        self.assertNotEqual(value['before']['id'],value['result']['plans'][0]['id'])
        inputs=journey_inputs(JourneyRequest.model_validate(expected),self.me['user'])
        measured=compute_journey(expected,self.me['user'],inputs,validated_plan_id=self.plan['id'])['plans'][0]
        self.assertEqual(measured['metrics'],value['beforeReevaluated']['metrics'])
        self.assertEqual(self.client.get('/api/journey/plans').json()['items'],[])

    def test_pins_and_personal_schedule_remain_even_when_taste_changes(self):
        req=deepcopy(self.request);req['pins']={'data-structures':self.plan['sections'][0]['id']}
        req['preferences'].update(blockedTimes=[{'day':4,'start':540,'end':600}],earliestStart=540)
        r=self.post(request=req);self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['request']['pins'],req['pins'])
        self.assertEqual(r.json()['request']['preferences']['blockedTimes'],req['preferences']['blockedTimes'])
        self.assertTrue(all(p['id']==self.plan['id'] for p in r.json()['result']['plans']))

    def test_undo_revalidates_original_selection_scores_and_versions_without_saving(self):
        self.assertEqual(self.post().status_code,200)
        body={key:value for key,value in self.body.items() if key not in ('feature','value','important')}
        response=self.client.post('/api/journey/undo-taste',headers=self.headers,json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['plan']['id'],self.plan['id'])
        self.assertEqual(response.json()['plan']['metrics'],self.plan['metrics'])
        for change in ({'dataVersion':'stale'},{'reviewVersion':'stale'},{'planId':'missing'}):
            self.assertEqual(self.client.post('/api/journey/undo-taste',headers=self.headers,json={**body,**change}).status_code,409)
        self.assertEqual(self.client.post('/api/journey/undo-taste',json=body).status_code,403)
        self.assertEqual(self.client.get('/api/journey/plans').json()['items'],[])

    def test_indifferent_unknown_evidence_and_no_change_are_valid_without_inventing_deltas(self):
        r=self.post(value=None,important=True);self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['request']['preferences']['targets']['assignment'],{'value':None,'weight':0})
        self.assertIsNone(r.json()['beforeReevaluated']['metrics']['observedFit'])
        self.assertEqual(self.post(value=.15,important=False).status_code,200)

    def test_versions_invalid_plan_schema_csrf_and_rate_limit(self):
        for change,status in [({'reviewVersion':'stale'},409),({'dataVersion':'stale'},409),
            ({'planId':'invented'},409),({'feature':'invented'},422),({'value':True},422),({'value':.99},422)]:
            with self.subTest(change=change):self.assertEqual(self.post(**change).status_code,status)
        self.assertEqual(self.client.post('/api/journey/compare-taste',json=self.body).status_code,403)
        with TestClient(app) as anonymous:
            self.assertEqual(anonymous.post('/api/journey/compare-taste',json=self.body).status_code,401)
        with patch('backend.app.main.action_gate',LoginGate(limit=1)):
            self.assertEqual(self.post().status_code,200)
            self.assertEqual(self.post().status_code,429)

    def test_rules_evidence_chain_uses_real_connected_excerpts_and_does_not_call_model(self):
        with patch('backend.app.main.get_embedder',side_effect=AssertionError('no model in rules mode')):
            response=self.client.post('/api/journey/evidence',headers=self.headers,json={
                'request':self.request,'sectionId':self.plan['sections'][0]['id'],
                'dataVersion':self.body['dataVersion'],'reviewVersion':self.body['reviewVersion'],
                'policyVersion':self.body['policyVersion']})
        self.assertEqual(response.status_code,200,response.text)
        evidence=response.json();self.assertEqual(evidence['meta']['engine'],'analysis-source-quotes')
        rows=self.client.get('/api/journey/review-audit').json()['reviews']
        originals={r['id']:r for r in rows}
        self.assertTrue(evidence['groups'][0]['items'])
        for item in evidence['groups'][0]['items']:
            self.assertIn(item['quote'],originals[item['reviewId']]['text'])
            self.assertEqual(originals[item['reviewId']]['sectionId'],self.plan['sections'][0]['id'])
        self.assertNotIn(evidence['groups'][0]['items'][0]['quote'],str(self.client.get('/api/journey/plans').json()))


if __name__=='__main__':unittest.main()
