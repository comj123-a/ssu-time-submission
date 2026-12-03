"""Fictional grade buckets and schedule regressions; no school login or account reads."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from backend.app.usaint_python import completion_status, read_profile
from backend.app.academic_constraints import history_status
from backend.app.engine import RecommendationError
from backend.app.journey import recommend_journey
from backend.app.journey_conflicts import conflict_core
from backend.app.school_catalog import school_schedule, SCHEDULE_PARSER
from tests.test_usaint_python import fake_api
from tests.test_school_catalog import SchoolTests, fixture


def cycle_fixture():
    times = [
        [[(0,720,795),(2,720,795)]],
        [[(2,720,795),(4,810,885)],[(2,810,885),(4,720,795)]],
        [[(4,720,795),(4,810,885)],[(4,900,975),(4,990,1065)]],
        [[(4,630,705),(4,720,795)],[(4,900,975),(4,990,1065)]],
        [[(1,540,615)]],
    ]
    courses = [{'id':f'c{i}','name':f'가상 과목 {i}','category':'전공선택','credits':3,'eligible':True,
        'sections':[{'id':f'c{i}-s{j}','professor':'가상 교수','division':str(j),'features':{},
            'meetings':[{'day':d,'start':a,'end':b} for d,a,b in meetings]} for j,meetings in enumerate(choices)]}
        for i,choices in enumerate(times)]
    request={'courseIds':[c['id'] for c in courses],'goalCredits':15,'pins':{},'distribution':'any',
        'preferences':{},'general':{'autoAdd':False,'keywords':'','priorityCategory':'any','excludedCourseIds':[]}}
    return request,courses


class CompletionTests(unittest.TestCase):
    def test_only_final_passing_marks_and_positive_credit_complete(self):
        for mark in ['A+','A0','A','B+','B0','B','C+','C0','C','D+','D0','D','P',' p ']:
            with self.subTest(mark=mark):self.assertEqual(completion_status(mark,'3.0'),'completed')
        for mark in ['F','NP','U',' f ']:
            self.assertEqual(completion_status(mark,3),'미이수')
        for mark in ['',None,[],True,'수강중','미입력','PASS','A+ 예정','4.5','-']:
            self.assertNotEqual(completion_status(mark,3),'completed')
        for credits in [None,True,0,-1,'unknown',float('nan')]:
            self.assertNotEqual(completion_status('A+',credits),'completed')

    def test_passing_attempt_beats_old_failure_but_names_and_stale_do_not(self):
        course={'code':'12345678','name':'가상 수업'}
        snapshot={'sourceStatus':{'grades':'fresh'},'completedCourses':[
            {'code':'1234567801','name':'가상 수업','status':'미이수'},
            {'code':'1234567802','name':'가상 수업','status':'completed'}]}
        self.assertEqual(history_status(snapshot,course),'completed')
        snapshot['sourceStatus']['grades']='unknown'
        self.assertEqual(history_status(snapshot,course),'uncertain')
        snapshot['sourceStatus']['grades']='fresh'
        snapshot['completedCourses'][1]['code']='87654321'
        self.assertEqual(history_status(snapshot,course),'not-completed')

    def test_adapter_keeps_pending_and_failed_distinct_and_does_not_export_marks(self):
        api,_,_,grades,_,_=fake_api()
        grades.grades_by_classification.return_value.grades.extend([
            NS(course_code='PENDING',course_name='가상 수강 중',credits='3',classification='전공',grade=''),
            NS(course_code='PASS',course_name='가상 통과',credits='1',classification='교양',grade='P')])
        value=asyncio.run(read_profile(api,'FAKE_ID','FAKE_PASSWORD'))
        statuses=[r['status'] for r in value['completedCourses']]
        self.assertEqual(statuses,['completed','미이수','성적 기록 · 이수 판정 추가 확인','completed'])
        self.assertTrue(all('grade' not in r for r in value['completedCourses']))
        self.assertNotIn('FAKE_PASSWORD',json.dumps(value))


class ScheduleTests(unittest.TestCase):
    def test_multi_day_same_clock_expands_and_nested_room_is_ignored(self):
        self.assertEqual(school_schedule('화 목 12:00-13:15 (가상 건물 (실습실)-가상 교수)'),[
            {'day':1,'start':720,'end':795},{'day':3,'start':720,'end':795}])
        self.assertEqual(len(school_schedule('월요일 수요일 09:00~10:15\n금 15:00-16:15')),3)

    def test_invalid_group_or_overlap_is_not_a_free_time_section(self):
        for value in ['화 화 12:00-13:15','화 목 1,2교시','화 목 24:30-25:00','화 목 12:00-13:15 garbage',
                      '화 목 12:00-13:15 (가상 (실습실)','화 목 12:00-13:15\n목 12:30-14:00']:
            with self.subTest(value=value),self.assertRaises(ValueError):school_schedule(value)

    def test_true_four_course_cycle_and_no_stale_hard_free_day(self):
        request,courses=cycle_fixture()
        self.assertFalse(recommend_journey(request,courses,18)['plans'])
        answer=recommend_journey(request,courses,18)
        self.assertEqual(answer['meta']['status'],'infeasible')
        self.assertEqual({c['id'] for c in answer['meta']['conflictCore']['courses']},{'c0','c1','c2','c3'})
        self.assertTrue(answer['meta']['conflictCore']['minimal'])
        for cid in ['c0','c1','c2','c3']:
            removed={**request,'courseIds':[c['id'] for c in courses if c['id']!=cid]}
            self.assertTrue(recommend_journey(removed,courses,18)['plans'])
        # A correctly parsed extra weekday section repairs the former false conflict.
        courses[3]['sections'].append({'id':'weekday','division':'3','professor':'가상 교수','features':{},
            'meetings':school_schedule('화 목 15:00-16:15')})
        blocked={**request,'preferences':{'hardFreeDays':[0]}}
        self.assertFalse(recommend_journey(blocked,courses,18)['plans'])
        cleared={**request,'preferences':{'hardFreeDays':[],'preferredFreeDays':[]}}
        self.assertTrue(recommend_journey(cleared,courses,18)['plans'])
        self.assertEqual(recommend_journey(cleared,courses,18)['meta']['status'],'complete')

    def test_search_limit_does_not_claim_conflict_proven(self):
        request,courses=cycle_fixture()
        # A DFS visit budget cannot prove infeasibility. CP-SAT may prove this
        # tiny contradiction without enumerating any candidate; tested separately.
        answer=recommend_journey(request,courses,18,max_nodes=1,solver='legacy')
        self.assertEqual(answer['meta']['status'],'limited')
        self.assertIsNone(answer['meta']['conflictCore'])

    def test_diagnostic_timeout_retains_known_full_set_not_fake_minimality(self):
        _,courses=cycle_fixture()
        groups=[(c,c['sections']) for c in courses]
        value=conflict_core(groups,max_nodes=0)
        self.assertFalse(value['minimal'])
        self.assertEqual(len(value['courses']),5)


class StoredSchoolScheduleTests(SchoolTests):
    def test_old_cache_reparsed_without_fetch_or_database_overwrite(self):
        data=fixture();data['items'][0]['scheduleText']='화 목 12:00-13:15 (가상 실습실)'
        with patch('backend.app.school_catalog.fetch_scope',return_value=data):value=self.load()
        section=value['courses'][0]['sections'][0]
        self.assertEqual(len(section['meetings']),2)
        old=deepcopy(value);old.pop('scheduleParser');old['version']='legacy-version'
        old['courses'][0]['sections'][0].update(meetings=[],delivery='unknown')
        raw=json.dumps(old)
        with self.store.connection(write=True) as db:
            db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',(raw,self.owner))
        self.scope_mock.reset_mock()
        repaired=self.school.candidates(self.current)
        self.assertEqual(repaired['scheduleParser'],SCHEDULE_PARSER)
        self.assertNotEqual(repaired['version'],'legacy-version')
        self.assertEqual(len(repaired['courses'][0]['sections'][0]['meetings']),2)
        self.assertEqual(repaired['capturedAt'],old['capturedAt'])
        self.scope_mock.assert_not_called()
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT data FROM school_candidates').fetchone()[0],raw)

    def test_passing_transcript_prevents_backend_recommendation_tampering(self):
        self.current['snapshot'].update(sourceStatus={'grades':'fresh'},completedCourses=[
            {'code':'1234567801','name':'가상 과목','status':'completed'}])
        self.load()
        context=self.school.planning_context(self.current)
        course=next(c for c in context['catalog'] if c['code']=='12345678')
        self.assertFalse(course['eligible'])
        request={'courseIds':[course['id']],'goalCredits':3,'pins':{},'distribution':'any',
            'preferences':{},'general':{'autoAdd':False,'keywords':'','priorityCategory':'any','excludedCourseIds':[]}}
        with self.assertRaises(RecommendationError):recommend_journey(request,context['catalog'],18)


def load_tests(loader, standard, pattern):
    # Reuse SchoolTests setup without executing its inherited tests again.
    suite=unittest.TestSuite()
    for cls in [CompletionTests,ScheduleTests,StoredSchoolScheduleTests]:
        for name in cls.__dict__:
            if name.startswith('test_'):suite.addTest(cls(name))
    return suite
