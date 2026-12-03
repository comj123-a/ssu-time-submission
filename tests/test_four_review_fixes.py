"""Fictional regression cases for evening, scope freshness, name spacing and partial grades."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.engine import evaluate
from backend.app.journey import recommend_journey
from backend.app.academic_constraints import history_status, academic_warnings
from backend.app.main import app
from backend.app.prepared_data import engine_catalog
from backend.app.data_contracts import parse_catalog
from backend.app.school_catalog import major_catalog_stale, stale_catalog
from backend.app.storage import COOKIE
from tests.test_school_catalog import SchoolTests, fixture
from tests.test_prepared_data import catalog_data


class EveningTests(unittest.TestCase):
    def test_prepared_catalog_evening_and_midnight_end_allowed_weekend_not(self):
        value=catalog_data()
        sections=value['courses'][0]['sections']
        sections[0]['meetings']=[{'day':0,'start':1080,'end':1245}]
        sections[1]['meetings']=[{'day':5,'start':600,'end':675}]
        prepared=engine_catalog(parse_catalog(json.dumps(value)))
        self.assertEqual(len(prepared[0]['sections']),1)
        self.assertEqual(prepared[0]['sections'][0]['meetings'][0]['end'],1245)
        sections[0]['meetings']=[{'day':4,'start':1380,'end':1440}]
        self.assertEqual(len(engine_catalog(parse_catalog(json.dumps(value)))[0]['sections']),1)

    def test_early_and_late_scores_distinguish_evening_sections(self):
        course={'id':'night','name':'가상 저녁','category':'전공선택','credits':3,'eligible':True,
            'sections':[{'id':f's{i}','professor':'가상 교수','division':str(i),'features':{},
                'meetings':[{'day':0,'start':start,'end':start+75}]} for i,start in enumerate([1080,1170])]}
        lookup={s['id']:course for s in course['sections']}
        for mode in ['early','late']:
            scores=[evaluate([s],lookup,{'timeMode':mode})['objectives'][2] for s in course['sections']]
            if mode=='early':self.assertGreater(scores[0],scores[1])
            else:self.assertLess(scores[0],scores[1])
        req={'courseIds':['night'],'goalCredits':3,'pins':{},'distribution':'any',
            'preferences':{'timeMode':'late'},'general':{'autoAdd':False,'keywords':'','priorityCategory':'any','excludedCourseIds':[]}}
        result=recommend_journey(req,[course],18)
        self.assertTrue(result['plans'])
        self.assertTrue(any(p['sections'][0]['id']=='s1' for p in result['plans']))


class FourFixSchoolTests(SchoolTests):
    def old_major_new_general(self):
        data=deepcopy(self.load())
        old=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
        for block in data['scopes'].values():block['meta']['capturedAt']=old
        with self.store.connection(write=True) as db:
            db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',(json.dumps(data),self.owner))
        general=fixture();general['items']=general['items'][2:]
        general['meta'].update(scope='optional',option='가상 교양 영역')
        with patch('backend.app.school_catalog.fetch_scope',return_value=general):
            self.school.load(self.current,2026,'2','optional','가상 교양 영역')
        return self.school.candidates(self.current)

    def test_general_timestamp_does_not_hide_old_major_and_refresh_keeps_general(self):
        data=self.old_major_new_general()
        self.assertFalse(stale_catalog(data))
        self.assertTrue(major_catalog_stale(data))
        self.scope_mock.reset_mock()
        result=self.school.prepare_major(self.current,year=2026,term='2')
        self.scope_mock.assert_called_once()
        self.assertFalse(major_catalog_stale(result))
        self.assertTrue(any(b['meta']['scope']=='optional' for b in result['scopes'].values()))

    def test_bootstrap_signals_stale_major_even_with_recent_general(self):
        self.old_major_new_general()
        with patch('backend.app.main.store',return_value=self.store),TestClient(app) as client:
            client.cookies.set(COOKIE,self.token)
            self.assertTrue(client.get('/api/journey/bootstrap').json()['schoolCatalog']['stale'])

    def test_failed_major_refresh_preserves_all_old_scopes(self):
        before=self.old_major_new_general()
        with patch('backend.app.school_catalog.fetch_scope',side_effect=ValueError('fictional failure')):
            with self.assertRaises(ValueError):self.school.prepare_major(self.current,year=2026,term='2')
        self.assertEqual(before,self.school.candidates(self.current))

    def test_spacing_matches_cached_subject_without_school_request(self):
        self.load()
        with patch('backend.app.school_catalog.search_courses',side_effect=AssertionError('no school query')):
            for name in ['가상과목','가 상 과 목','가상\t과목','가상 과목']:
                self.assertTrue(self.school.search_subject(self.current,name)['found'])

    def test_spacing_matches_returned_subject_and_shares_negative_cache(self):
        self.load();new=fixture();new['items']=new['items'][:1]
        new['items'][0].update(id='f'*24,code='2234567801',name='가상 누락 과목')
        with patch('backend.app.school_catalog.search_courses',return_value=new) as fetch:
            self.assertTrue(self.school.search_subject(self.current,'가상누락과목')['found'])
            self.assertTrue(self.school.search_subject(self.current,'가상 누락 과목')['found'])
            self.assertEqual(fetch.call_count,1)
        empty=fixture();empty['items']=[]
        with patch('backend.app.school_catalog.search_courses',return_value=empty) as fetch:
            self.school.search_subject(self.current,'없는과목')
            self.assertTrue(self.school.search_subject(self.current,'없는 과목')['cached'])
            self.assertEqual(fetch.call_count,1)

    def test_school_evening_supported_but_saturday_and_sunday_not(self):
        value=fixture()
        for row in value['items'][:2]:row['scheduleText']='화 목 18:00-19:15 (가상 강의실)'
        with patch('backend.app.school_catalog.fetch_scope',return_value=value):self.load()
        view=self.school.views(self.current)[0][0]
        self.assertTrue(view['eligible']);self.assertTrue(all(s['supported'] for s in view['sections']))
        for weekday in ['토','일']:
            for row in value['items'][:2]:row['scheduleText']=weekday+' 18:00-19:15'
            with patch('backend.app.school_catalog.fetch_scope',return_value=value):self.load()
            self.assertFalse(self.school.views(self.current)[0][0]['eligible'])

    def test_unknown_grades_are_not_reported_as_no_history_and_api_warns(self):
        self.load()
        view=self.school.views(self.current)[0][0]
        self.assertEqual(view['completionStatus'],'unknown')
        self.assertFalse(view['hasGradeRecord'])
        with patch('backend.app.main.store',return_value=self.store),TestClient(app) as client:
            client.cookies.set(COOKIE,self.token)
            boot=client.get('/api/journey/bootstrap').json()
            self.assertEqual(boot['gradeLookupStatus'],'unknown')
            self.assertIn('다시 로그인',boot['academicWarnings'][0])
            request={'courseIds':[view['id']],'goalCredits':3,'preferences':{},
                'general':{'autoAdd':False}}
            answer=client.post('/api/journey/recommend',json=request).json()
            self.assertEqual(answer['meta']['gradeLookupStatus'],'unknown')
            self.assertTrue(answer['meta']['academicWarnings'])
            self.assertIn('성적 조회 미완료',answer['meta']['warning'])
        self.assertTrue(view['eligible'])  # Unknown is never fabricated as a completed course.


class GradeWarningTests(unittest.TestCase):
    def test_fresh_empty_transcript_is_distinct_from_unavailable(self):
        course={'code':'FAKE','name':'가상 과목'}
        self.assertEqual(history_status({},course),'unknown')
        snapshot={'sourceStatus':{'grades':'fresh'},'completedCourses':[]}
        self.assertEqual(history_status(snapshot,course),'none')
        self.assertEqual(academic_warnings(snapshot),[])


def load_tests(loader, standard, pattern):
    suite=unittest.TestSuite()
    for cls in [EveningTests,FourFixSchoolTests,GradeWarningTests]:
        for name in cls.__dict__:
            if name.startswith('test_'):suite.addTest(cls(name))
    return suite
