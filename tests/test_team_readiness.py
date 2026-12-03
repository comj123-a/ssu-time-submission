"""Team-readiness checks: fictional cases, bounded workloads and disposable sessions."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app,database
from backend.app.academic import LoginGate
from backend.app.reviews import analyze_reviews, rule_votes
from backend.app.review_embeddings import SbertEmbedder
from backend.app.school_catalog import school_schedule,normalize_catalog
from backend.app.sample_data import CATALOG
from backend.app.storage import Store,COOKIE
from scripts.audit_public_catalog import audit
from scripts.benchmark_journey import fixture,checked_run
from tests.test_school_catalog import fixture as public_fixture


class ReviewBoundaryTests(unittest.TestCase):
    def test_negated_descriptors_are_not_positive_evidence(self):
        for text,feature in [('학점은 안 후해요.','grading'),('학점은 안후해요.','grading'),
            ('시험은 안 쉬워요.','exam'),('시험은 안쉬워요.','exam'),
            ('수업은 안 어려워요.','difficulty'),('출석은 안 엄격해요.','attendance'),
            ('분위기는 안 조용해요.','atmosphere')]:
            with self.subTest(text=text):
                a=analyze_reviews([{'id':'fake','sectionId':'ds-A','text':text}],CATALOG)
                self.assertIsNone(a['profiles']['ds-A']['features'][feature])
    def test_semantic_fallback_must_not_encode_unsupported_negations(self):
        model=object.__new__(SbertEmbedder)
        with patch.object(model,'vector',side_effect=AssertionError('negation must abstain')):
            for text,feature in [('학점은 안후해요.','grading'),('시험은 안쉬워요.','exam'),
                ('수업은 안어려워요.','difficulty')]:self.assertEqual(model.vote(text,feature),[])
    def test_teamwork_conjugation_and_supported_negation_still_work(self):
        self.assertEqual(rule_votes('팀플은 안 해요.','teamwork')[0][0]['value'],.1)
        self.assertEqual(rule_votes('팀플은 안해요.','teamwork')[0][0]['value'],.1)
        self.assertEqual(rule_votes('과제가 많지 않아요.','assignment')[0][0]['value'],.1)
    def test_conflicting_professors_stay_separate_and_conflicting_one_professor_is_unknown(self):
        rows=[{'id':'fake-1','sectionId':'ds-A','text':'과제가 적어요.'},
            {'id':'fake-2','sectionId':'ds-B','text':'과제가 많아요.'}]
        a=analyze_reviews(rows,CATALOG)
        self.assertEqual(a['profiles']['ds-A']['features']['assignment'],.1)
        self.assertEqual(a['profiles']['ds-B']['features']['assignment'],.9)
        rows.append({'id':'fake-3','sectionId':'ds-A','text':'과제가 많아요.'})
        a=analyze_reviews(rows,CATALOG)
        self.assertEqual(a['profiles']['ds-A']['featureProfiles']['assignment']['status'],'mixed')
        self.assertIsNone(a['profiles']['ds-A']['features']['assignment'])


class PublicAuditTests(unittest.TestCase):
    def data(self):return {'term':{'year':2026,'semester':'2'},'scopes':{'fake':public_fixture()}}
    def test_public_rows_accounted_for_with_no_academic_fields(self):
        d=self.data();before=deepcopy(d);report=audit(d)
        self.assertTrue(report['ok']);self.assertTrue(report['rowsAccountedFor'])
        self.assertEqual(report['rawRows'],3);self.assertEqual(report['weekdaySupported'],3)
        self.assertEqual(d,before)
        for name in ('user_id','snapshot','grades','name','department'):self.assertNotIn(name,report)
    def test_mismatched_credits_and_cross_scope_identity_conflict_reported(self):
        d=self.data();d['scopes']['fake']['items'][0]['credits']=6
        other=deepcopy(d['scopes']['fake']);other['items'][0]['credits']=3
        d['scopes']['other']=other
        report=audit(d);self.assertFalse(report['ok']);self.assertEqual(report['conflictingIdentities'],1)
        d['scopes'].pop('other');self.assertEqual(audit(d)['creditFieldMismatches'],1)
    def test_unknown_weekend_evening_and_excluded_have_distinct_counts(self):
        d=self.data();rows=d['scopes']['fake']['items']
        rows[0]['scheduleText']='토 09:00-10:15';rows[1]['scheduleText']='금 23:00-24:00'
        rows[2]['scheduleText']='온라인'
        report=audit(d);self.assertTrue(report['ok'])
        self.assertEqual((report['weekend'],report['eveningSupported'],report['unknownSchedule']),(1,1,1))
    def test_schedule_whitespace_and_clock_boundaries(self):
        for separator in [' ','\t','\u00a0']:
            self.assertEqual(len(school_schedule(f'월요일{separator}수요일 09:00–10:15 (가상 실습실 (A))')),2)
        for bad in ['월 23:30-24:01','월 24:00-24:00','월 25:00-26:00','월 수 09:00-10:15\n수 10:00-11:00']:
            with self.assertRaises(ValueError):school_schedule(bad)


class ScaleTests(unittest.TestCase):
    def test_large_limited_returns_valid_plans_not_false_infeasibility(self):
        req,courses=fixture()
        result=checked_run('fake-scale',req,courses,max_nodes=300,max_seconds=10)
        self.assertEqual(result['status'],'limited');self.assertTrue(result['plans'])
        self.assertLessEqual(result['nodes'],300)
    def test_locked_conflict_never_discards_course_or_lock(self):
        req,courses=fixture();req['pins']={courses[0]['id']:courses[0]['sections'][0]['id']}
        req['preferences']['blockedTimes']=[{'day':0,'start':540,'end':1440}]
        result=checked_run('fake-conflict',req,courses,max_nodes=300,max_seconds=10)
        self.assertEqual(result['status'],'infeasible');self.assertEqual(result['plans'],0)


class SessionFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'fake.sqlite3'),
            'SSU_ENABLE_USAINT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0'})
        self.env.start();database.cache_clear()
        self.gate=patch('backend.app.main.journey_gate',LoginGate(100));self.gate.start()
        self.login=patch('backend.app.main.login_gate',LoginGate(100));self.login.start()
        self.client=TestClient(app);self.client.post('/api/auth/demo',json={})
        self.headers={'X-SSU-CSRF':self.client.get('/api/auth/me').json()['csrf']}
        self.req={'courseIds':['data-structures'],'goalCredits':3,'general':{'autoAdd':False}}
    def tearDown(self):
        self.client.close();database.cache_clear();self.login.stop();self.gate.stop();self.env.stop();self.temp.cleanup()
    def test_expired_session_rejects_recommend_save_and_restore(self):
        answer=self.client.post('/api/journey/recommend',json=self.req).json()
        store=database(os.environ['SSU_DATABASE_PATH'])
        with store.connection(write=True) as db:db.execute('UPDATE sessions SET expires=0')
        for method,url,body in [('post','/api/journey/recommend',self.req),('get','/api/journey/preferences',None),
            ('post','/api/journey/plans',{'requestId':'f'*32,'request':self.req,'planId':answer['plans'][0]['id'],
                'name':'가상 저장','dataVersion':answer['meta']['dataVersion']})]:
            response=getattr(self.client,method)(url,**({'json':body,'headers':self.headers} if body else {}))
            self.assertEqual(response.status_code,401)
    def test_same_host_synthetic_cookie_is_isolated_from_school_cookie(self):
        from backend.app.main import session_cookie
        with patch.dict(os.environ,{'SSU_SYNTHETIC_REVIEW_DEMO':'1'}):self.assertNotEqual(session_cookie(),COOKIE)
        with patch.dict(os.environ,{'SSU_SYNTHETIC_REVIEW_DEMO':'0'}):self.assertEqual(session_cookie(),COOKIE)
    def test_failed_login_does_not_destroy_existing_session_or_leak_exception(self):
        from backend.app.academic import AcademicUnavailable
        old=self.client.get('/api/auth/me').json()['user']['id']
        with patch('backend.app.main.fetch_academic',side_effect=AcademicUnavailable('PRIVATE_NATIVE_TEST')):
            response=self.client.post('/api/auth/usaint',json={'studentId':'20260001','password':'FAKE_ONLY'})
        self.assertNotEqual(response.status_code,200)
        self.assertNotIn('FAKE_ONLY',response.text);self.assertNotIn('PRIVATE_NATIVE_TEST',response.text)
        self.assertEqual(self.client.get('/api/auth/me').json()['user']['id'],old)
    def test_unexpected_adapter_failure_is_redacted(self):
        with patch('backend.app.main.fetch_academic',side_effect=RuntimeError('FAKE_ONLY PRIVATE_NATIVE_TEST')):
            response=self.client.post('/api/auth/usaint',json={'studentId':'20260001','password':'FAKE_ONLY'})
        self.assertEqual(response.status_code,503)
        self.assertNotIn('FAKE_ONLY',response.text);self.assertNotIn('PRIVATE_NATIVE_TEST',response.text)

if __name__=='__main__':unittest.main()
