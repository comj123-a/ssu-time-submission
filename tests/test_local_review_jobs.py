"""Authored sources and fictional school records only; no school/model network calls."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.local_school_reviews import LocalSchoolReviews, SOURCE
from backend.app.main import app, database
from backend.app.review_jobs import ReviewJobs, WorkCache, JobCancelled, jobs_for_path
from backend.app.review_pilot import parse_document
from backend.app.review_vectors import ReviewVectorStore
from backend.app.reviews import analyze_reviews
from backend.app.school_catalog import SchoolStore
from backend.app.storage import Store, COOKIE, dumps
from tests.test_school_reviews import SNAPSHOT, scope


class Model:
    model_name='authored-test-model'
    model_revision='test-v1'
    def __init__(self):self.calls=0;self.encodes=0;self.hook=None
    def prepare(self,texts):pass
    def vote(self,*args):
        self.calls+=1
        if self.hook:self.hook()
        return []
    def encode(self,texts):
        self.encodes+=len(texts)
        return [[1.0]+[0.0]*383 for _ in texts]
    def vector(self,text):return self.encode([text])[0]


class Task:
    def __init__(self):self.events=[];self.cancelled=False
    def check(self,db=None):
        if self.cancelled:raise JobCancelled()
    def progress(self,*args):self.check();self.events.append(args)
    def committing(self):self.check();self.events.append(('committing',))


def document():
    return parse_document(dumps({'schemaVersion':'ssu-private-review-pilot-v1',
        'scope':'private-local-evaluation','courseName':'가상 전공','professors':['가상 교수'],
        'professorAttribution':'user-specified-unverified','referenceTerm':{'year':2024,'semester':'2'},
        'storageConsent':True,'rightsConfirmed':False,
        'reviews':[{'id':str(i),'text':text,'term':{'year':2024+i,'semester':'2'},'sourceImages':['authored-test']}
            for i,text in enumerate(['과제가 적어요. 시험은 어려워요.','과제가 적어요. 시험은 어려워요.','코딩 과제는 없고 팀플도 없어요.'])]}))


class LocalReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'test.sqlite3'
        self.store=Store(self.path);self.token,_=self.store.create_session('usaint',SNAPSHOT)
        self.current=self.store.session(self.token);self.school=SchoolStore(self.store)
        self.service=LocalSchoolReviews(self.store)
        value=scope()
        for row in value['items']:row['professor']='가상 교수'
        options={'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],
            'optional':[],'required':[],'year':2026,'semester':'2'}
        self.options=patch('backend.app.school_catalog.fetch_options',return_value=options)
        self.fetch=patch('backend.app.school_catalog.fetch_scope',return_value=value)
        self.options.start();self.fetcher=self.fetch.start()
        self.data=self.school.load(self.current,2026,'2','major',None)
        self.sources=patch('backend.app.local_school_reviews.local_sources',return_value={'source-a':document()})
        self.source_loader=self.sources.start()
        self.payload={'dataVersion':self.data['version'],'sourceIds':['source-a']}
    def tearDown(self):
        self.sources.stop();self.fetch.stop();self.options.stop();self.temp.cleanup()
    def perform(self,model=None,task=None):
        return self.service.perform(self.current,self.payload,task or Task(),model=model or Model())
    def test_exact_binding_preserves_actual_schedule_and_sample_catalog_and_rights(self):
        legacy=self.store.catalog();before=self.school.planning_context(self.current)
        preview=self.service.preview(self.current)
        self.assertEqual(len(preview['sources'][0]['sections']),2)
        self.assertFalse(preview['connected'])
        task=Task();result=self.perform(task=task)
        self.assertEqual(result['vectorCount'],4) # duplicate screenshot text does not get an extra vote
        self.assertEqual(result['originalReviewCount'],3)
        self.assertEqual(result['deduplicatedRows'],2)
        self.assertTrue(self.service.preview(self.current)['connected'])
        after=self.service.apply(self.current,before)
        self.assertEqual(self.store.catalog(),legacy)
        for old,new in zip(before['catalog'][0]['sections'],after['catalog'][0]['sections']):
            for key in ('id','meetings','division','professor'):self.assertEqual(old[key],new[key])
            self.assertEqual(new['features']['assignment'],.1)
            self.assertIsNone(new['features']['attendance'])
            self.assertEqual(new['reviewProfile']['reviewCount'],2)
        meta=after['meta']['reviewAnalysis']
        self.assertFalse(meta['rightsConfirmed']);self.assertFalse(meta['sourceVerified'])
        self.assertEqual(meta['vectorDimension'],384)
        self.assertTrue(all(v['sharedAcrossDivisions'] for v in meta['reviewMetadata'].values()))
        rows=ReviewVectorStore(self.store).source_rows('batch',result['batchId'],self.current)
        self.assertEqual(len(rows),4)
        self.assertTrue(any(e[0]=='강의평 문맥·항목 확인 중' for e in task.events))
        self.service.unbind(self.current)
        self.assertIs(self.service.apply(self.current,before),before)
        self.assertIsNotNone(self.store.batch(result['batchId'],self.current['id']))
    def test_wrong_professor_ambiguous_codes_duplicate_sources_and_stale_version_rejected(self):
        bad=document().model_copy(update={'professors':['다른 교수']})
        self.source_loader.return_value={'source-a':bad}
        self.assertFalse(self.service.preview(self.current)['sources'][0]['ready'])
        with self.assertRaises(ValueError):self.service.plan(self.current,self.payload)
        self.source_loader.return_value={'source-a':document(),'source-b':document()}
        with self.assertRaises(ValueError):self.service.plan(self.current,{**self.payload,'sourceIds':['source-a','source-b']})
        with self.assertRaises(ValueError):self.service.plan(self.current,{**self.payload,'sourceIds':['source-a','source-a']})
        with self.assertRaises(ValueError):self.service.plan(self.current,{**self.payload,'dataVersion':'old'})
        catalog=self.school.planning_context(self.current)['catalog'];other=deepcopy(catalog[0]);other['id']='other-code'
        with patch.object(self.service,'catalog',return_value=(self.data,[*catalog,other])):
            self.assertFalse(self.service.preview(self.current)['sources'][0]['ready'])
    def test_checkpoint_resume_equals_uncached_analysis_and_does_not_repeat_work(self):
        first=Model();one=self.perform(first)
        second=Model();two=self.perform(second)
        self.assertGreater(first.calls,0);self.assertEqual(second.calls,0);self.assertEqual(second.encodes,0)
        self.assertGreater(two['reusedItems'],0)
        a=self.store.batch(one['batchId'],self.current['id']);b=self.store.batch(two['batchId'],self.current['id'])
        self.assertEqual(a['profiles'],b['profiles'])
        rows=ReviewVectorStore(self.store).source_rows('batch',one['batchId'],self.current)
        raw=analyze_reviews(rows,self.school.planning_context(self.current)['catalog'],analyzer='sbert-hybrid',embedder=Model(),source=SOURCE,max_reviews=2000)
        for analysis in (a,raw):
            for profile in analysis['profiles'].values():
                for feature in profile['featureProfiles'].values():feature['evidence'].sort(key=lambda e:e['reviewId'])
        self.assertEqual(a['profiles'],raw['profiles'])
        changed=Model();changed.model_revision='test-v2';self.perform(changed)
        self.assertGreater(changed.calls,0)
    def test_cancel_and_failed_source_change_never_replace_prior_binding(self):
        original=self.perform();task=Task();model=Model();model.model_revision='new'
        model.hook=lambda:setattr(task,'cancelled',True)
        with self.assertRaises(JobCancelled):self.perform(model,task)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT batch_id FROM local_school_review_bindings').fetchone()[0],original['batchId'])
        model=Model();model.model_revision='next'
        def change_source():self.source_loader.return_value={}
        model.hook=change_source
        with self.assertRaises(ValueError):self.perform(model)
        self.assertTrue(self.service.preview(self.current)['connected'])
    def test_catalog_change_disables_old_binding_and_additive_catalog_does_not(self):
        self.perform();context=self.school.planning_context(self.current)
        extra=deepcopy(context['catalog'][0]);extra['id']='extra';extra['sections']=[]
        context['catalog'].append(extra)
        self.assertTrue(self.service.apply(self.current,context)['meta']['privateLocalReviews'])
        with self.store.connection(write=True) as db:
            changed=deepcopy(self.data);changed['courses'][0]['sections'][0]['professors']=['changed']
            db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',(dumps(changed),self.current['id']))
        preview=self.service.preview(self.current)
        self.assertFalse(preview['connected']);self.assertTrue(preview['staleBinding'])
        context=self.school.planning_context(self.current)
        self.assertIs(self.service.apply(self.current,context),context)

    def test_same_school_account_reuses_analysis_after_login_refresh(self):
        token,owner=self.store.create_session('usaint',SNAPSHOT,transient_student_id='12345678')
        self.current=self.store.session(token)
        self.payload['dataVersion']=self.school.load(self.current,2026,'2','major',None)['version']
        result=self.perform()
        refreshed={**SNAPSHOT,'grade':3}
        token,new_owner=self.store.create_session('usaint',refreshed,token,transient_student_id='12345678')
        self.assertEqual(new_owner,owner)
        self.current=self.store.session(token)
        self.assertIsNone(self.school.candidates(self.current))
        self.school.prepare_major(self.current,year=2026,term='2')
        self.assertTrue(self.service.preview(self.current)['connected'])
        context=self.school.planning_context(self.current)
        analysis=self.service.apply(self.current,context)['meta']['reviewAnalysis']
        self.assertEqual(analysis['batchId'],result['batchId'])
        context['meta']['term']={'year':2026,'semester':'1'}
        self.assertIs(self.service.apply(self.current,context),context)

    def test_owner_isolation_and_account_delete_cascade(self):
        result=self.perform();_,other_id=self.store.create_session('usaint',SNAPSHOT)
        with self.assertRaises(ValueError):ReviewVectorStore(self.store).source_rows('batch',result['batchId'],{'id':other_id})
        self.assertIsNone(self.store.batch(result['batchId'],other_id))
        self.store.delete_user(self.current['id'])
        with self.store.connection() as db:
            for table in ('local_review_rows','local_school_review_bindings','local_analysis_work'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
    def test_catalog_change_during_final_commit_preserves_previous_binding(self):
        previous=self.perform()
        outer=self
        class ChangeAtCommit(Task):
            def committing(self):
                super().committing()
                with outer.store.connection(write=True) as db:
                    value=deepcopy(outer.data);value['version']='changed-during-commit'
                    db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',(dumps(value),outer.current['id']))
        with self.assertRaises(ValueError):self.perform(task=ChangeAtCommit())
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT batch_id FROM local_school_review_bindings').fetchone()[0],previous['batchId'])
    def test_api_auth_csrf_progress_owner_and_analysis_application(self):
        with patch.dict(os.environ,{'SSU_DATABASE_PATH':str(self.path),'SSU_ENABLE_USAINT':'0',
                'SSU_PRIVATE_REVIEW_PILOT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0'}):
            database.cache_clear()
            jobs=jobs_for_path(str(self.path.resolve()))
            try:
                with TestClient(app) as client:
                    self.assertEqual(client.get('/api/journey/local-reviews').status_code,401)
                    client.cookies.set(COOKIE,self.token)
                    me=client.get('/api/auth/me').json();headers={'X-SSU-CSRF':me['csrf']}
                    self.assertEqual(client.post('/api/journey/analysis-jobs',json=self.payload).status_code,403)
                    self.assertEqual(client.get('/api/journey/local-reviews').status_code,200)
                    entered=Event();release=Event();original_perform=LocalSchoolReviews.perform
                    def blocked_perform(service,current,payload,task):
                        entered.set();release.wait(timeout=5)
                        return original_perform(service,current,payload,task,model=Model())
                    with patch.object(LocalSchoolReviews,'perform',blocked_perform):
                        response=client.post('/api/journey/analysis-jobs',headers=headers,json=self.payload)
                        self.assertEqual(response.status_code,200,response.text)
                        identifier=response.json()['id']
                        try:
                            self.assertTrue(entered.wait(timeout=5))
                            self.assertEqual(client.request('DELETE','/api/journey/local-reviews',headers=headers,json={}).status_code,409)
                        finally:release.set()
                        jobs.futures[identifier].result(timeout=10)
                    status=client.get('/api/journey/analysis-jobs/'+identifier).json()
                    self.assertEqual(status['state'],'completed',status)
                    boot=client.get('/api/journey/bootstrap').json()
                    self.assertEqual(boot['analyzer'],'sbert-hybrid')
                    self.assertNotIn('과제가 적어요',dumps(boot))
                    audit=client.get('/api/journey/review-audit?analyzer=sbert-hybrid')
                    self.assertEqual(audit.status_code,200,audit.text)
                    self.assertTrue(audit.json()['ready'])
                    self.assertEqual(len(audit.json()['reviews']),4)
                    course=boot['catalog'][0]
                    req={'courseIds':[course['id']],'goalCredits':3,'analyzer':'sbert-hybrid',
                        'general':{'autoAdd':False},'preferences':{'targets':{'assignment':{'value':.15,'weight':3}}}}
                    answer=client.post('/api/journey/recommend',json=req)
                    self.assertEqual(answer.status_code,200,answer.text)
                    meta=answer.json()['meta'];plan=answer.json()['plans'][0]
                    with patch('backend.app.main.get_embedder',return_value=Model()),patch('backend.app.review_vectors.rerank_candidates',side_effect=lambda q,c:(c,{'status':'disabled'})):
                        evidence=client.post('/api/journey/evidence',headers=headers,json={
                            'request':req,'sectionId':plan['sections'][0]['id'],'dataVersion':meta['dataVersion'],
                            'policyVersion':meta['policyVersion'],'reviewVersion':meta['reviewAnalysis']['fingerprint']})
                    self.assertEqual(evidence.status_code,200,evidence.text)
                    self.assertTrue(evidence.json()['meta']['privateLocalReviews'])
                    items=evidence.json()['groups'][0]['items'];self.assertTrue(items)
                    self.assertTrue(any(item['historical'] for item in items))
                    self.assertTrue(all(item['historical']==(item['reviewTerm']!={'year':2026,'semester':'2'}) for item in items))
                    # A second session cannot access this owner's job, even with its ID.
                    other_token,_=self.store.create_session('sample',{})
                    client.cookies.clear();client.cookies.set(COOKIE,other_token)
                    self.assertEqual(client.get('/api/journey/analysis-jobs/'+identifier).status_code,404)
                    self.assertEqual(client.get('/api/journey/local-reviews').status_code,403)
            finally:
                jobs.pool.shutdown(wait=True);jobs_for_path.cache_clear();database.cache_clear()


class JobLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'test.sqlite3')
        token,_=self.store.create_session('sample',{});self.current=self.store.session(token)
        self.jobs=ReviewJobs(self.store)
    def tearDown(self):self.jobs.pool.shutdown(wait=True);self.temp.cleanup()
    def test_live_cancel_retry_progress_and_checkpoint(self):
        entered=Event();release=Event()
        def perform(current,payload,task):
            cache=WorkCache(self.store,current['id'],'v1',task.check)
            if cache.read('authored','assignment') is None:cache.write('authored','assignment',{'value':.15})
            task.progress('authored checkpoint',1,2);entered.set()
            release.wait(timeout=5);task.check()
            task.committing();return {'message':'done','reused':cache.hits}
        value=self.jobs.start(self.current,{},perform);identifier=value['id']
        self.assertTrue(entered.wait(timeout=5))
        with self.assertRaises(ValueError):self.jobs.start(self.current,{},perform)
        self.assertEqual(self.jobs.view(self.current['id'],identifier)['completed'],1)
        self.jobs.cancel(self.current['id'],identifier);release.set();self.jobs.futures[identifier].result(timeout=5)
        self.assertEqual(self.jobs.view(self.current['id'],identifier)['state'],'cancelled')
        retry=self.jobs.retry(self.current,identifier,perform)
        self.jobs.futures[retry['id']].result(timeout=5)
        done=self.jobs.view(self.current['id'],retry['id'])
        self.assertEqual(done['state'],'completed');self.assertEqual(done['result']['reused'],1)
        self.assertEqual(done['phase'],'분석·연결 완료')
    def test_restart_interrupted_retry_and_old_worker_cannot_publish(self):
        entered=Event();release=Event()
        def hold(current,payload,task):entered.set();release.wait(timeout=5);task.check();return {'message':'old'}
        old=self.jobs.start(self.current,{},hold);self.assertTrue(entered.wait(timeout=5))
        replacement=ReviewJobs(self.store)
        try:
            self.assertEqual(replacement.view(self.current['id'],old['id'])['state'],'interrupted')
            new=replacement.retry(self.current,old['id'],lambda c,p,t:{'message':'new'})
            replacement.futures[new['id']].result(timeout=5)
            release.set();self.jobs.futures[old['id']].result(timeout=5)
            self.assertEqual(self.jobs.view(self.current['id'],old['id'])['state'],'cancelled')
            self.assertEqual(replacement.view(self.current['id'],new['id'])['state'],'completed')
            self.assertEqual(replacement.view(self.current['id'])['id'],new['id'])
        finally:release.set();replacement.pool.shutdown(wait=True)
    def test_failed_messages_do_not_expose_review_or_secret_and_wrong_owner_is_denied(self):
        def fail(*args):raise RuntimeError('private raw review / absolute path / token')
        value=self.jobs.start(self.current,{},fail);self.jobs.futures[value['id']].result(timeout=5)
        status=self.jobs.view(self.current['id'],value['id'])
        self.assertEqual(status['state'],'failed');self.assertNotIn('absolute path',dumps(status))
        self.assertIsNone(self.jobs.view('other',value['id']))
        with self.assertRaises(ValueError):self.jobs.cancel('other',value['id'])
        with self.assertRaises(ValueError):self.jobs.retry({'id':'other'},value['id'],fail)
    def test_committing_rejects_cancel_and_account_delete_cancels_worker(self):
        entered=Event();release=Event()
        def commit(current,payload,task):
            task.committing();entered.set();release.wait(timeout=5);task.check();return {'message':'done'}
        value=self.jobs.start(self.current,{},commit);self.assertTrue(entered.wait(timeout=5))
        with self.assertRaises(ValueError):self.jobs.cancel(self.current['id'],value['id'])
        self.store.delete_user(self.current['id']);release.set();self.jobs.futures[value['id']].result(timeout=5)
        self.assertIsNone(self.jobs.view(self.current['id'],value['id']))

    def test_queued_cancel_finishes_before_another_owners_running_model(self):
        entered=Event();release=Event();queued_started=Event()
        token,_=self.store.create_session('sample',{});other=self.store.session(token)
        def hold(current,payload,task):
            entered.set();release.wait(timeout=10);task.check();return {'message':'first'}
        first=self.jobs.start(self.current,{},hold)
        try:
            self.assertTrue(entered.wait(timeout=5))
            queued=self.jobs.start(other,{},lambda c,p,t:(queued_started.set() or {'message':'second'}))
            status=self.jobs.cancel(other['id'],queued['id'])
            self.assertEqual(status['state'],'cancelled')
            self.assertFalse(queued_started.is_set())
            self.assertEqual(self.jobs.view(self.current['id'],first['id'])['state'],'running')
            self.assertIsNone(self.jobs.view(self.current['id'],queued['id']))
        finally:release.set()

    def test_cancelled_queue_slot_can_be_reused_without_waiting_for_running_job(self):
        entered=Event();release=Event()
        def hold(current,payload,task):
            entered.set();release.wait(timeout=10);task.check();return {'message':'first'}
        self.jobs.start(self.current,{},hold)
        try:
            self.assertTrue(entered.wait(timeout=5))
            owners=[];queued=[]
            for _ in range(4):
                token,_=self.store.create_session('sample',{});owners.append(self.store.session(token))
            perform=lambda c,p,t:{'message':'queued'}
            for owner in owners[:3]:queued.append(self.jobs.start(owner,{},perform))
            with self.assertRaises(ValueError):self.jobs.start(owners[3],{},perform)
            self.jobs.cancel(owners[0]['id'],queued[0]['id'])
            replacement=self.jobs.start(owners[3],{},perform)
            self.assertEqual(replacement['state'],'queued')
            self.assertEqual(self.jobs.view(self.current['id'])['state'],'running')
        finally:release.set()


if __name__=='__main__':unittest.main()
