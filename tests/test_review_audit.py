"""Owned corrections over existing fictional reviews; no new data/model/network."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app, database
from backend.app.storage import Store
from backend.app.academic import LoginGate
from backend.app.review_audit import review_version
from backend.app.review_audit import ReviewAuditStore


class ReviewAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'audit-test.sqlite3'
        self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(self.path),'SSU_ENABLE_USAINT':'0',
            'SSU_SYNTHETIC_REVIEW_DEMO':'0','SSU_PRIVATE_REVIEW_PILOT':'0','SSU_JOURNEY_SOLVER':'legacy'})
        self.env.start();database.cache_clear()
        self.gate=patch('backend.app.main.journey_gate',LoginGate(limit=1000));self.gate.start()
        self.client=TestClient(app);self.client.__enter__()
        self.client.post('/api/auth/demo',json={})
        me=self.client.get('/api/auth/me').json()
        self.user=me['user'];self.headers={'X-SSU-CSRF':me['csrf'],'Content-Type':'application/json'}
        response=self.client.get('/api/journey/review-audit')
        self.assertEqual(response.status_code,200,response.text)
        self.view=response.json()
        self.section=next(s for s in self.view['sections'] if s['automatic']['assignment']['value']==.1)
        self.source=next(r for r in self.view['reviews'] if r['sectionId']==self.section['id'])
        boot=self.client.get('/api/journey/bootstrap').json()
        course=next(c for c in boot['catalog'] if self.section['id'] in c['sectionIds'])
        self.request={'courseIds':[course['id']],'goalCredits':course['credits'],'general':{'autoAdd':False},
            'pins':{course['id']:self.section['id']},'analyzer':'rules',
            'preferences':{'targets':{'assignment':{'value':.15,'weight':3}}}}

    def tearDown(self):
        self.client.__exit__(None,None,None)
        database.cache_clear();self.gate.stop();self.env.stop();self.temp.cleanup()

    def edit(self, **changes):
        body={'analyzer':'rules','baseVersion':self.view['state']['baseVersion'],
            'expectedRevision':self.view['state']['revision'],'sectionId':self.section['id'],
            'feature':'assignment','level':'high','reason':'기존 원문을 다시 확인한 검수',
            'reviewId':self.source['id'],'quote':self.source['text']}
        return self.client.put('/api/journey/review-audit',headers=self.headers,json={**body,**changes})

    def recommend(self):
        r=self.client.post('/api/journey/recommend',json=self.request)
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    def test_existing_reviews_are_inspectable_without_import_or_new_model(self):
        self.assertTrue(self.view['ready'])
        self.assertEqual(self.view['state']['revision'],0)
        self.assertTrue(self.view['reviews'])
        self.assertTrue(all('automatic' in s and 'effective' in s for s in self.view['sections']))
        self.assertEqual(self.client.get('/review-audit.html').status_code,200)

    def test_correction_changes_current_score_and_preserves_original_analysis(self):
        before=self.recommend()
        batch_id=before['meta']['reviewAnalysis']['batchId']
        original=deepcopy(Store(self.path).batch(batch_id))
        self.assertEqual(before['plans'][0]['metrics']['observedFit'],95)
        edited=self.edit();self.assertEqual(edited.status_code,200,edited.text)
        self.view=edited.json()
        self.assertEqual(self.view['state']['revision'],1)
        after=self.recommend()
        self.assertEqual(after['plans'][0]['metrics']['observedFit'],25)
        self.assertEqual(after['meta']['reviewAnalysis']['reviewAudit']['changedCount'],1)
        self.assertFalse(after['meta']['recommendationCache']['hit'])
        self.assertEqual(Store(self.path).batch(batch_id),original)
        current=next(s for s in self.view['sections'] if s['id']==self.section['id'])
        self.assertEqual(current['automatic']['assignment']['value'],.1)
        self.assertEqual(current['effective']['assignment']['evidence'][0]['method'],'manual-review')

    def test_correction_is_isolated_from_other_user_and_survives_db_reopen(self):
        self.assertEqual(self.edit().status_code,200)
        database.cache_clear()
        current=self.client.get('/api/journey/review-audit').json()
        self.assertEqual(current['state']['revision'],1)
        with TestClient(app) as other:
            other.post('/api/auth/demo',json={})
            view=other.get('/api/journey/review-audit').json()
            self.assertEqual(view['state']['revision'],0)
            result=other.post('/api/journey/recommend',json=self.request).json()
            self.assertEqual(result['plans'][0]['metrics']['observedFit'],95)

    def test_unknown_excludes_score_and_automatic_restores_original(self):
        r=self.edit(level='unknown',reviewId=None,quote='');self.assertEqual(r.status_code,200,r.text)
        self.view=r.json()
        unknown=self.recommend()['plans'][0]['metrics']
        self.assertIsNone(unknown['observedFit']);self.assertEqual(unknown['evidenceCoverage'],0)
        r=self.edit(level='automatic');self.assertEqual(r.status_code,200,r.text)
        self.view=r.json()
        self.assertEqual(self.view['state']['changes'],[])
        self.assertEqual(self.view['state']['revision'],2)
        self.assertEqual(self.recommend()['plans'][0]['metrics']['observedFit'],95)
        self.assertEqual(len(self.view['state']['history']),2)

    def test_fabricated_other_section_evidence_invalid_level_and_empty_reason_rejected(self):
        other=next(r for r in self.view['reviews'] if r['sectionId']!=self.section['id'])
        for change in [{'quote':'not a verbatim source'},{'reviewId':other['id'],'quote':other['text']},
                       {'sectionId':'not-current-section'},{'level':'invented'},{'reason':'  '}]:
            with self.subTest(change=change):self.assertEqual(self.edit(**change).status_code,422)
        self.assertEqual(self.client.get('/api/journey/review-audit').json()['state']['revision'],0)

    def test_stale_revision_and_source_version_do_not_overwrite(self):
        self.assertEqual(self.edit().status_code,200)
        self.assertEqual(self.edit().status_code,409)
        self.assertEqual(self.edit(baseVersion='0'*64).status_code,409)
        self.assertEqual(self.client.get('/api/journey/review-audit').json()['state']['revision'],1)

    def test_old_evidence_and_save_are_rejected_after_correction_then_current_save_has_no_raw_text(self):
        before=self.recommend();old=before['meta'];plan=before['plans'][0]
        self.assertEqual(self.edit().status_code,200)
        evidence={'request':self.request,'sectionId':self.section['id'],'dataVersion':old['dataVersion'],
            'reviewVersion':review_version(old['reviewAnalysis'])}
        self.assertEqual(self.client.post('/api/journey/evidence',headers=self.headers,json=evidence).status_code,409)
        body={'requestId':'a'*32,'request':self.request,'planId':plan['id'],'name':'검수 반영',
            'dataVersion':old['dataVersion'],'reviewVersion':review_version(old['reviewAnalysis'])}
        self.assertEqual(self.client.post('/api/journey/plans',headers=self.headers,json=body).status_code,409)
        after=self.recommend()
        evidence['reviewVersion']=review_version(after['meta']['reviewAnalysis'])
        r=self.client.post('/api/journey/evidence',headers=self.headers,json=evidence)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['meta']['engine'],'reviewed-source-quotes')
        self.assertEqual(r.json()['groups'][0]['items'][0]['relation'],'different')
        body.update(reviewVersion=review_version(after['meta']['reviewAnalysis']),planId=after['plans'][0]['id'])
        saved=self.client.post('/api/journey/plans',headers=self.headers,json=body)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertNotIn(self.source['text'],saved.text)
        self.assertNotIn(self.source['text'],self.client.get('/api/journey/plans').text)

    def test_mutations_require_csrf_and_account_delete_removes_audit_rows(self):
        with TestClient(app) as anonymous:
            self.assertEqual(anonymous.get('/api/journey/review-audit').status_code,401)
        headers=self.headers;self.headers={}
        self.assertEqual(self.edit().status_code,403)
        self.headers=headers;self.assertEqual(self.edit().status_code,200)
        self.assertEqual(self.client.delete('/api/account',headers=headers).status_code,200)
        with Store(self.path).connection() as db:
            for table in ('review_audit_scopes','review_audit_changes','review_audit_history'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)

    def test_deleting_original_private_batch_cascades_copied_quotes_and_history(self):
        store=Store(self.path)
        original=self.recommend()['meta']['reviewAnalysis']
        analysis=store.batch(original['batchId'])
        rows=deepcopy(self.view['reviews'])
        saved=store.save_batch(rows,analysis,owner_id=self.user['id'])
        meta=saved['meta']
        audits=ReviewAuditStore(store)
        catalog=[{'sections':[{'id':self.section['id'],'reviewProfile':{
            'featureProfiles':self.section['automatic']}}]}]
        audits.change(self.user['id'],meta,catalog,rows,{
            'baseVersion':audits.state(self.user['id'],meta)['baseVersion'],'expectedRevision':0,
            'sectionId':self.section['id'],'feature':'assignment','level':'low',
            'reason':'기존 자료 검수','reviewId':self.source['id'],'quote':self.source['text']})
        self.assertTrue(store.delete_batch(meta['batchId'],self.user['id']))
        with store.connection() as db:
            for table in ('review_audit_scopes','review_audit_changes','review_audit_history'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)


if __name__=='__main__':unittest.main()
