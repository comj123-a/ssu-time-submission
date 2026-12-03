"""Fictional academic conditions, exact lookups and independent recommendation checks."""
from copy import deepcopy
import json
import os
import tempfile
from pathlib import Path
import unittest
from datetime import datetime,timedelta,timezone
from itertools import product
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.academic_constraints import history_status
from backend.app.course_lookup import CatalogUnavailable
from backend.app.main import app, JourneyRequest
from backend.app.prepared_data import PreparedStore
from backend.app.journey import recommend_journey
from backend.app.school_catalog import target_assessment,stale_catalog
from backend.app.storage import COOKIE,Store
from tests.test_school_catalog import SchoolTests, fixture
from tests.test_prepared_data import PreparedTests, catalog_data, policy_data, SNAPSHOT
from backend.app.engine import evaluate, conflicts
from tests.test_journey_search import fixtures


class CatalogRepairTests(SchoolTests):
    # Inherit setup helpers, not all parent tests: loader below ignores inherited names.
    def test_uncertain_failed_stale_and_wrong_code_history_are_not_completion(self):
        course={'code':'12345678','name':'가상 과목'}
        base={'sourceStatus':{'grades':'fresh'},'completedCourses':[{'code':'1234567801','name':'가상 과목','status':'completed'}]}
        self.assertEqual(history_status(base,course),'completed')
        for change in ('uncertain','failed','stale','wrong-code','name-only'):
            value=deepcopy(base)
            if change=='uncertain':value['completedCourses'][0]['status']='성적 기록 · 이수 판정 추가 확인'
            if change=='failed':value['completedCourses'][0]['status']='미이수'
            if change=='stale':value['sourceStatus']['grades']='unknown'
            if change=='wrong-code':value['completedCourses'][0]['code']='99999999'
            if change=='name-only':value['completedCourses'][0].pop('code')
            self.assertNotEqual(history_status(value,course),'completed')

    def test_explicit_completion_blocks_search_and_planning_not_merely_history(self):
        self.current['snapshot'].update(sourceStatus={'grades':'fresh'},completedCourses=[
            {'code':'1234567801','name':'가상 과목','status':'completed'}])
        self.load()
        views,_=self.school.views(self.current)
        self.assertFalse(views[0]['eligible'])
        self.assertEqual(views[0]['completionStatus'],'completed')
        self.assertFalse(self.school.planning_context(self.current)['catalog'][0]['eligible'])

    def test_grade_ranges_restricted_mismatch_and_unrestricted_unknown(self):
        for text in ('1,2학년 (대상외수강제한)','1~2학년 (대상외수강제한)','1학년 및 2학년 (대상외수강제한)'):
            self.assertEqual(target_assessment(text,3)[0],'blocked')
            self.assertEqual(target_assessment(text,2)[0],'review')
        self.assertEqual(target_assessment('전체학년, 2학년 우선 (대상외수강제한)',3)[0],'review')

    def test_major_current_term_switches_atomically_and_does_not_reuse_old_term(self):
        before=self.load()
        with patch('backend.app.school_catalog.current_term',return_value={'year':2027,'semester':'1'}):
            with patch('backend.app.school_catalog.fetch_scope',side_effect=CatalogUnavailable('fictional')):
                with self.assertRaises(CatalogUnavailable):self.school.prepare_major(self.current)
            self.assertEqual(self.school.candidates(self.current),before)
            changed=self.school.prepare_major(self.current)
        self.assertEqual(changed['term'],{'year':2027,'semester':'1'})

    def test_multi_major_scopes_atomic_and_explicit_refresh_removes_withdrawn(self):
        options={**self.options,'majors':['가상 A','가상 B']}
        def fetched(options,scope,choice):
            value=fixture();value['items']=deepcopy(value['items'][:1]);value['meta'].update(scope=scope,option=choice)
            if choice=='가상 B':
                value['items'][0].update(id='b'*24,code='2234567801',name='가상 B 과목')
            return value
        with patch.object(self.school,'options',return_value=options),patch('backend.app.school_catalog.fetch_scope',side_effect=fetched):
            first=self.school.prepare_major(self.current,year=2026,term='2',refresh=True)
        self.assertEqual(len(first['courses']),2)
        options['majors']=['가상 A']
        with patch.object(self.school,'options',return_value=options),patch('backend.app.school_catalog.fetch_scope',side_effect=fetched):
            second=self.school.prepare_major(self.current,year=2026,term='2',refresh=True)
        self.assertEqual(len(second['courses']),1)

    def test_name_search_exact_department_only_preserves_selected_major_and_cache(self):
        before=self.load();result=fixture();result['items']=result['items'][:1]
        result['items'][0].update(id='d'*24,code='3234567801',name='가상 누락 과목')
        foreign=deepcopy(result['items'][0]);foreign.update(id='e'*24,code='4234567801',department='다른 학과')
        result['items'].append(foreign)
        with patch('backend.app.school_catalog.search_courses',return_value=result) as lookup:
            answer=self.school.search_subject(self.current,'가상 누락')
            again=self.school.search_subject(self.current,'가상 누락')
        lookup.assert_called_once_with(2026,'2','course','가상 누락')
        self.assertTrue(answer['found']);self.assertTrue(again['cached'])
        after=self.school.candidates(self.current)
        self.assertTrue(set(c['id'] for c in before['courses']).issubset(c['id'] for c in after['courses']))
        self.assertFalse(any(c['department']=='다른 학과' for c in after['courses']))

    def test_missing_query_cached_but_failure_and_truncated_result_do_not_change_data(self):
        before=self.load();empty=fixture();empty['items']=[]
        with patch('backend.app.school_catalog.search_courses',return_value=empty) as lookup:
            self.assertFalse(self.school.search_subject(self.current,'없는 과목')['found'])
            self.assertTrue(self.school.search_subject(self.current,'없는 과목')['cached'])
        lookup.assert_called_once()
        truncated=fixture();truncated['meta']['limited']=True
        for failure in (CatalogUnavailable('fictional'),truncated):
            with patch('backend.app.school_catalog.search_courses',**({'side_effect':failure} if isinstance(failure,Exception) else {'return_value':failure})):
                with self.assertRaises((CatalogUnavailable,ValueError)):self.school.search_subject(self.current,'새 검색')
        self.assertEqual(self.school.candidates(self.current),before)

    def test_search_route_auth_csrf_query_schema_and_school_source_separation(self):
        self.load()
        with patch('backend.app.main.store',return_value=self.store),patch('backend.app.main.school_gate',LoginGate(100)),TestClient(app) as client:
            self.assertEqual(client.post('/api/journey/search-subjects',json={'query':'가상 과목'}).status_code,401)
            client.cookies.set(COOKIE,self.token)
            self.assertEqual(client.post('/api/journey/search-subjects',json={'query':'가상 과목'}).status_code,403)
            client.headers['X-SSU-CSRF']=client.get('/api/auth/me').json()['csrf']
            self.assertEqual(client.post('/api/journey/search-subjects',json={'query':'가상 과목'}).status_code,200)
            self.assertEqual(client.post('/api/journey/search-subjects',json={'query':'과'}).status_code,422)
            self.assertEqual(client.post('/api/journey/search-subjects',json={'query':'가상','professor':'X'}).status_code,422)
            self.assertEqual(client.post('/api/journey/prepare-major',json={'year':2027}).status_code,422)

    def test_confirmed_retake_exception_does_not_make_normal_planning_completed_course_eligible(self):
        self.current['snapshot'].update(sourceStatus={'grades':'fresh'},completedCourses=[
            {'code':'12345678','name':'가상 과목','status':'completed'}])
        self.load();views,data=self.school.views(self.current);cid=views[0]['id']
        with self.assertRaises(ValueError):self.school.confirm(self.current,data['version'],[cid],18,consent=True)
        self.school.confirm(self.current,data['version'],[cid],18,consent=True,retakes=True)
        self.assertTrue(self.school.context(self.current)['catalog'][0]['eligible'])
        self.assertFalse(self.school.planning_context(self.current)['catalog'][0]['eligible'])

    def test_session_expiry_keeps_saved_conditions_and_same_verified_identity_restores_owner(self):
        token,owner=self.store.create_session('usaint',self.current['snapshot'],transient_student_id='20260042')
        PreparedStore(self.store).save_preferences(owner,{'fixtureOnly':True})
        with self.store.connection(write=True) as db:db.execute('UPDATE sessions SET expires=0 WHERE user_id=?',(owner,))
        with patch('backend.app.main.store',return_value=self.store),TestClient(app) as client:
            client.cookies.set(COOKIE,token)
            self.assertEqual(client.get('/api/journey/preferences').status_code,401)
        restored,again=self.store.create_session('usaint',self.current['snapshot'],transient_student_id='20260042')
        self.assertEqual(owner,again)
        self.assertEqual(PreparedStore(self.store).preferences(again),{'fixtureOnly':True})
        self.store.logout(restored)
        self.assertIsNone(self.store.session(restored))
        self.assertEqual(PreparedStore(self.store).preferences(again),{'fixtureOnly':True})

    def test_subject_query_cache_is_owner_snapshot_term_bound_and_delete_cascades(self):
        self.load();empty=fixture();empty['items']=[]
        with patch('backend.app.school_catalog.search_courses',return_value=empty) as lookup:
            self.school.search_subject(self.current,'없는 과목')
            changed=deepcopy(self.current);changed['snapshot']['grade']=3
            with self.assertRaises(ValueError):self.school.search_subject(changed,'없는 과목')
            lookup.assert_called_once()
        self.store.delete_user(self.owner)
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM school_subject_queries').fetchone()[0],0)

    def test_stale_offering_cache_refreshes_same_term_without_discarding_on_failure(self):
        original=self.load()
        self.assertFalse(stale_catalog(original))
        older=deepcopy(original);older['capturedAt']=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
        with self.store.connection(write=True) as db:
            db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',(json.dumps(older),self.owner))
        self.assertTrue(stale_catalog(older))
        with patch('backend.app.school_catalog.fetch_scope',side_effect=CatalogUnavailable('fake')):
            with self.assertRaises(CatalogUnavailable):self.school.prepare_major(self.current,year=2026,term='2')
        self.assertEqual(self.school.candidates(self.current),older)
        newer=self.school.prepare_major(self.current,year=2026,term='2')
        self.assertFalse(stale_catalog(newer))
        self.assertTrue(stale_catalog({'capturedAt':'not-a-date'}))

    def test_refresh_clears_old_negative_query_cache(self):
        self.load();empty=fixture();empty['items']=[]
        with patch('backend.app.school_catalog.search_courses',return_value=empty) as lookup:
            self.school.search_subject(self.current,'없는 과목')
            self.school.prepare_major(self.current,year=2026,term='2',refresh=True)
            self.school.search_subject(self.current,'없는 과목')
        self.assertEqual(lookup.call_count,2)

    def test_invalid_known_limit_does_not_prevent_explicit_confirmed_limit(self):
        from backend.app.academic_planning import AcademicPlanningStore
        self.current['snapshot']['maxCredits']=0
        settings=AcademicPlanningStore(self.store)
        self.assertEqual(settings.limit(self.current,{'year':2026,'semester':'2'})['kind'],'unknown')
        self.assertEqual(settings.set_limit(self.current,{'year':2026,'semester':'2'},19)['userLimit'],19)

    def test_same_host_demo_and_school_cookies_do_not_replace_or_logout_each_other(self):
        from backend.app.synthetic_review_demo import ROOT
        (ROOT/'artifacts').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT/'artifacts') as folder,TestClient(app) as client:
            demo=Store(Path(folder)/'synthetic-review-cookie.sqlite3')
            client.cookies.set(COOKIE,self.token)
            with patch.dict(os.environ,{'SSU_SYNTHETIC_REVIEW_DEMO':'0'}),patch('backend.app.main.store',return_value=self.store):
                me=client.get('/api/auth/me').json()
                self.assertEqual(me['user']['id'],self.owner)
                normal_csrf=me['csrf']
            with patch.dict(os.environ,{'SSU_SYNTHETIC_REVIEW_DEMO':'1'}),patch('backend.app.main.store',return_value=demo):
                self.assertEqual(client.post('/api/auth/demo',json={}).status_code,200)
                self.assertEqual(client.cookies.get(COOKIE),self.token)
                self.assertTrue(client.cookies.get(COOKIE+'_synthetic'))
                me=client.get('/api/auth/me').json()
                self.assertEqual(me['user']['mode'],'sample')
                self.assertNotEqual(me['user']['id'],self.owner)
                self.assertEqual(client.post('/api/auth/logout',json={},headers={'X-SSU-CSRF':normal_csrf}).status_code,403)
                self.assertEqual(client.post('/api/auth/logout',json={},headers={'X-SSU-CSRF':me['csrf']}).status_code,200)
            with patch.dict(os.environ,{'SSU_SYNTHETIC_REVIEW_DEMO':'0'}),patch('backend.app.main.store',return_value=self.store):
                self.assertEqual(client.get('/api/auth/me').json()['user']['id'],self.owner)


class ReviewedAcademicRuleTests(PreparedTests):
    def setup_policy(self):
        self.catalog=catalog_data(non_synthetic=True)
        self.import_catalog()
        token,owner=self.store.create_session('usaint',SNAPSHOT)
        return owner,self.store.session(token),policy_data(self.catalog)

    def test_prerequisites_use_verified_completion_not_current_selection_and_do_not_grant_retake(self):
        owner,current,policy=self.setup_policy()
        policy['prerequisites']=[{'courseCode':'FAKE001','requiredCourseCodes':['OLD101'],'mode':'all','source':'가상 검수 근거'}]
        self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertFalse(self.prepared.context(current)['catalog'][0]['eligible'])
        policy['completedCourseCodes']=['OLD101']
        self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertTrue(self.prepared.context(current)['catalog'][0]['eligible'])
        policy['completedCourseCodes'].append('FAKE001')
        self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertFalse(self.prepared.context(current)['catalog'][0]['eligible'])
        policy['retakeAllowedCodes']=['FAKE001']
        self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertTrue(self.prepared.context(current)['catalog'][0]['eligible'])

    def test_prerequisite_any_mode_and_duplicate_or_self_rule_rejected(self):
        owner,current,policy=self.setup_policy()
        rule={'courseCode':'FAKE001','requiredCourseCodes':['OLD101','OLD102'],'mode':'any','source':'가상 근거'}
        policy.update(prerequisites=[rule],completedCourseCodes=['OLD102'])
        self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertTrue(self.prepared.context(current)['catalog'][0]['eligible'])
        for mode in ('duplicate','self','unknown'):
            value=deepcopy(policy)
            if mode=='duplicate':value['prerequisites'].append(deepcopy(rule))
            if mode=='self':value['prerequisites'][0]['requiredCourseCodes']=['FAKE001']
            if mode=='unknown':value['prerequisites'][0]['courseCode']='NOT_CURRENT'
            with self.assertRaises(ValueError):self.prepared.bind_policy(owner,json.dumps(value))

    def test_required_group_and_area_mapping_only_accept_exact_general_categories(self):
        owner,current,policy=self.setup_policy()
        policy['requiredCourseGroups']={'FAKE001':'교필군'}
        with self.assertRaises(ValueError):self.prepared.bind_policy(owner,json.dumps(policy))
        policy['requiredCourseGroups']={}
        policy['generalDiversity']={'requiredCount':3,'completedAreas':['문화'], 'courseAreas':{'FAKE001':'사회'},'source':'가상 검수'}
        with self.assertRaises(ValueError):self.prepared.bind_policy(owner,json.dumps(policy))
        policy['generalDiversity']['courseAreas']={'FAKE002':'사회'}
        self.prepared.bind_policy(owner,json.dumps(policy))
        ctx=self.prepared.context(current)
        self.assertEqual(ctx['graduationDiversity']['requiredCount'],3)
        self.assertFalse(ctx['meta']['eligibilityVerifiedBySchool'])
        self.assertFalse(ctx['graduationDiversity']['sourceVerified'])

    def test_completed_required_group_block_and_exact_course_retake_exception(self):
        self.catalog=catalog_data(non_synthetic=True)
        self.catalog['courses'][1]['category']='교양필수';self.import_catalog()
        token,owner=self.store.create_session('usaint',SNAPSHOT)
        policy=policy_data(self.catalog)
        policy.update(requiredCourseGroups={'FAKE002':'가상 군'},completedRequiredGroups=['가상 군'])
        self.prepared.bind_policy(owner,json.dumps(policy));current=self.store.session(token)
        self.assertFalse(self.prepared.context(current)['catalog'][1]['eligible'])
        policy.update(completedCourseCodes=['FAKE002'],retakeAllowedCodes=['FAKE002'])
        self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertTrue(self.prepared.context(current)['catalog'][1]['eligible'])

    def test_general_diversity_counts_unique_new_areas_not_credits_or_existing_area(self):
        major={'id':'major','name':'가상 전공','code':'M','category':'전공선택','credits':3,'eligible':True,
               'sections':[{'id':'major-s','professor':'가상 교수','division':'1','features':None,'meetings':[{'day':0,'start':540,'end':600}]}]}
        courses=[major]
        for cid,day in [('same-1',1),('same-2',2),('new',2)]:
            c=deepcopy(major);c.update(id=cid,code=cid,category='교양선택',credits=2)
            c['sections'][0].update(id=cid+'-s',meetings=[{'day':day,'start':540,'end':600}]);courses.append(c)
        mapping={'requiredCount':3,'completedAreas':['문화'],'courseAreas':{'same-1':'사회','same-2':'사회','new':'과학'}}
        request=JourneyRequest.model_validate({'courseIds':['major'],'goalCredits':7,'general':{'autoAdd':True}}).model_dump()
        answer=recommend_journey(request,courses,18,graduation_diversity=mapping)
        p=answer['plans'][0]
        self.assertEqual(set(p['addedCourseIds']),{'same-1','new'})
        self.assertEqual(p['graduationAreaProgress']['remainingCount'],0)
        self.assertEqual(p['credits'],7)
        self.assertFalse(p['graduationAreaProgress']['sourceVerified'])

    def test_reviewed_policy_limit_cannot_be_ineffectively_overwritten_by_live_limit_api(self):
        owner,current,policy=self.setup_policy()
        self.prepared.bind_policy(owner,json.dumps(policy))
        with patch('backend.app.main.store',return_value=self.store),TestClient(app) as client:
            # Synthetic local session only; no native authentication.
            token,_=self.store.create_session('usaint',SNAPSHOT)
            with self.store.connection(write=True) as db:
                import hashlib
                db.execute('UPDATE sessions SET user_id=? WHERE token_hash=?',(owner,hashlib.sha256(token.encode()).hexdigest()))
            client.cookies.set(COOKIE,token)
            headers={'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
            response=client.post('/api/journey/academic-limit',headers=headers,json={'maxCredits':20,'confirmed':True})
            self.assertEqual(response.status_code,409)


class RecommendationPropertyTests(unittest.TestCase):
    def test_independent_exhaustive_priority_oracle_over_60_fictional_requests(self):
        weights={'balanced':(.45,.25,.15,.10),'taste':(.70,.10,.10,.05),'lifestyle':(.20,.45,.20,.10)}
        for seed in range(20):
            for priority,w in weights.items():
                req,courses=fixtures(seed)
                req['preferences']['priority']=priority
                req['preferences']['targets']['assignment']['weight']=1 if seed%2 else 3
                req['preferences']['targets']['assignment']['value']=.1 if seed%2 else .9
                req['preferences']['timeMode']='early' if seed%2 else 'late'
                if seed%3==0:req['preferences']['hardFreeDays']=[4]
                lookup={s['id']:c for c in courses for s in c['sections']}
                groups=[]
                for c in courses:
                    valid=[s for s in c['sections'] if not any(m['day'] in req['preferences'].get('hardFreeDays',[]) for m in s['meetings'])]
                    groups.append(valid if c['id'] in req['courseIds'] else [None,*valid])
                feasible=[]
                for combo in product(*groups):
                    chosen=[s for s in combo if s]
                    if any(conflicts(s,chosen[:i]) for i,s in enumerate(chosen)):continue
                    p=evaluate(chosen,lookup,req['preferences'])
                    credits=sum(lookup[s['id']]['credits'] for s in chosen)
                    feasible.append((credits,p))
                answer=recommend_journey(req,courses,18,max_seconds=10)
                with self.subTest(seed=seed,priority=priority):
                    self.assertEqual(bool(answer['plans']),bool(feasible))
                    if not feasible:continue
                    max_credits=max(c for c,_ in feasible)
                    winner=max((p for c,p in feasible if c==max_credits),key=lambda p:(sum(x*y for x,y in zip(w,p['objectives'])),p['objectives'][0],-p['metrics']['gapMinutes'],p['id']))
                    self.assertEqual(answer['plans'][0]['id'],winner['id'])
                    self.assertEqual(answer['plans'][0]['credits'],max_credits)

    def test_importance_flip_changes_winner_without_changing_courses_or_constraints(self):
        req,courses=fixtures(1)
        courses=courses[:1];req.update(courseIds=['c0'],goalCredits=2)
        req['general']['autoAdd']=False
        for s in courses[0]['sections']:s['meetings']=[{'day':0,'start':540,'end':600}]
        courses[0]['sections'][0]['features']={'assignment':.1,'teamwork':.9}
        courses[0]['sections'][1]['features']={'assignment':.9,'teamwork':.1}
        req['preferences'].update(priority='taste',timeMode='any',targets={'assignment':{'value':.1,'weight':3},'teamwork':{'value':.1,'weight':1}})
        first=recommend_journey(req,courses,18)
        req['preferences']['targets']['assignment']['weight']=1
        req['preferences']['targets']['teamwork']['weight']=3
        second=recommend_journey(req,courses,18)
        self.assertEqual(first['plans'][0]['id'],'c0-s0')
        self.assertEqual(second['plans'][0]['id'],'c0-s1')


def load_tests(loader, standard, pattern):
    suite=unittest.TestSuite()
    for cls in (CatalogRepairTests,ReviewedAcademicRuleTests,RecommendationPropertyTests):
        # Parent suites are already discovered in their own files.
        for name in cls.__dict__:
            if name.startswith('test_'):suite.addTest(cls(name))
    return suite
