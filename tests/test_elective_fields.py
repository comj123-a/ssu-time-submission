"""Fictional native categories/name search + auth contracts; no school network."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from backend.app.academic import LoginGate
from backend.app.engine import RecommendationError
from backend.app.journey import recommend_journey
from backend.app.main import app, JourneyRequest, GeneralPreparationRequest
from backend.app.school_catalog import SchoolStore
from backend.app.storage import Store, COOKIE
from tests.test_school_catalog import fixture, SNAPSHOT


class ElectiveFieldsTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/'fictional.sqlite3')
        self.token,_=self.store.create_session('usaint',{**deepcopy(SNAPSHOT),'admissionYear':2024,'maxCredits':18})
        self.current=self.store.session(self.token);self.school=SchoolStore(self.store)
        self.options={'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],
            'optional':['전체',"['15이전]과학",'[‘23이후]과학','[‘23이후]사회','[‘23이후]스포츠'],
            'required':['가상 교필'],'year':2026,'semester':'2'}
        self.option_patch=patch('backend.app.school_catalog.fetch_options',return_value=self.options)
        self.option_patch.start();self.addCleanup(self.option_patch.stop)
        major=fixture();major['items']=major['items'][:2]
        with patch('backend.app.school_catalog.fetch_scope',return_value=major):
            self.school.load(self.current,2026,'2','major',None)

    def fetch(self, options, scope, option):
        value=fixture();value['items']=value['items'][2:]
        index=options['optional'].index(option)
        value['items'][0].update(id=f'elective-{index}',code=f'888800{index:02}01',name=f'가상 {option} 과목')
        value['meta'].update(scope=scope,option=option)
        return value

    def test_native_fields_cohort_filtered_explicit_selection_cached_no_required(self):
        self.assertEqual(self.school.elective_options(self.current)['fields'],self.options['optional'][2:])
        with patch('backend.app.school_catalog.fetch_scope',side_effect=self.fetch) as fetch:
            result=self.school.prepare_general(self.current,'',fields=self.options['optional'][2:])
            self.school.prepare_general(self.current,'',fields=self.options['optional'][2:])
            self.assertEqual(fetch.call_count,3)
            self.assertTrue(all(call.args[1]=='optional' for call in fetch.call_args_list))
        self.assertEqual(len(result['generalScopes']),3)
        before=deepcopy(result)
        with patch('backend.app.school_catalog.fetch_scope',side_effect=AssertionError('must not fetch')):
            for fields in (['invented'],["['15이전]과학"],['전체'],['[‘23이후]과학']*2):
                with self.assertRaises(ValueError): self.school.prepare_general(self.current,'',fields=fields)
        self.assertEqual(before,self.school.candidates(self.current))

    def test_field_changes_preserve_direct_course_but_remove_automatic_permission(self):
        with patch('backend.app.school_catalog.fetch_scope',side_effect=self.fetch):
            self.school.prepare_general(self.current,'',fields=['[‘23이후]과학'])
            catalog=self.school.planning_context(self.current)['catalog']
            major=next(c for c in catalog if c['category'].startswith('전공'))
            science=next(c for c in catalog if c['category']=='교양선택')
            self.school.prepare_general(self.current,'',fields=['[‘23이후]사회'])
        context=self.school.planning_context(self.current)
        science=next(c for c in context['catalog'] if c['id']==science['id'])
        self.assertTrue(science['eligible']);self.assertTrue(science['sections'])
        self.assertFalse(any(s['autoEligible'] for s in science['sections']))
        req={'courseIds':[major['id'],science['id']],'pins':{},'preferences':{},'goalCredits':5,'distribution':'any',
            'general':{'autoAdd':False,'keywords':'','fields':['[‘23이후]사회'],'priorityCategory':'any','excludedCourseIds':[]}}
        self.assertTrue(recommend_journey(req,context['catalog'],18)['plans'])
        req['courseIds']=[major['id']];req['general']['autoAdd']=True
        with self.assertRaises(RecommendationError):
            recommend_journey(req,context['catalog'],18,validated_plan_id='|'.join(sorted([major['sections'][0]['id'],science['sections'][0]['id']])))

    def test_search_only_electives_normalizes_name_and_does_not_enable_auto(self):
        value=self.fetch(self.options,'optional','[‘23이후]과학')
        value['items'][0]['name']='가상 생활 과학'
        excluded=deepcopy(value['items'][0]);excluded.update(id='required-result',code='9999000101',category='교필')
        value['items'].append(excluded)
        with patch('backend.app.school_catalog.search_courses',return_value=value) as fetch:
            result=self.school.search_elective(self.current,'가상생활과학')
            self.assertTrue(result['found'])
            self.assertTrue(self.school.search_elective(self.current,'가상 생활 과학')['cached'])
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(fetch.call_args.args[:3],(2026,'2','course'))
        context=self.school.planning_context(self.current)
        elective=next(c for c in context['catalog'] if c['category']=='교양선택')
        self.assertTrue(elective['eligible']);self.assertFalse(any(s['autoEligible'] for s in elective['sections']))
        self.assertFalse(any(c['category']=='교양필수' for c in context['catalog']))
        self.assertEqual({b['meta']['scope'] for b in self.school.candidates(self.current)['scopes'].values()},{'major','elective-search'})

    def test_search_negative_cache_namespace_owner_binding_and_failure_preserves(self):
        empty=fixture();empty['items']=[]
        with patch('backend.app.school_catalog.search_courses',return_value=empty) as fetch:
            self.school.search_subject(self.current,'없는 과목')
            self.school.search_elective(self.current,'없는과목')
            self.school.search_elective(self.current,'없는 과목')
            self.assertEqual(fetch.call_count,2)
        before=self.school.candidates(self.current)
        bad=fixture();bad['meta']['limited']=True
        with patch('backend.app.school_catalog.search_courses',return_value=bad):
            with self.assertRaises(ValueError): self.school.search_elective(self.current,'너무 넓은 과목')
        self.assertEqual(before,self.school.candidates(self.current))
        token,_=self.store.create_session('usaint',SNAPSHOT)
        with self.assertRaises(ValueError): self.school.search_elective(self.store.session(token),'없는 과목')

    def test_schema_fields_strict_unique_and_bounded(self):
        for fields in (['x']*2,['x']*4,[''],['x'*201],[42]):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError): JourneyRequest(courseIds=['one'],goalCredits=3,general={'fields':fields})
                with self.assertRaises(ValueError): GeneralPreparationRequest(fields=fields)

    def test_api_school_auth_csrf_origin_and_sanitized_errors(self):
        with patch('backend.app.main.store',return_value=self.store),patch('backend.app.main.school_gate',LoginGate(100)),TestClient(app) as client:
            for route,body in (('elective-options',{}),('search-electives',{'query':'생활과학'})):
                url='/api/journey/'+route
                self.assertEqual(client.post(url,json=body).status_code,401)
            client.cookies.set(COOKIE,self.token)
            self.assertEqual(client.post('/api/journey/elective-options',json={}).status_code,403)
            headers={'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
            self.assertEqual(client.post('/api/journey/elective-options',json={},headers=headers).json()['fields'],self.options['optional'][2:])
            with patch('backend.app.school_catalog.SchoolStore.search_elective',side_effect=ValueError('PRIVATE NATIVE ERROR')):
                response=client.post('/api/journey/search-electives',json={'query':'과목 이름'},headers=headers)
                self.assertEqual(response.status_code,503);self.assertNotIn('PRIVATE',response.text)
            self.assertEqual(client.post('/api/journey/elective-options',json={},headers={**headers,'Origin':'https://evil.invalid'}).status_code,403)
            client.post('/api/auth/demo',json={})
            headers={'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
            self.assertEqual(client.post('/api/journey/elective-options',json={},headers=headers).status_code,403)
