"""Fictional bindings/temporary DB only; never calls school or uses real academic records."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
from fastapi.testclient import TestClient

from backend.app.academic import LoginGate
from backend.app.main import app, database
from backend.app.school_catalog import (SchoolStore, school_schedule, target_assessment, normalize_catalog,
    read_options, read_scope, fetch_scope, fetch_options, elective_scopes)
from backend.app.course_lookup import normalize_lectures, CatalogUnavailable
from backend.app.storage import Store, COOKIE

SNAPSHOT = {'mode':'usaint','name':'가짜 학생','department':'가상 학과','grade':2,'academicConnected':True,
    'maxCredits':None,'completedCourses':[], 'requirements':[], 'graduation':{'completed':10,'required':100}}


def fixture():
    rows = [NS(code=f'12345678{i:02}', name='가상 과목', division=None, professor=f'가상 교수 {i}',
        department='가상 학과', category='전선-가상 학과', time_points='3/3',
        schedule_room=f'{"월" if i==1 else "화"} 09:00-10:15 (가상 건물 101(실습실)-가상 교수)', target='전체학년 가상 학과') for i in (1,2)]
    rows.append(NS(code='1234567901',name='가상 교양',division=None,professor='가상 교수',department='교양',
        category='교선',time_points='2/2',schedule_room='수 13:00-14:15 (가상 건물)',target='전체'))
    value=normalize_lectures(rows,2026,'2')
    value['meta'].update(scope='major',option='가상 전공')
    return value


class SchoolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name)/'test.sqlite3')
        self.token,self.owner=self.store.create_session('usaint',SNAPSHOT)
        self.current=self.store.session(self.token)
        self.school=SchoolStore(self.store)
        self.options={'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],
            'optional':['가상 교양 영역'],'required':['가상 필수'],'year':2026,'semester':'2'}
        self.options_patch=patch('backend.app.school_catalog.fetch_options',return_value=self.options)
        self.scope_patch=patch('backend.app.school_catalog.fetch_scope',return_value=fixture())
        self.options_mock=self.options_patch.start();self.scope_mock=self.scope_patch.start()
    def tearDown(self):
        self.scope_patch.stop();self.options_patch.stop();self.temp.cleanup()
    def load(self):
        return self.school.load(self.current,2026,'2','major',None)

    def test_nested_room_clock_parser_and_unsupported_formats(self):
        self.assertEqual(school_schedule('월 09:00-10:15 (가상 101(실습실)-교수)\n수 15:00~16:15 (건물)')[0],{'day':0,'start':540,'end':615})
        for text in ('월 1,2교시','월 09:00-10:00 bad','월 09:00-10:00 (실습실','월 09:00-10:00 (a) (b)',
                     '월 09:00-10:00 (a))','월 09:00-10:00\n월 09:30-10:30','온라인'):
            with self.subTest(text=text), self.assertRaises(ValueError):school_schedule(text)

    def test_only_explicit_grade_restriction_blocks_other_targets_require_review(self):
        self.assertEqual(target_assessment('1학년 가상 학과 (대상외수강제한)',2)[0],'blocked')
        for target in ('1학년 가상 학과','1,2학년 (대상외수강제한)','전체','미확인','선수과목 필요','2학년 (대상외수강제한)'):
            self.assertEqual(target_assessment(target,2)[0],'review')

    def test_subject_grouping_exact_metadata_and_native_codes_preserved(self):
        courses,excluded=normalize_catalog(fixture()['items'],{'year':2026,'semester':'2'})
        self.assertEqual(len(courses),2);self.assertEqual(excluded,[])
        self.assertEqual(courses[0]['category'],'전공선택')
        self.assertEqual(courses[0]['code'],'12345678')
        self.assertEqual([s['lectureCode'] for s in courses[0]['sections']],['1234567801','1234567802'])
        self.assertEqual([s['division'] for s in courses[0]['sections']],['01','02'])
        changed=deepcopy(fixture()['items']);changed[1]['name']='다른 가상 과목'
        self.assertEqual(len(normalize_catalog(changed,{'year':2026,'semester':'2'})[0]),3)

    def test_views_unknown_and_out_of_grid_never_fabricated(self):
        data=fixture();data['items'][0]['scheduleText']='';data['items'][1]['targetText']='1학년 (대상외수강제한)'
        with patch('backend.app.school_catalog.fetch_scope',return_value=data):self.load()
        views,_=self.school.views(self.current)
        self.assertFalse(views[0]['eligible']);self.assertTrue(views[1]['eligible'])
        self.assertTrue(all(s['eligibility']['status']=='unknown' for c in views for s in c['sections']))

    def test_consent_versions_and_confirmed_candidates_required_for_planning(self):
        data=self.load();views,_=self.school.views(self.current)
        self.assertIsNone(self.school.context(self.current))
        cid=views[0]['id']
        for version,consent in ((data['version'],False),('a'*64,True)):
            with self.assertRaises(ValueError):self.school.confirm(self.current,version,[cid],18,consent=consent)
        self.school.confirm(self.current,data['version'],[cid],18,consent=True)
        context=self.school.context(self.current)
        self.assertEqual(context['creditLimit'],18)
        self.assertFalse(context['meta']['embeddingsConnected']);self.assertTrue(context['meta']['planningOnly'])
        self.assertFalse(context['meta']['eligibilityVerifiedBySchool'])
        self.assertEqual(sum(c['eligible'] for c in context['catalog']),1)
        self.assertTrue(all(s['features'] is None for c in context['catalog'] for s in c['sections']))

    def test_snapshot_and_account_isolation_and_delete(self):
        self.load();changed=deepcopy(self.current);changed['snapshot']['grade']=3
        self.assertIsNone(self.school.candidates(changed))
        other_token,_=self.store.create_session('usaint',SNAPSHOT)
        self.assertIsNone(self.school.candidates(self.store.session(other_token)))
        self.store.delete_user(self.owner)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM school_candidates').fetchone()[0],0)

    def test_grades_are_history_not_automatic_completion_and_need_retake_review(self):
        self.current['snapshot']['completedCourses']=[{'name':'가상 과목','code':'12345678','status':'성적 기록 · 이수 판정 추가 확인'}]
        self.load();views,data=self.school.views(self.current);self.assertTrue(views[0]['hasGradeRecord'])
        with self.assertRaises(ValueError):self.school.confirm(self.current,data['version'],[views[0]['id']],18,consent=True)
        self.school.confirm(self.current,data['version'],[views[0]['id']],18,consent=True,retakes=True)

    def test_options_cache_and_changed_catalog_invalidates_confirmation(self):
        data=self.load();self.school.options(self.current,2026,'2');self.options_mock.assert_called_once()
        views,_=self.school.views(self.current);self.school.confirm(self.current,data['version'],[views[0]['id']],18,consent=True)
        changed=fixture();changed['items'][0]['scheduleText']='목 09:00-10:15 (가상)'
        with patch('backend.app.school_catalog.fetch_scope',return_value=changed):self.load()
        self.assertIsNone(self.school.context(self.current))

    def test_school_fetch_error_keeps_old_catalog_and_redacts_native_errors(self):
        self.load();before=self.school.candidates(self.current)
        with patch('backend.app.school_catalog.fetch_scope',side_effect=CatalogUnavailable('가상 오류')),self.assertRaises(CatalogUnavailable):self.load()
        self.assertEqual(before,self.school.candidates(self.current))

    def test_api_auth_csrf_source_separation_and_computation(self):
        with patch('backend.app.main.store',return_value=self.store),patch('backend.app.main.school_gate',LoginGate(100)),TestClient(app) as client:
            body={'year':2026,'semester':'2','scope':'major','storageConsent':True}
            self.assertEqual(client.post('/api/journey/school/load',json=body).status_code,401)
            client.cookies.set(COOKIE,self.token)
            self.assertEqual(client.post('/api/journey/school/load',json=body).status_code,403)
            client.headers['X-SSU-CSRF']=client.get('/api/auth/me').json()['csrf']
            self.assertEqual(client.post('/api/journey/school/load',json={**body,'storageConsent':False}).status_code,422)
            self.assertEqual(client.post('/api/journey/school/load',json={**body,'password':'PRIVATE_SECRET'}).status_code,422)
            self.assertEqual(client.post('/api/journey/school/load',json=body).status_code,200)
            boot=client.get('/api/journey/bootstrap').json()
            self.assertTrue(boot['ready']);self.assertEqual(len(boot['catalog']),2)
            cid=boot['catalog'][0]['id']
            request={'courseIds':[cid],'goalCredits':3,'general':{'autoAdd':False},'preferences':{}}
            response=client.post('/api/journey/recommend',json=request)
            self.assertEqual(response.status_code,200)
            self.assertFalse(response.json()['meta']['studentConfirmed'])
            self.assertFalse(response.json()['meta']['creditLimitConfirmed'])
            with self.store.connection() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM school_confirmations').fetchone()[0],0)
            confirmed=client.post('/api/journey/school/confirm',json={'dataVersion':boot['dataVersion'],
                'courseIds':[cid],'maxCredits':18,'consent':True})
            self.assertEqual(confirmed.status_code,200)
            answer=client.post('/api/journey/recommend',json=request).json()
            self.assertEqual(answer['plans'][0]['credits'],3)
            self.assertTrue(answer['meta']['planningOnly']);self.assertFalse(answer['meta']['sample'])
            self.assertFalse(answer['meta']['embeddingsConnected'])
            self.assertTrue(all(s['courseId']==cid for p in answer['plans'] for s in p['sections']))

    def test_unknown_scope_rejected_before_native_construction(self):
        with patch('backend.app.school_catalog.school_enabled'),patch('backend.app.school_catalog.load_api') as loader:
            with self.assertRaises(ValueError):fetch_scope(self.options,'optional','NOT_A_SCHOOL_CATEGORY')
            loader.assert_not_called()

    def test_simple_planning_does_not_turn_technical_cap_into_school_limit(self):
        self.load();ctx=self.school.planning_context(self.current)
        self.assertEqual(ctx['creditLimit'],30)
        self.assertFalse(ctx['meta']['studentConfirmed']);self.assertFalse(ctx['meta']['creditLimitConfirmed'])
        self.assertFalse(ctx['meta']['eligibilityVerifiedBySchool'])
        self.assertIn('개인 학교 한도 미확인',ctx['meta']['creditLimitSource'])
        self.current['snapshot']['maxCredits']=18
        self.load();ctx=self.school.planning_context(self.current)
        self.assertEqual(ctx['creditLimit'],18);self.assertTrue(ctx['meta']['creditLimitConfirmed'])

    def test_simple_planning_keeps_uncertain_history_without_claiming_retake_verification(self):
        self.current['snapshot']['completedCourses']=[{'name':'가상 과목','code':'12345678','status':'성적 기록 · 이수 판정 추가 확인'}]
        self.load();ctx=self.school.planning_context(self.current)
        self.assertTrue(ctx['catalog'][0]['eligible']);self.assertTrue(ctx['catalog'][1]['eligible'])
        self.assertEqual(ctx['catalog'][0]['completionStatus'],'uncertain')
        self.assertFalse(ctx['meta']['eligibilityVerifiedBySchool'])

    def test_general_retrieval_is_later_bounded_cached_and_not_graduation_mapping(self):
        self.load()
        def fetched(options, scope, option):
            data=fixture();data['meta'].update(scope=scope,option=option);return data
        with patch('backend.app.school_catalog.fetch_scope',side_effect=fetched) as fetch:
            self.school.prepare_general(self.current,'심리');self.school.prepare_general(self.current,'심리')
            self.assertEqual(fetch.call_count,1)
        self.assertEqual(self.school.planning_context(self.current)['graduationAreas'],[])

    def test_native_category_retrieval_uses_latest_scopes_not_all_cohort_labels(self):
        names=["전체","['15이전]문학과예술","[‘23이후]인간·언어","[‘23이후]문화·예술","[‘23이후]사회·정치·경제","[‘23이후]과학·기술"]
        selected=elective_scopes(names,'영화 경제')
        self.assertEqual(len(selected),2)
        self.assertTrue(all('23이후' in value for value in selected))
        self.assertEqual(set(selected),{'[‘23이후]문화·예술','[‘23이후]사회·정치·경제'})

    def test_general_skips_zero_remaining_and_rejects_invalid_selection_before_fetch(self):
        self.load();cid=self.school.candidates(self.current)['courses'][0]['id']
        self.scope_mock.reset_mock();self.options_mock.reset_mock()
        before=self.school.candidates(self.current)
        self.assertEqual(self.school.prepare_general(self.current,'심리',course_ids=[cid],goal_credits=3),before)
        for ids,goal in (([cid],None),(None,5),([cid,cid],6),(['missing'],6),([cid],2),([cid],31),([cid],True)):
            with self.subTest(ids=ids,goal=goal),self.assertRaises(ValueError):
                self.school.prepare_general(self.current,'심리',course_ids=ids,goal_credits=goal)
        self.scope_mock.assert_not_called();self.options_mock.assert_not_called()
        self.assertEqual(before,self.school.candidates(self.current))

    def test_failed_second_general_scope_preserves_entire_previous_catalog(self):
        self.load();before=self.school.candidates(self.current)
        options={**self.options,'optional':['문화 예술','사회 경제']}
        first=fixture();first['meta'].update(scope='optional',option='문화 예술')
        with patch.object(self.school,'options',return_value=options),patch(
            'backend.app.school_catalog.fetch_scope',side_effect=[first,CatalogUnavailable('가상 실패')]) as fetch:
            with self.assertRaises(CatalogUnavailable):self.school.prepare_general(self.current,'영화 경제')
            self.assertEqual(fetch.call_count,2)
        self.assertEqual(before,self.school.candidates(self.current))

    def test_changed_interest_activates_only_current_cached_scopes_and_keeps_major(self):
        self.load();major=self.school.planning_context(self.current)['catalog'][0]
        options={**self.options,'optional':['인간 언어','문화 예술','사회 경제','과학 기술']}
        def fetched(options,scope,option):
            value=fixture();value['items']=value['items'][2:]
            index=options['optional'].index(option)
            value['items'][0].update(id=f'fictional-general-{index}',code=f'223456{index:02}01',name=f'가상 교양 {option}')
            value['meta'].update(scope=scope,option=option);return value
        with patch.object(self.school,'options',return_value=options),patch(
            'backend.app.school_catalog.fetch_scope',side_effect=fetched) as fetch:
            a=self.school.prepare_general(self.current,'영화 경제',course_ids=[major['id']],goal_credits=5)
            b=self.school.prepare_general(self.current,'과학 글쓰기',course_ids=[major['id']],goal_credits=5)
            self.assertNotEqual(a['version'],b['version'])
            count=fetch.call_count
            again=self.school.prepare_general(self.current,'과학 글쓰기',course_ids=[major['id']],goal_credits=5)
            self.assertEqual(fetch.call_count,count);self.assertEqual(again['version'],b['version'])
        context=self.school.planning_context(self.current)
        active=[c for c in context['catalog'] if c['category']=='교양선택' and any(s['autoEligible'] for s in c['sections'])]
        self.assertEqual({c['name'] for c in active},{'가상 교양 인간 언어','가상 교양 과학 기술'})
        cached=[c for c in context['catalog'] if c['category']=='교양선택' and not any(s['autoEligible'] for s in c['sections'])]
        # Inactive scopes remain directly selectable; they must not enter auto fill.
        self.assertTrue(cached);self.assertTrue(all(c['eligible'] and c['sections'] for c in cached))
        after=next(c for c in context['catalog'] if c['id']==major['id'])
        self.assertEqual(major,after);self.assertEqual(context['graduationAreas'],[])
        self.assertFalse(context['meta']['eligibilityVerifiedBySchool'])

    def test_native_cohort_labels_are_retrieval_only_and_do_not_mix_known_years(self):
        names=['전체',"['15이전]문학과예술","['16-'18]문화와예술","['19]인문학 문화",
            "['20, '21~'22]문학·예술",'[‘23이후]문화·예술']
        for year,label in ((2015,'15이전'),(2017,"16-'18"),(2019,'19'),(2021,"20, '21~'22"),(2024,'23이후')):
            with self.subTest(year=year):
                result=elective_scopes(names,'영화',year)
                self.assertEqual(len(result),1);self.assertIn(label,result[0])
        self.assertEqual(elective_scopes(["['15이전]문학과예술"],'영화',2024),[])

    def test_general_api_passes_selection_and_zero_credit_skip_without_native_call(self):
        self.load();cid=self.school.candidates(self.current)['courses'][0]['id'];self.scope_mock.reset_mock()
        with patch('backend.app.main.store',return_value=self.store),patch('backend.app.main.school_gate',LoginGate(100)),TestClient(app) as client:
            client.cookies.set(COOKIE,self.token);client.headers['X-SSU-CSRF']=client.get('/api/auth/me').json()['csrf']
            self.assertEqual(client.post('/api/journey/prepare-general',json={
                'keywords':'심리','courseIds':[cid],'goalCredits':3}).status_code,200)
            self.assertEqual(client.post('/api/journey/prepare-general',json={
                'keywords':'심리','courseIds':[cid],'goalCredits':True}).status_code,422)
            self.assertEqual(client.post('/api/journey/prepare-general',json={
                'keywords':'심리','courseIds':[cid]}).status_code,422)
        self.scope_mock.assert_not_called()

    def test_native_options_and_scope_use_anonymous_session_only(self):
        application=NS(collages=AsyncMock(return_value=['가상 대학']), departments=AsyncMock(return_value=['가상 학과']),
            majors=AsyncMock(return_value=['가상 전공']),optional_elective_categories=AsyncMock(return_value=['가상 교양 영역']),
            required_electives=AsyncMock(return_value=['가상 필수']),find_lectures=AsyncMock(return_value=[]))
        builder=NS(anonymous=Mock(return_value=object()),with_password=Mock(side_effect=AssertionError('No credentials')))
        category=NS(major=Mock(return_value='major'),optional_elective=Mock(return_value='optional'),required_elective=Mock(return_value='required'))
        api=NS(USaintSessionBuilder=Mock(return_value=builder),CourseScheduleApplicationBuilder=Mock(return_value=NS(build=AsyncMock(return_value=application))),
            LectureCategoryBuilder=Mock(return_value=category),SemesterType=NS(ONE='one',TWO='two'))
        options=asyncio.run(read_options(api,SNAPSHOT,2026,'2'))
        asyncio.run(read_scope(api,options,'major',None));builder.with_password.assert_not_called()
        category.major.assert_called_once_with('가상 대학','가상 학과','가상 전공')
        application.find_lectures.assert_awaited_once_with(2026,'two','major')


if __name__=='__main__':unittest.main()
