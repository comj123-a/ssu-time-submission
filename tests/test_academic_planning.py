"""Fictional audit rows and temporary SQLite only. No school sessions/real grades."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.academic_planning import AcademicPlanningStore, credit_requirements, graduation_plan
from backend.app.main import app, JourneyRequest
from backend.app.school_catalog import SchoolStore
from backend.app.storage import Store, COOKIE
from backend.app.journey import recommend_journey
from backend.app.engine import RecommendationError
from tests.test_school_catalog import fixture, SNAPSHOT


def snapshot():
    return {**deepcopy(SNAPSHOT),'admissionYear':2024,'sourceStatus':{'graduation':'fresh'},
        'graduation':{'required':133.,'completed':100.},'requirements':[
            {'name':'학부-교양필수 19','category':'교양필수','required':19.,'completed':17.,'unit':'unknown','satisfied':False},
            {'name':'학부-교양선택 9','category':'교양선택','required':9.,'completed':7.,'unit':'unknown','satisfied':False},
            {'name':'학부-졸업학점 133','category':'졸업필수 요건','required':133.,'completed':100.,'unit':'unknown','satisfied':False},
            {'name':'학부-채플 6','category':'채플','required':6.,'completed':3.,'unit':'count','satisfied':False},
            {'name':'Balance 3개 영역','category':'교양선택','required':3.,'completed':1.,'unit':'count','satisfied':False},
            {'name':'학부-졸업논문','category':'졸업필수 요건','required':None,'completed':None,'unit':'unknown','satisfied':False}]}


class AcademicPlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'test.sqlite3')
        self.token,self.owner=self.store.create_session('usaint',snapshot());self.current=self.store.session(self.token)
        self.school=SchoolStore(self.store);self.settings=AcademicPlanningStore(self.store)
        self.options={'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],
            'optional':['문화 예술','사회 경제'],'required':['[가상 A]가상 교필','[가상 B]가상 교필'],
            'year':2026,'semester':'2'}
        self.term={'year':2026,'semester':'2'}
        with patch('backend.app.school_catalog.fetch_options',return_value=self.options),patch(
            'backend.app.school_catalog.fetch_scope',return_value=fixture()):
            self.school.load(self.current,2026,'2','major',None)
    def tearDown(self):self.temp.cleanup()

    def test_only_credit_totals_recognized_without_count_conversion_or_sum(self):
        source=snapshot();before=deepcopy(source)
        rows=credit_requirements(source)
        self.assertEqual([r['name'] for r in rows],['교양필수','교양선택','졸업학점'])
        self.assertEqual([r['remainingCredits'] for r in rows],[2,2,33])
        self.assertEqual(source,before)
        plan=graduation_plan(source,self.school.planning_context(self.current)['catalog'])
        self.assertEqual(plan['totalRemainingCredits'],33)
        self.assertEqual(len(plan['graduationAreas']),2)
        self.assertFalse(plan['graduationFinalVerified']);self.assertFalse(plan['nonCreditAndAreaRulesVerified'])
        self.assertEqual(plan['unmappedRequirementCount'],3)

    def test_invalid_units_mismatched_labels_duplicates_and_stale_data_are_unknown(self):
        for mutation in ('count','name','duplicate','stale','nonfinite'):
            s=snapshot();r=s['requirements'][0]
            if mutation=='count':r['unit']='count'
            if mutation=='name':r['name']='학부-교양필수 20'
            if mutation=='duplicate':s['requirements'].append(deepcopy(r))
            if mutation=='stale':s['sourceStatus']['graduation']='unknown'
            if mutation=='nonfinite':r['completed']=float('nan')
            with self.subTest(mutation=mutation):self.assertFalse(any(r['name']=='교양필수' for r in credit_requirements(s)))

    def test_explicit_credit_units_and_zero_deficit_do_not_claim_all_requirements_met(self):
        s=snapshot();s['requirements'][0].update(name='가상 명시 학점 항목',unit='credits',completed=20.)
        rows=credit_requirements(s)
        self.assertEqual(rows[0]['remainingCredits'],0)
        self.assertFalse(rows[0]['auditSatisfied'])
        self.assertFalse(graduation_plan(s,[])['graduationFinalVerified'])

    def test_only_exact_eligible_categories_map_and_do_not_overlap(self):
        catalog=[{'id':'a','category':'교양필수','eligible':True},
            {'id':'b','category':'교양선택','eligible':True},
            {'id':'c','category':'교양선택','eligible':False},
            {'id':'d','category':'전공필수','eligible':True}]
        areas=graduation_plan(snapshot(),catalog)['graduationAreas']
        self.assertEqual([a['courseIds'] for a in areas],[['a'],['b']])

    def test_major_credit_totals_are_reported_not_summed_or_auto_added(self):
        s=snapshot();s['requirements'] += [
            {'name':'학부-전필+전선-가상전공 60','category':'전공','required':60.,'completed':20.,'unit':'unknown'},
            {'name':'학부-전필-가상전공 12','category':'전공','required':12.,'completed':6.,'unit':'unknown'},
            {'name':'학부-전기-가상전공(24-25) 15','category':'전공기초','required':15.,'completed':9.,'unit':'unknown'}]
        plan=graduation_plan(s,[])
        self.assertEqual(plan['totalRemainingCredits'],33)
        self.assertEqual({r['name']:r['remainingCredits'] for r in plan['creditRequirements'] if r['name'].startswith('전공')},
            {'전공필수·선택':40,'전공필수':6,'전공기초':6})
        self.assertEqual({a['name'] for a in plan['graduationAreas']},{'교양필수','교양선택'})

    def test_limit_is_private_snapshot_and_term_bound_and_delete_cascades(self):
        self.assertEqual(self.settings.limit(self.current,self.term)['kind'],'unknown')
        self.assertFalse(self.settings.limit(self.current,self.term)['confirmed'])
        limit=self.settings.set_limit(self.current,self.term,19)
        self.assertEqual(limit['kind'],'user-confirmed-school');self.assertEqual(limit['cap'],19)
        other_token,_=self.store.create_session('usaint',snapshot())
        self.assertEqual(self.settings.limit(self.store.session(other_token),self.term)['kind'],'unknown')
        changed=deepcopy(self.current);changed['snapshot']['grade']=3
        self.assertEqual(self.settings.limit(changed,self.term)['kind'],'unknown')
        self.assertEqual(self.settings.limit(self.current,{'year':2027,'semester':'1'})['kind'],'unknown')
        self.store.delete_user(self.owner)
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT count(*) FROM school_academic_limits').fetchone()[0],0)

    def test_bad_limits_and_known_school_override_rejected_reset_preserves_snapshot(self):
        for value in (True,0,31,19.5):
            with self.assertRaises(ValueError):self.settings.set_limit(self.current,self.term,value)
        self.current['snapshot']['maxCredits']=22
        with self.assertRaises(ValueError):self.settings.set_limit(self.current,self.term,19)
        self.assertEqual(self.settings.limit(self.current,self.term)['cap'],22)
        self.settings.set_limit(self.current,self.term,None)
        self.assertEqual(self.current['snapshot']['maxCredits'],22)

    def test_limit_changes_policy_not_catalog_or_official_eligibility(self):
        before=self.school.planning_context(self.current)
        self.settings.set_limit(self.current,self.term,19)
        after=self.school.planning_context(self.current)
        self.assertNotEqual(before['meta']['policyVersion'],after['meta']['policyVersion'])
        self.assertEqual(before['meta']['dataVersion'],after['meta']['dataVersion'])
        self.assertEqual(before['catalog'],after['catalog'])
        self.assertEqual(after['creditLimit'],19)
        self.assertFalse(after['meta']['studentConfirmed']);self.assertFalse(after['meta']['eligibilityVerifiedBySchool'])

    def test_prepare_optional_separately_from_explicit_required_with_atomic_failure(self):
        before=self.school.candidates(self.current);seen=[]
        def fetch(options,scope,option):
            seen.append((scope,option));value=fixture();value['meta'].update(scope=scope,option=option)
            value['items']=value['items'][2:]
            row=value['items'][0];row.update(id=f'fake-{len(seen)}',code=f'333333{len(seen):02}01',name=f'가상 교양 {len(seen)}',
                category='교필' if scope=='required' else '교선')
            return value
        cid=before['courses'][0]['id']
        with patch.object(self.school,'options',return_value=self.options),patch('backend.app.school_catalog.fetch_scope',side_effect=fetch):
            self.school.prepare_general(self.current,'영화 경제',course_ids=[cid],goal_credits=7)
        self.assertEqual([scope for scope,_ in seen],['optional','optional'])
        ctx=self.school.planning_context(self.current)
        self.assertFalse(next(a for a in ctx['graduationAreas'] if a['name']=='교양필수')['courseIds'])
        self.assertTrue(next(a for a in ctx['graduationAreas'] if a['name']=='교양선택')['courseIds'])
        self.assertTrue(any(c['id']==cid and c['eligible'] for c in ctx['catalog']))
        before=self.school.candidates(self.current)
        options={**self.options,'optional':['새 문화','새 사회']}
        with patch.object(self.school,'options',return_value=options),patch(
            'backend.app.school_catalog.fetch_scope',side_effect=[fixture(),ValueError('fictional failure')]):
            with self.assertRaises(ValueError):self.school.prepare_general(self.current,'영화')
        self.assertEqual(before,self.school.candidates(self.current))

    def test_api_csrf_confirmation_limit_enforcement_and_clear(self):
        with patch('backend.app.main.store',return_value=self.store),patch('backend.app.main.journey_gate',LoginGate(100)),TestClient(app) as client:
            self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':19,'confirmed':True}).status_code,401)
            client.cookies.set(COOKIE,self.token)
            self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':19,'confirmed':True}).status_code,403)
            client.headers['X-SSU-CSRF']=client.get('/api/auth/me').json()['csrf']
            self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':19}).status_code,422)
            self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':True,'confirmed':True}).status_code,422)
            self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':19,'confirmed':True}).status_code,200)
            boot=client.get('/api/journey/bootstrap').json()
            self.assertEqual(boot['student']['maxCredits'],19)
            self.assertEqual(boot['academicPlanning']['limit']['kind'],'user-confirmed-school')
            cid=next(c['id'] for c in boot['catalog'] if c['category'].startswith('전공'))
            response=client.post('/api/journey/recommend',json={'courseIds':[cid],'goalCredits':20,'general':{'autoAdd':False}})
            self.assertEqual(response.status_code,422)
            self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':None}).status_code,200)
            self.assertEqual(client.get('/api/journey/bootstrap').json()['academicPlanning']['limit']['kind'],'unknown')

    def test_required_groups_never_occupy_auto_pool_and_explicit_duplicates_rejected(self):
        major=deepcopy(self.school.planning_context(self.current)['catalog'][0])
        courses=[major]
        from backend.app.journey_candidates import MAX_ELECTIVE_COURSES
        duplicate_count=MAX_ELECTIVE_COURSES+2
        for i in range(duplicate_count+1):
            c=deepcopy(major);c.update(id=f'gen-{i:02}',name='가상 교필',category='교양필수',requiredGroup='가상 A' if i<duplicate_count else '가상 B')
            c['sections']=c['sections'][:1]
            c['sections'][0].update(id=f'gen-section-{i}',meetings=[{'day':2 if i<duplicate_count else 3,'start':720,'end':780}])
            courses.append(c)
        request=JourneyRequest.model_validate({'courseIds':[major['id']],'goalCredits':9,'general':{'autoAdd':True}}).model_dump()
        answer=recommend_journey(request,courses,19)
        self.assertFalse(answer['meta']['goalMatched']);self.assertFalse(answer['meta']['candidatePoolLimited'])
        self.assertEqual(answer['meta']['generalCandidateCount'],0)
        self.assertTrue(all(not p['addedCourseIds'] for p in answer['plans']))
        request['courseIds']=['gen-00','gen-01'];request['goalCredits']=6
        with self.assertRaises(RecommendationError):recommend_journey(request,courses,19)

    def test_required_credit_deficit_does_not_turn_required_courses_into_fillers(self):
        ctx=self.school.planning_context(self.current);major=ctx['catalog'][0]
        courses=[major]
        for cid,category in (('required','교양필수'),('optional','교양선택')):
            c=deepcopy(major);c.update(id=cid,category=category,credits=2)
            c['sections']=c['sections'][:1];c['sections'][0].update(id=cid,autoEligible=category=='교양선택',meetings=[{'day':2,'start':720,'end':780}])
            courses.append(c)
        request=JourneyRequest.model_validate({'courseIds':[major['id']],'goalCredits':5,'general':{'autoAdd':True}}).model_dump()
        result=recommend_journey(request,courses,19,graduation_areas=[{'name':'교양필수','remainingCredits':2,'courseIds':['required']}])
        self.assertEqual(result['plans'][0]['addedCourseIds'],['optional'])
        self.assertEqual(result['plans'][0]['graduationProgress'][0]['coveredCredits'],0)
        request['courseIds'].append('required')
        result=recommend_journey(request,courses,19,graduation_areas=[{'name':'교양필수','remainingCredits':2,'courseIds':['required']}])
        self.assertFalse(result['plans'][0]['addedCourseIds'])
        self.assertEqual(result['plans'][0]['graduationProgress'][0]['coveredCredits'],2)


if __name__=='__main__':unittest.main()
