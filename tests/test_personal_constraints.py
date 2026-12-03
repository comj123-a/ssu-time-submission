"""Fictional constraints only: no school sessions or real student DB."""
from copy import deepcopy
from itertools import product
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.engine import RecommendationError, overlap, recommend
from backend.app.journey import recommend_journey
from backend.app.main import app, database
from backend.app.sample_data import CATALOG
from tests.test_journey import payload


class PersonalConstraintTests(unittest.TestCase):
    def test_partial_day_blocks_apply_to_all_selected_and_auto_added_courses(self):
        req=payload(preferences={'blockedTimes':[{'day':0,'start':540,'end':810}], 'earliestStart':630})
        result=recommend_journey(req,CATALOG,19)
        self.assertTrue(result['plans'])
        for plan in result['plans']:
            self.assertTrue(set(req['courseIds']).issubset(s['courseId'] for s in plan['sections']))
            for s in plan['sections']:
                for m in s['meetings']:
                    self.assertGreaterEqual(m['start'],630)
                    self.assertFalse(overlap(m,req['preferences']['blockedTimes'][0]))

    def test_lock_with_other_constraints_is_preserved(self):
        req=payload(pins={'data-structures':'ds-B'},preferences={'earliestStart':630,
            'hardFreeDays':[4], 'blockedTimes':[{'day':0,'start':540,'end':810}]})
        result=recommend_journey(req,CATALOG,19)
        self.assertTrue(result['plans'])
        self.assertTrue(all(any(s['id']=='ds-B' for s in p['sections']) for p in result['plans']))

    def test_conflicting_lock_not_relaxed_or_course_dropped(self):
        req=payload(pins={'data-structures':'ds-A'},preferences={'blockedTimes':[{'day':0,'start':540,'end':630}]})
        before=deepcopy(req)
        result=recommend_journey(req,CATALOG,19)
        self.assertEqual(result['plans'],[])
        self.assertEqual(result['meta']['status'],'infeasible')
        self.assertIn('자료구조',result['meta']['reason'])
        self.assertEqual(req,before)
        req['pins']={}
        self.assertTrue(recommend_journey(req,CATALOG,19)['plans'])

    def test_touching_boundaries_do_not_overlap_and_midnight_is_allowed(self):
        course=deepcopy(CATALOG[0]);course['sections']=course['sections'][:1]
        course['sections'][0]['meetings']=[{'day':0,'start':1200,'end':1260}]
        req=payload(courseIds=[course['id']],goalCredits=3,
            general={**payload()['general'],'autoAdd':False},
            preferences={'blockedTimes':[{'day':0,'start':1260,'end':1440},{'day':0,'start':540,'end':1200}]})
        self.assertTrue(recommend_journey(req,[course],19)['plans'])
        req['preferences']['blockedTimes'][0]['start']=1259
        self.assertEqual(recommend_journey(req,[course],19)['plans'],[])

    def test_repeated_or_overlapping_personal_slots_form_union(self):
        prefs={'blockedTimes':[{'day':0,'start':540,'end':630},{'day':0,'start':600,'end':720}]}
        req=payload(preferences=prefs)
        result=recommend_journey(req,CATALOG,19)
        self.assertTrue(result['plans'])
        self.assertTrue(all(not overlap(m,b) for p in result['plans'] for s in p['sections']
            for m in s['meetings'] for b in prefs['blockedTimes']))

    def test_optional_course_lock_promoted_to_explicit_choice_survives(self):
        first=recommend_journey(payload(),CATALOG,19)['plans'][0]
        sid=next(s['id'] for s in first['sections'] if s['courseId']=='humanities')
        req=payload(courseIds=[*payload()['courseIds'],'humanities'],pins={'humanities':sid})
        self.assertTrue(all(any(s['id']==sid for s in p['sections']) for p in recommend_journey(req,CATALOG,19)['plans']))

    def test_invalid_personal_fields_rejected_strictly(self):
        bad=[{'blockedTimes':None},{'blockedTimes':{}},{'blockedTimes':[{}]},
             {'blockedTimes':[{'day':True,'start':540,'end':600}]},
             {'blockedTimes':[{'day':5,'start':540,'end':600}]},
             {'blockedTimes':[{'day':0,'start':600,'end':540}]},
             {'blockedTimes':[{'day':0,'start':600,'end':600}]},
             {'blockedTimes':[{'day':0,'start':539,'end':600}]},
             {'blockedTimes':[{'day':0,'start':600,'end':1441}]},
             {'blockedTimes':[{'day':0,'start':'600','end':700}]},
             {'blockedTimes':[{'day':0,'start':600,'end':700,'name':'PRIVATE_TEST'}]},
             {'blockedTimes':[{'day':0,'start':600,'end':700}]*13},
             *[{'earliestStart':x} for x in (True,None,'600',600.5,539,1440)]]
        for prefs in bad:
            with self.subTest(prefs=prefs),self.assertRaises(RecommendationError):
                recommend_journey(payload(preferences=prefs),CATALOG,19)

    def test_legacy_engine_also_applies_personal_constraints(self):
        req=payload(courseIds=['data-structures'],preferences={'earliestStart':810})
        result=recommend(req,CATALOG,19)
        self.assertTrue(result['plans'])
        self.assertTrue(all(p['sections'][0]['id']=='ds-C' for p in result['plans']))

    def test_small_exhaustive_oracle_feasibility_and_no_input_mutation(self):
        catalog=deepcopy(CATALOG[:3]);original=deepcopy(catalog)
        for earliest, day, pin in product([540,630,810],[0,1,4],['','ds-A','ds-B']):
            req=payload(goalCredits=9,pins={'data-structures':pin} if pin else {},
                general={**payload()['general'],'autoAdd':False},
                preferences={'earliestStart':earliest,'blockedTimes':[{'day':day,'start':540,'end':720}]})
            before=deepcopy(req)
            feasible=[]
            for combo in product(*(c['sections'] for c in catalog)):
                if pin and combo[0]['id']!=pin:continue
                meetings=[m for s in combo for m in s['meetings']]
                if any(m['start']<earliest or overlap(m,req['preferences']['blockedTimes'][0]) for m in meetings):continue
                if any(overlap(a,b) for i,a in enumerate(meetings) for b in meetings[i+1:]):continue
                feasible.append({s['id'] for s in combo})
            answer=recommend_journey(req,catalog,19)
            self.assertEqual(bool(answer['plans']),bool(feasible))
            self.assertTrue(all({s['id'] for s in p['sections']} in feasible for p in answer['plans']))
            self.assertEqual(req,before)
        self.assertEqual(catalog,original)


class PersonalApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'personal.sqlite3'),
            'SSU_ENABLE_USAINT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0'})
        self.env.start();database.cache_clear()
        self.gate=patch('backend.app.main.journey_gate',LoginGate(limit=100));self.gate.start()
        self.client=TestClient(app)
        self.client.post('/api/auth/demo',json={})
        self.headers={'X-SSU-CSRF':self.client.get('/api/auth/me').json()['csrf']}
        self.req=payload(pins={'data-structures':'ds-B'},preferences={'earliestStart':630,
            'blockedTimes':[{'day':0,'start':540,'end':810}]})
    def tearDown(self):
        self.client.close();database.cache_clear();self.gate.stop();self.env.stop();self.temp.cleanup()
    def test_plan_and_preferences_roundtrip_owner_scoped(self):
        answer=self.client.post('/api/journey/recommend',json=self.req).json()
        record={'requestId':'e'*32,'request':self.req,'planId':answer['plans'][0]['id'],
            'name':'가상 잠금 검수','dataVersion':answer['meta']['dataVersion']}
        response=self.client.post('/api/journey/plans',json=record,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        saved=self.client.get('/api/journey/plans').json()['items'][0]['payload']
        self.assertEqual(saved['pins'],self.req['pins'])
        self.assertEqual(saved['preferences'],self.req['preferences'])
        body={'request':self.req,'dataVersion':answer['meta']['dataVersion']}
        self.assertEqual(self.client.put('/api/journey/preferences',json=body,headers=self.headers).status_code,200)
        self.assertEqual(self.client.get('/api/journey/preferences').json()['value']['request']['preferences'],self.req['preferences'])
        self.client.cookies.clear();self.client.post('/api/auth/demo',json={})
        self.assertEqual(self.client.get('/api/journey/plans').json()['items'],[])
        self.assertIsNone(self.client.get('/api/journey/preferences').json()['value'])
    def test_invalid_preferences_do_not_overwrite_and_csrf_required(self):
        body={'request':self.req,'dataVersion':'synthetic-catalog-v1'}
        self.assertEqual(self.client.put('/api/journey/preferences',json=body).status_code,403)
        self.assertEqual(self.client.put('/api/journey/preferences',json=body,headers=self.headers).status_code,200)
        bad={**body,'request':{**self.req,'preferences':{'blockedTimes':[{'day':0,'start':900,'end':800}]}}}
        self.assertEqual(self.client.put('/api/journey/preferences',json=bad,headers=self.headers).status_code,422)
        self.assertEqual(self.client.get('/api/journey/preferences').json()['value']['request']['preferences'],self.req['preferences'])
    def test_private_labels_and_weekends_rejected_without_echo(self):
        for slot in [{'day':0,'start':600,'end':700,'label':'PRIVATE_TEST'}, {'day':6,'start':600,'end':700}]:
            response=self.client.post('/api/journey/recommend',json={**self.req,'preferences':{'blockedTimes':[slot]}})
            self.assertEqual(response.status_code,422)
            self.assertNotIn('PRIVATE_TEST',response.text)
    def test_bootstrap_supplies_only_section_identifiers_for_restoring_locks(self):
        catalog=self.client.get('/api/journey/bootstrap').json()['catalog']
        course=next(c for c in catalog if c['id']=='data-structures')
        self.assertEqual(course['sectionIds'],['ds-A','ds-B','ds-C'])
        self.assertNotIn('sections',course)
        self.assertNotIn('features',course)

if __name__=='__main__':unittest.main()
