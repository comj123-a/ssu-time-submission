"""Authored catalogs only. No school login, review model or external request."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app,database,JourneyRequest,journey_cache
from backend.app.storage import Store,dumps,save_hash
from backend.app.recommendation_observatory import Observatory,FeedbackConflict
from backend.app.recommendation_benchmark import workload,run_suite,check_plans,perform_benchmark
from backend.app.catalog_changes import CatalogChanges,compare
from backend.app.engine import evaluate,section_fit
from backend.app.journey import recommend_journey
from backend.app.review_jobs import ReviewJobs,JobCancelled
from backend.app.user_backup import UserBackup,NEW_TABLES
from tests import test_school_catalog as school_fixtures
from tests.test_local_review_jobs import Task


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'owned.sqlite3')
        token,_=self.store.create_session();self.current=self.store.session(token);token,_=self.store.create_session();self.other=self.store.session(token)
        self.service=Observatory(self.store);self.request,self.catalog=workload(2,2);self.answer=recommend_journey(self.request,self.catalog,30,solver='legacy')
        self.receipt=self.service.issue(self.current,self.request,self.answer)
        self.body={'receiptId':self.receipt,'planId':self.answer['plans'][0]['id'],'expectedRevision':0,'rating':4,'decision':'chosen','reasons':['time','taste'],'comment':'개인 의견 <script>'}
    def tearDown(self):self.temp.cleanup()
    def test_owner_plan_and_optimistic_revision_with_lost_reply_replay(self):
        with self.assertRaises(ValueError):self.service.save_feedback(self.other,self.body)
        with self.assertRaises(ValueError):self.service.save_feedback(self.current,{**self.body,'planId':'not-issued'})
        self.assertEqual(self.service.save_feedback(self.current,self.body)['revision'],1)
        self.assertTrue(self.service.save_feedback(self.current,self.body)['replayed'])
        with self.assertRaises(FeedbackConflict):self.service.save_feedback(self.current,{**self.body,'rating':5})
        self.service.save_feedback(self.current,{**self.body,'rating':5,'expectedRevision':1})
        self.assertEqual(self.service.feedback(self.current,self.receipt,self.body['planId'])['revision'],2)
        self.assertFalse(self.service.delete_feedback(self.other,self.service.feedback_list(self.current)['items'][0]['id']))
        self.assertEqual(self.service.feedback_list(self.other)['summary']['count'],0)
    def test_receipt_has_no_raw_evidence_and_repeat_does_not_duplicate(self):
        self.answer['plans'][0]['sections'][0]['reviewProfile']={'text':'PRIVATE_TEXT','evidence':[{'quote':'PRIVATE_QUOTE'}]}
        identifier=self.service.issue(self.current,self.request,self.answer)
        self.assertEqual(identifier,self.receipt);self.assertNotIn('PRIVATE_',dumps(self.service.receipt(self.current,identifier)))
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM recommendation_receipts').fetchone()[0],1)
    def test_feedback_and_timing_backup_cross_owner_and_old_backup_compatibility(self):
        self.service.save_feedback(self.current,self.body)
        self.service.timing(self.current,{'requiredCount':2,'status':'complete','cacheHit':False,'responseMs':1.5})
        backup=UserBackup(self.store);a=backup.export(self.current);p=backup.preview(self.other,a);backup.commit(self.other,p['token'])
        restored=self.service.feedback_list(self.other)['items'][0]
        self.assertNotEqual(restored['receiptId'],self.receipt);self.assertTrue(restored['context']['imported'])
        self.assertEqual(self.service.feedback(self.other,restored['receiptId'],restored['planId'])['revision'],1)
        self.assertEqual(self.service.timings(self.other)[0]['responseMs'],1.5)
        p=backup.preview(self.other,a);self.assertEqual(sum(p['summary']['added'].values()),0)
        old=deepcopy(a)
        for name in NEW_TABLES:old['data'].pop(name)
        old['checksum']=save_hash({k:v for k,v in old.items() if k!='checksum'})
        backup.preview(self.other,old)
    def test_receipt_cleanup_keeps_feedback_and_owner_delete_cascades(self):
        self.service.save_feedback(self.current,self.body)
        with self.store.connection(write=True) as db:
            db.executemany('INSERT INTO recommendation_receipts VALUES (?,?,?,?)',[(f'{i:064x}',self.current['id'],'{}','old') for i in range(105)])
        newer=deepcopy(self.answer);newer['meta']['dataVersion']='new'
        self.service.issue(self.current,self.request,newer)
        self.assertEqual(self.service.feedback(self.current,self.receipt,self.body['planId'])['revision'],1)
        with self.store.connection() as db:self.assertLessEqual(db.execute('SELECT count(*) FROM recommendation_receipts').fetchone()[0],101)
        self.store.delete_user(self.current['id'])
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM recommendation_feedback').fetchone()[0],0)
    def test_full_timing_history_is_preserved_and_preview_shows_skipped_archived_history(self):
        timing={'requiredCount':2,'status':'complete','cacheHit':False,'responseMs':1.5}
        self.service.timing(self.current,timing)
        with self.store.connection(write=True) as db:db.executemany('INSERT INTO recommendation_timings VALUES (?,?,?,?)',[(f'{i:032x}',self.other['id'],dumps(timing),'old') for i in range(100)])
        backup=UserBackup(self.store);p=backup.preview(self.other,backup.export(self.current))
        self.assertEqual(p['summary']['added']['recommendation_timings'],0);self.assertEqual(p['summary']['skippedHistoryData']['recommendation_timings'],1)
        backup.commit(self.other,p['token'])
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM recommendation_timings WHERE user_id=?',(self.other['id'],)).fetchone()[0],100)
    def test_malformed_nested_receipt_and_timing_cannot_enter_a_backup_restore(self):
        self.service.save_feedback(self.current,self.body);self.service.timing(self.current,{'requiredCount':2,'status':'complete','cacheHit':False,'responseMs':1})
        backup=UserBackup(self.store);archive=backup.export(self.current)
        for table,mutate in [('recommendation_receipts',lambda v:v['plans'][0]['sections'].append(None)),('recommendation_timings',lambda v:v.update(responseMs=-1))]:
            bad=deepcopy(archive);value=json.loads(bad['data'][table][0]['data']);mutate(value);bad['data'][table][0]['data']=dumps(value);bad['checksum']=save_hash({k:v for k,v in bad.items() if k!='checksum'})
            with self.assertRaises(ValueError):backup.preview(self.other,bad)


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.fixture=school_fixtures.SchoolTests();self.fixture.setUp();self.current=self.fixture.current;self.school=self.fixture.school;self.store=self.fixture.store
        self.old=self.fixture.load();self.changes=CatalogChanges(self.store)
    def tearDown(self):self.fixture.tearDown()
    def test_professor_time_credits_and_saved_plan_impact_without_rewrite(self):
        selected=self.old['courses'][0]['sections'][0]
        plan=self.store.save_plan(self.current['id'],'검사 시간표',{'sections':[{'id':selected['id'],'courseName':'가상 과목'}]}, {'dataVersion':self.old['version'],'sample':False},{})
        value=school_fixtures.fixture();value['items'][0]['professor']='바뀐 교수';value['items'][0]['scheduleText']='월 10:30-11:45 (가상 건물)'
        self.fixture.scope_mock.return_value=value;new=self.school.refresh_loaded(self.current)
        report=self.changes.report(self.current,new['changeSummary']['id'])
        changed=next(c for c in report['changes'] if c['id']==selected['id'])
        self.assertIn('professors',changed['fields']);self.assertIn('meetings',changed['fields'])
        self.assertEqual(report['planImpacts'][0]['status'],'check-required')
        self.assertEqual(self.store.plans(self.current['id'])[0],plan)
        modified=deepcopy(new);modified['courses'][0]['credits']+=1
        self.assertIn('credits',compare(new,modified)['changes'][0]['fields'])
    def test_scope_expansion_removal_and_term_change_are_not_course_cancellation(self):
        fresh=deepcopy(self.old);fresh['scopes']={'new':{'items':fresh['scopes'][next(iter(fresh['scopes']))]['items']}}
        fresh['courses']=deepcopy(fresh['courses']);fresh['courses'][0]['sections'][0]['id']='new-id'
        result=compare(self.old,fresh)
        self.assertIn('scope-added',{c['kind'] for c in result['changes']});self.assertIn('scope-removed',{c['kind'] for c in result['changes']})
        self.assertNotIn('removed',{c['kind'] for c in result['changes']})
        other=deepcopy(self.old);other['term']={'year':2027,'semester':'1'}
        self.assertEqual(compare(self.old,other)['kind'],'term-changed');self.assertEqual(compare(self.old,other)['changes'],[])
    def test_same_version_no_history_and_failed_refresh_preserves_old_data(self):
        count=len(self.changes.history(self.current));self.fixture.load();self.assertEqual(len(self.changes.history(self.current)),count)
        self.fixture.scope_mock.side_effect=ValueError('authored error')
        with self.assertRaises(ValueError):self.school.refresh_loaded(self.current)
        self.assertEqual(self.school.candidates(self.current)['version'],self.old['version'])
        self.assertEqual(len(self.changes.history(self.current)),count)
    def test_source_disappearance_is_removed_only_in_same_scope(self):
        new=deepcopy(self.old);sid=new['courses'][0]['sections'].pop()['id']
        for scope in new['scopes'].values():scope['items']=[r for r in scope['items'] if r['id']!=sid]
        changes=compare(self.old,new)['changes'];self.assertEqual(next(r for r in changes if r['id']==sid)['kind'],'removed')
    def test_owner_isolation_and_stale_refresh_cannot_overwrite_newer_catalog(self):
        token,_=self.store.create_session('usaint',self.current['snapshot']);other=self.store.session(token)
        record=self.changes.history(self.current)[0]
        self.assertEqual(self.changes.history(other),[])
        with self.assertRaises(ValueError):self.changes.report(other,record['id'])
        with self.assertRaises(ValueError):self.school._save_scopes(self.current,2026,'2',[school_fixtures.fixture()],expected_version='changed')
        self.assertEqual(self.school.candidates(self.current)['version'],self.old['version'])
    def test_refresh_drops_name_search_scope_and_cleans_conflicting_old_duplicate(self):
        old=deepcopy(self.old);key='extra-name-search';rows=deepcopy(school_fixtures.fixture()['items']);old['scopes'][key]={'items':rows,'meta':{'scope':'subject-search','option':'name-search'}}
        with self.store.connection(write=True) as db:db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',(dumps(old),self.current['id']))
        value=school_fixtures.fixture();value['items'][0]['professor']='새 교수';self.fixture.scope_mock.return_value=value
        new=self.school.refresh_loaded(self.current)
        self.assertNotIn(key,new['scopes']);self.assertTrue(new['changeSummary'])


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.report=run_suite()
    def test_fixed_workloads_constraints_bounded_search_and_cache(self):
        r=self.report;self.assertTrue(r['synthetic']);self.assertIn(len(r['cases']),(4,8));self.assertEqual(r['cache']['requests'],30)
        self.assertTrue(r['cache']['ownerIsolationChecked']);self.assertEqual(r['concurrency']['requests'],4)
        self.assertTrue(all(c['correctnessChecked'] for c in r['cases']))
        impossible=[c for c in r['cases'] if '불가능' in c['scenario']]
        self.assertTrue(all(c['status']=='infeasible' and c['plans']==0 for c in impossible))
        self.assertTrue(any(c['status']=='limited' for c in r['cases']))
        self.assertTrue(any(c['hotspots'] for c in r['cases']))
    def test_compact_scoring_matches_full_details_with_missing_and_weighted_features(self):
        req,catalog=workload(4,3);selected=[c['sections'][1] for c in catalog]
        selected[1]['features']['assignment']=None;lookup={s['id']:c for c in catalog for s in c['sections']}
        for distribution in ('any','compact','spread'):
            for mode in ('any','early','late'):
                prefs={**req['preferences'],'timeMode':mode,'preferredFreeDays':[4]};cache={s['id']:section_fit(s,prefs['targets']) for s in selected}
                full=evaluate(selected,lookup,prefs,distribution=distribution);small=evaluate(selected,lookup,prefs,details=False,fit_cache=cache,distribution=distribution)
                for key in ('metrics','score','objectives','id'):self.assertEqual(full[key],small[key])
    def test_independent_checker_rejects_invalid_combination(self):
        req,catalog=workload(2,2);answer=recommend_journey(req,catalog,30,solver='legacy')
        answer['plans'][0]['credits']=100
        with self.assertRaises(AssertionError):check_plans(req,catalog,answer)
    def test_cancelled_benchmark_does_not_publish(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/'test.sqlite3');token,_=store.create_session();current=store.session(token);Observatory(store)
            task=Task();task.cancelled=True
            with self.assertRaises(JobCancelled):perform_benchmark(store,current,{},task)
            self.assertEqual(Observatory(store).benchmark_history(current),[])
            class CancelAtCommit(Task):
                def committing(self):self.cancelled=True
            with patch('backend.app.recommendation_benchmark.run_suite',return_value=self.report):
                with self.assertRaises(JobCancelled):perform_benchmark(store,current,{},CancelAtCommit())
            self.assertEqual(Observatory(store).benchmark_history(current),[])


class ImprovementAPITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'test.sqlite3'),'SSU_ENABLE_USAINT':'0','SSU_PRIVATE_REVIEW_PILOT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0','SSU_JOURNEY_SOLVER':'legacy'})
        self.env.start();database.cache_clear();journey_cache.forget();self.client=TestClient(app);self.client.post('/api/auth/demo',json={});self.me=self.client.get('/api/auth/me').json();self.headers={'X-SSU-CSRF':self.me['csrf']}
        self.req=JourneyRequest.model_validate({'courseIds':['data-structures'],'goalCredits':3,'general':{'autoAdd':False}}).model_dump()
    def tearDown(self):self.client.close();database.cache_clear();self.env.stop();self.temp.cleanup()
    def test_feedback_flow_csrf_cache_and_timing_failure_does_not_destroy_recommendation(self):
        response=self.client.post('/api/journey/recommend',json=self.req);self.assertEqual(response.status_code,200,response.text);result=response.json()
        body={'receiptId':result['meta']['feedbackReceipt'],'planId':result['plans'][0]['id'],'rating':4,'decision':'chosen','expectedRevision':0}
        self.assertEqual(self.client.put('/api/journey/feedback',json=body).status_code,403)
        self.assertEqual(self.client.put('/api/journey/feedback',json=body,headers=self.headers).status_code,200)
        second=self.client.post('/api/journey/recommend',json=self.req).json();self.assertTrue(second['meta']['performance']['cacheHit']);self.assertEqual(second['meta']['feedbackReceipt'],body['receiptId'])
        with patch.object(Observatory,'timing',side_effect=sqlite3.OperationalError('authored failure')):
            self.assertEqual(self.client.post('/api/journey/recommend',json=self.req).status_code,200)
        data=self.client.get('/api/journey/observatory').json();self.assertEqual(data['feedback']['summary']['count'],1);self.assertEqual(len(data['timings']),2)
        self.assertFalse(data['school']);self.assertEqual(self.client.post('/api/journey/catalog-changes/refresh',json={},headers=self.headers).status_code,403)
    def test_early_infeasible_and_failure_request_measured_without_sensitive_data(self):
        req=deepcopy(self.req);req['preferences']['hardFreeDays']=[0,1,2,3,4]
        response=self.client.post('/api/journey/recommend',json=req);self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['plans'],[])
        req['goalCredits']=2;self.assertEqual(self.client.post('/api/journey/recommend',json=req).status_code,422)
        rows=self.client.get('/api/journey/observatory').json()['timings'];self.assertEqual(len(rows),2);self.assertEqual(rows[0]['status'],'error');self.assertEqual(rows[1]['status'],'infeasible')
        self.assertNotIn('courseIds',dumps(rows));self.assertNotIn('text',dumps(rows))


if __name__=='__main__':unittest.main()
