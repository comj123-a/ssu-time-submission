"""Authored fixtures only. Evaluation references and portable account data contracts."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.storage import Store,dumps,save_hash
from backend.app.sample_data import FEATURES
from backend.app.reviews import analyze_reviews
from backend.app.review_evaluation import EvaluationStore,EvaluationConflict
from backend.app.user_backup import UserBackup,BackupConflict
from backend.app.review_jobs import ReviewJobs,JobCancelled
from backend.app.main import app,database
from tests.test_local_review_jobs import Model,Task,document
from tests import test_local_review_jobs as local_fixtures
from tests import test_school_reviews as school_fixtures
from backend.app.review_audit import ReviewAuditStore,base_version
from backend.app.reviews import apply_profiles
from backend.app.sample_reviews import sample_reviews


class DataToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'test.sqlite3'
        self.store=Store(self.path);self.token,_=self.store.create_session();self.current=self.store.session(self.token)
        self.token2,_=self.store.create_session();self.other=self.store.session(self.token2)
        self.eval=EvaluationStore(self.store);self.backup=UserBackup(self.store)
    def tearDown(self):self.temp.cleanup()
    def seeded(self):
        self.store.save_preferences(self.current['id'],{'custom':'keep'})
        plan=self.store.save_plan(self.current['id'],'보관',{'sections':[{'id':'algo-A'}]}, {}, {'courseIds':['algo']})
        rows=[{'id':'owned-text','sectionId':self.store.catalog()[0]['sections'][0]['id'],'text':'과제가 적고 시험은 어려워요.'}]
        analysis=analyze_reviews(rows,self.store.catalog(),source='user-provided-reviews')
        batch=self.store.save_batch(rows,analysis,self.current['id'],vectors=[[1.0]+[0.0]*383]) if analysis['meta'].get('model') else self.store.save_batch(rows,analysis,self.current['id'])
        return plan,batch
    def archive(self):return self.backup.export(self.current)
    def checksum(self,a):a['checksum']=save_hash({k:v for k,v in a.items() if k!='checksum'});return a
    def test_references_are_scoped_revision_checked_and_not_model_gold(self):
        d=self.eval.dataset(self.current,'authored');old=deepcopy(d);case=d['cases'][0]
        body={'sourceKey':d['sourceKey'],'caseId':case['id'],'expectedRevision':0,'labels':dict.fromkeys(FEATURES)}
        self.eval.reference(self.current,d,body)
        updated=self.eval.dataset(self.current,'authored');self.assertNotEqual(updated['version'],d['version'])
        self.assertTrue(all(v is None for v in updated['cases'][0]['labels'].values()))
        self.assertEqual(self.eval.dataset(self.other,'authored'),old)
        with self.assertRaises(EvaluationConflict):self.eval.reference(self.current,d,body)
        with self.assertRaises(ValueError):self.eval.reference(self.current,d,{**body,'labels':{'exam':'high'}})
    def test_unlabeled_cells_excluded_from_match_precision_not_coverage(self):
        d=self.eval.dataset(self.current,'authored');d['cases']=d['cases'][:1];c=d['cases'][0]
        c['labels']=dict.fromkeys(FEATURES);c['labels']['exam']='high'
        predictions={method:{c['id']:{k:'low' for k in FEATURES}} for method in ('rules','sbert-hybrid')}
        predictions['rules'][c['id']]['exam']='missing'
        result=self.eval.build_report(d,predictions,dict.fromkeys(predictions,{}))
        m=result['methods']['rules']['overall'];self.assertEqual(m['cells'],1);self.assertIsNone(m['levelPrecision']);self.assertEqual(m['sixClassMatchRate'],0);self.assertAlmostEqual(m['predictionCoverage'],6/7)
        raw=dumps(result);self.assertNotIn(c['text'],raw);self.assertFalse(result['labelsIndependentlyVerified'])
    def test_per_review_evaluation_persists_no_recommendation_changes_and_owner_only(self):
        d=self.eval.dataset(self.current,'authored');before=self.archive()
        result=self.eval.perform(self.current,{'snapshot':d},Task(),model=Model());record=self.eval.report(self.current,result['reportId'])
        self.assertEqual(record['report']['methods']['rules']['overall']['cells'],21)
        self.assertEqual(record['report']['methods']['rules']['overall']['sixClassMatchRate'],1)
        self.assertEqual(self.eval.runs(self.other),[])
        with self.assertRaises(ValueError):self.eval.report(self.other,result['reportId'])
        self.assertEqual(self.archive()['data']['review_batches'],before['data']['review_batches'])
        with patch('backend.app.review_evaluation.analysis_revision',return_value=Model.model_revision):self.assertEqual(self.eval.cached(self.current,d),result['reportId'])
    def test_private_batch_access_and_initial_references_unlabeled(self):
        _,batch=self.seeded();source='batch:'+batch['meta']['batchId']
        d=self.eval.dataset(self.current,source);self.assertTrue(all(v is None for c in d['cases'] for v in c['labels'].values()))
        with self.assertRaises(ValueError):self.eval.dataset(self.other,source)
    def test_export_has_no_auth_state_and_restore_merges_without_overwrite(self):
        plan,batch=self.seeded();a=self.archive();self.assertNotIn(self.token,dumps(a));self.assertNotIn('users',a['data']);self.assertNotIn('sessions',a['data'])
        self.store.save_preferences(self.other['id'],{'custom':'new'})
        preview=self.backup.preview(self.other,a);self.assertEqual(preview['summary']['added']['plans'],1)
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM plans WHERE user_id=?',(self.other['id'],)).fetchone()[0],0)
        self.backup.commit(self.other,preview['token']);again=self.backup.commit(self.other,preview['token']);self.assertTrue(again['ok'])
        with self.store.connection() as db:
            row=db.execute('SELECT * FROM plans WHERE user_id=?',(self.other['id'],)).fetchone();self.assertNotEqual(row['id'],plan['id']);self.assertEqual(json.loads(row['data'])['id'],row['id'])
            self.assertEqual(json.loads(db.execute('SELECT data FROM preferences WHERE user_id=?',(self.other['id'],)).fetchone()[0]),{'custom':'new'})
        repeated=self.backup.preview(self.other,a);self.assertEqual(sum(repeated['summary']['added'].values()),0)
        self.backup.commit(self.other,repeated['token'])
        fresh=self.archive();fresh['createdAt']='later';self.checksum(fresh)
        repeated=self.backup.preview(self.other,fresh);self.assertEqual(sum(repeated['summary']['added'].values()),0)
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM plans').fetchone()[0],2)
    def test_same_account_restore_missing_record_and_keep_edited(self):
        plan,batch=self.seeded();a=self.archive()
        with self.store.connection(write=True) as db:db.execute('DELETE FROM plans WHERE id=?',(plan['id'],))
        self.store.save_preferences(self.current['id'],{'custom':'edited'})
        p=self.backup.preview(self.current,a);self.backup.commit(self.current,p['token'])
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM plans').fetchone()[0],1);self.assertEqual(json.loads(db.execute('SELECT data FROM preferences WHERE user_id=?',(self.current['id'],)).fetchone()[0]),{'custom':'edited'})
    def test_preview_concurrency_expiry_owner_and_atomic_invalid_archive(self):
        self.seeded();a=self.archive();p=self.backup.preview(self.other,a)
        with self.assertRaises(BackupConflict):self.backup.commit(self.current,p['token'])
        self.store.save_preferences(self.other['id'],{'changed':True})
        with self.assertRaises(BackupConflict):self.backup.commit(self.other,p['token'])
        for mutate in (lambda x:x['data']['plans'][0].update(user_id=self.current['id']),lambda x:x['data']['reviews'][0].update(batch_id='missing'),lambda x:x['data']['plans'][0].update(data=dumps({'plan':None})),lambda x:x['data'].update(sessions=[])):
            bad=deepcopy(a);mutate(bad);self.checksum(bad)
            with self.assertRaises((ValueError,TypeError,KeyError)):self.backup.preview(self.other,bad)
            with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM plans WHERE user_id=?',(self.other['id'],)).fetchone()[0],0)
        p=self.backup.preview(self.other,a)
        with self.store.connection(write=True) as db:db.execute('UPDATE backup_previews SET expires=0 WHERE token=?',(p['token'],))
        with self.assertRaises(BackupConflict):self.backup.commit(self.other,p['token'])
    def test_evaluation_history_and_reference_survive_portable_backup(self):
        d=self.eval.dataset(self.current,'authored');c=d['cases'][0]
        self.eval.reference(self.current,d,{'sourceKey':d['sourceKey'],'caseId':c['id'],'labels':dict.fromkeys(FEATURES),'expectedRevision':0})
        self.eval.perform(self.current,{'snapshot':self.eval.dataset(self.current,'authored')},Task(),model=Model())
        p=self.backup.preview(self.other,self.archive());self.backup.commit(self.other,p['token'])
        self.assertEqual(len(self.eval.runs(self.other)),1);self.assertEqual(self.eval.dataset(self.other,'authored')['cases'][0]['referenceOrigin'],'사용자 검수 기준')
    def test_jobs_are_kind_scoped_and_restore_blocks_active_worker(self):
        jobs=ReviewJobs(self.store)
        try:
            identifier=jobs._enqueue(self.current,{'jobKind':'evaluation'})
            self.assertIsNone(jobs.view(self.current['id'],kind='school-reviews'));self.assertEqual(jobs.view(self.current['id'],kind='evaluation')['id'],identifier)
            with self.assertRaises(BackupConflict):UserBackup(self.store,worker=jobs.token).preview(self.current,self.archive())
            jobs.cancel(self.current['id'],identifier)
            self.backup.preview(self.current,self.archive())
        finally:jobs.pool.shutdown()

    def test_school_raw_documents_vectors_and_binding_portable_then_reanalyzable(self):
        fixture=local_fixtures.LocalReviewTests();fixture.setUp()
        try:
            doc=document();key=save_hash(doc.model_dump(mode='json'))
            fixture.source_loader.return_value={key:doc};fixture.payload['sourceIds']=[key]
            result=fixture.perform();backup=UserBackup(fixture.store);archive=backup.export(fixture.current)
            fixture.source_loader.return_value={}
            self.assertIn(key,fixture.service.sources(fixture.current))
            snapshot=deepcopy(fixture.current['snapshot']);snapshot['capturedAt']='new-login'
            token,_=fixture.store.create_session('usaint',snapshot);other=fixture.store.session(token)
            p=backup.preview(other,archive);self.assertTrue(p['summary']['academicContextMatches']);backup.commit(other,p['token'])
            self.assertTrue(fixture.service.preview(other)['connected'])
            self.assertEqual(fixture.service.preview(other)['sources'][0]['reviewCount'],3)
            model=Model();again=fixture.service.perform(other,fixture.payload,Task(),model=model)
            self.assertEqual(again['vectorCount'],result['vectorCount'])
            # A different academic record may retain archives but must not silently connect policies.
            snapshot['department']='different';token,_=fixture.store.create_session('usaint',snapshot);different=fixture.store.session(token)
            p=backup.preview(different,archive);self.assertFalse(p['summary']['academicContextMatches']);backup.commit(different,p['token'])
            with fixture.store.connection() as db:
                self.assertFalse(db.execute('SELECT 1 FROM local_school_review_bindings WHERE user_id=?',(different['id'],)).fetchone())
                self.assertTrue(db.execute('SELECT 1 FROM review_batches WHERE owner_id=?',(different['id'],)).fetchone())
        finally:fixture.tearDown()

    def test_prepared_analyses_and_vectors_remap_without_global_overwrite(self):
        fixture=school_fixtures.SchoolReviewTests();fixture.setUp()
        try:
            context,meta=fixture.connected();backup=UserBackup(fixture.store);archive=backup.export(fixture.current)
            token,_=fixture.store.create_session('usaint',fixture.current['snapshot']);other=fixture.store.session(token)
            p=backup.preview(other,archive);backup.commit(other,p['token'])
            restored=fixture.bridge.apply(other,fixture.school.planning_context(other))
            self.assertNotEqual(restored['meta']['analysisId'],meta['analysisId']);self.assertEqual(restored['catalog'],context['catalog'])
            self.assertFalse(restored['meta']['sourceVerified'])
            repeated=backup.preview(other,archive);self.assertEqual(sum(repeated['summary']['added'].values()),0)
            with fixture.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM prepared_analyses').fetchone()[0],2)
        finally:fixture.tearDown()

    def test_sample_audit_restores_to_trusted_baseline_and_keeps_newer_edits(self):
        rows=sample_reviews();analysis=analyze_reviews(rows,self.store.catalog());saved=self.store.save_batch(rows,analysis)
        meta=saved['meta'];catalog=apply_profiles(self.store.catalog(),saved);audits=ReviewAuditStore(self.store)
        section=catalog[0]['sections'][0]['id']
        body={'baseVersion':base_version(meta),'sectionId':section,'feature':'assignment','level':'unknown','reason':'원문 재검수 필요','expectedRevision':0}
        audits.change(self.current['id'],meta,catalog,rows,body);archive=self.archive()
        p=self.backup.preview(self.other,archive);self.backup.commit(self.other,p['token'])
        self.assertEqual(audits.state(self.other['id'],meta)['revision'],1)
        audits.change(self.other['id'],meta,catalog,rows,{**body,'level':'automatic','expectedRevision':1})
        # Newer account edits must survive an older archive, including its child change/history rows.
        p=self.backup.preview(self.other,archive);self.backup.commit(self.other,p['token'])
        state=audits.state(self.other['id'],meta);self.assertEqual(state['revision'],2);self.assertEqual(state['changes'],[])

    def test_cancelled_evaluation_cannot_publish_and_retry_reuses_checkpoint(self):
        d=self.eval.dataset(self.current,'authored');task=Task();model=Model()
        model.hook=lambda:setattr(task,'cancelled',True)
        with self.assertRaises(JobCancelled):self.eval.perform(self.current,{'snapshot':d},task,model=model)
        self.assertEqual(self.eval.runs(self.current),[])
        model=Model();self.eval.perform(self.current,{'snapshot':d},Task(),model=model);self.assertGreater(model.calls,0)
        cached=Model();self.eval.perform(self.current,{'snapshot':d},Task(),model=cached);self.assertEqual(cached.calls,0)


class DataToolsAPITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'test.sqlite3'),'SSU_PRIVATE_REVIEW_PILOT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0','SSU_ENABLE_USAINT':'0'})
        self.env.start();database.cache_clear();self.client=TestClient(app);self.client.post('/api/auth/demo',json={});self.headers={'X-SSU-CSRF':self.client.get('/api/auth/me').json()['csrf']}
    def tearDown(self):self.client.close();database.cache_clear();self.env.stop();self.temp.cleanup()
    def test_routes_auth_csrf_dataset_change_and_preview_replay(self):
        d=self.client.get('/api/journey/evaluation/dataset').json();self.assertEqual(len(d['cases']),3)
        self.assertEqual(self.client.post('/api/journey/evaluation/run',json={'source':'authored','datasetVersion':d['version']}).status_code,403)
        r=self.client.post('/api/journey/evaluation/run',json={'source':'authored','datasetVersion':'0'*64},headers=self.headers);self.assertEqual(r.status_code,409)
        a=self.client.get('/api/journey/backup/export').json();p=self.client.post('/api/journey/backup/preview',json={'archive':a},headers=self.headers);self.assertEqual(p.status_code,200,p.text)
        r=self.client.post('/api/journey/backup/restore',json={'token':p.json()['token']},headers=self.headers);self.assertTrue(r.json()['ok'])
        self.assertEqual(self.client.post('/api/journey/backup/preview',json={'archive':{'malformed':'x'*310000}},headers=self.headers).status_code,422)
        self.assertEqual(self.client.post('/api/journey/evaluation/run',json={'extra':'x'*310000},headers=self.headers).status_code,413)
        for page in ('evaluation.html','backup.html'):self.assertEqual(self.client.get('/'+page).status_code,200)
        outsider=TestClient(app)
        self.assertEqual(outsider.get('/api/journey/backup/export').status_code,401);outsider.close()


if __name__=='__main__':unittest.main()
