"""Counterfactuals, swaps and memory cache: fictional data/temp DB only."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.engine import RecommendationError
from backend.app.journey import recommend_journey
from backend.app.journey_actions import recovery_variants, suggest_recovery, replace_elective
from backend.app.journey_cache import JourneyCache, cache_fingerprint
from backend.app.main import app, database, JourneyRequest, journey_cache
from backend.app.sample_data import CATALOG
from tests.test_journey import payload


def normalized(**changes):
    return JourneyRequest.model_validate(payload(**changes)).model_dump()


def swap_catalog():
    """An additional authored elective; do not relabel the real sample required course."""
    cat=deepcopy(CATALOG)
    spare=deepcopy(next(c for c in cat if c['id']=='writing'))
    spare.update(id='fictional-elective', name='가상 교양선택', category='교양선택')
    for i, section in enumerate(spare['sections']):section['id']=f'fictional-elective-{i}'
    return [*cat, spare]


class CacheTests(unittest.TestCase):
    def test_copy_ttl_lru_scope_and_forget(self):
        now=[0.0];cache=JourneyCache(ttl=10,max_entries=2,clock=lambda:now[0])
        answer={'plans':[{'id':'original'}],'meta':{'status':'complete'}}
        cache.put(('db','a'),'one',answer);answer['plans'][0]['id']='mutated'
        self.assertEqual(cache.get(('db','a'),'one')['plans'][0]['id'],'original')
        value=cache.get(('db','a'),'one');value['plans'].clear()
        self.assertTrue(cache.get(('db','a'),'one')['plans'])
        self.assertIsNone(cache.get(('other-db','a'),'one'))
        self.assertIsNone(cache.get(('db','b'),'one'))
        cache.put(('db','b'),'two',answer);cache.get(('db','a'),'one')
        cache.put(('db','a'),'three',answer)
        self.assertIsNone(cache.get(('db','b'),'two'))
        now[0]=10;self.assertIsNone(cache.get(('db','a'),'one'))
        self.assertEqual(cache.bytes,0)
        cache.put(('db','a'),'four',answer);cache.put(('db','b'),'five',answer)
        cache.forget(('db','a'));self.assertIsNone(cache.get(('db','a'),'four'))
        self.assertIsNotNone(cache.get(('db','b'),'five'))
        cache.forget();self.assertEqual(cache.bytes,0)

    def test_only_finished_answers_and_bounded_bytes(self):
        cache=JourneyCache(max_bytes=200)
        for status in ('limited','error','unknown'):
            cache.put('a',status,{'plans':[],'meta':{'status':status}})
            self.assertIsNone(cache.get('a',status))
        cache.put('a','large',{'plans':['x'*300],'meta':{'status':'complete'}})
        self.assertIsNone(cache.get('a','large'))
        for key in range(5):cache.put('a',key,{'plans':[],'meta':{'status':'infeasible'}})
        self.assertLessEqual(cache.bytes,200)
        self.assertIsNotNone(cache.get('a',4))

    def test_fingerprint_current_inputs_and_stable_transient_metadata(self):
        req=normalized();cat=deepcopy(CATALOG)
        context={'creditLimit':19,'graduationAreas':[], 'meta':{'dataVersion':'one','sample':True}}
        def key():return cache_fingerprint(req,cat,context,'build','ortools')
        first=key()
        context['meta'].update(elapsedMs=800,cacheHit=True,warning='fresh warning')
        self.assertEqual(first,key())
        for mutate, undo in (
            (lambda:req.update(goalCredits=12),lambda:req.update(goalCredits=15)),
            (lambda:context.update(creditLimit=18),lambda:context.update(creditLimit=19)),
            (lambda:context['meta'].update(dataVersion='two'),lambda:context['meta'].update(dataVersion='one')),
            (lambda:context['meta'].update(reviewAnalysis={'fingerprint':'changed'}),lambda:context['meta'].pop('reviewAnalysis')),
            (lambda:cat[0].update(name='changed'),lambda:cat[0].update(name=CATALOG[0]['name']))):
            mutate();self.assertNotEqual(first,key());undo();self.assertEqual(first,key())
        self.assertNotEqual(first,cache_fingerprint(req,cat,context,'new','ortools'))
        self.assertNotEqual(first,cache_fingerprint(req,cat,context,'build','legacy'))


class ActionUnitTests(unittest.TestCase):
    def test_recovery_preserves_courses_goal_soft_preferences_and_inputs(self):
        req=normalized(preferences={'hardFreeDays':[0,1,2,3,4],'preferredFreeDays':[0,1,2,3,4],
            'earliestStart':630,'blockedTimes':[{'day':0,'start':630,'end':720}],
            'targets':{'assignment':0},'timePattern':'morning'},pins={'architecture':'ca-A'})
        before=deepcopy(req);cat=deepcopy(CATALOG)
        variants=list(recovery_variants(req,cat));self.assertTrue(variants)
        for candidate,labels in variants:
            self.assertTrue(labels)
            for key in ('courseIds','goalCredits','distribution','general','analyzer'):
                self.assertEqual(candidate[key],req[key])
            for key in ('targets','preferredFreeDays','timePattern'):
                self.assertEqual(candidate['preferences'][key],req['preferences'][key])
            self.assertTrue(set(candidate['pins'].items())<=set(req['pins'].items()))
        self.assertEqual(req,before);self.assertEqual(cat,CATALOG)

    def test_recovery_uses_real_witness_and_does_not_mutate(self):
        req=normalized(preferences={'hardFreeDays':[0,1,2,3,4],'preferredFreeDays':[0,1,2,3,4]})
        before=deepcopy(req);baseline=recommend_journey(req,CATALOG,19)
        self.assertEqual(baseline['meta']['status'],'infeasible')
        answer=suggest_recovery(req,CATALOG,baseline,
            lambda value, seconds:recommend_journey(value,CATALOG,19,max_seconds=seconds),max_seconds=5)
        self.assertEqual(answer['status'],'ok',answer)
        self.assertTrue(all(item['result']['plans'] for item in answer['suggestions']))
        self.assertEqual(answer['suggestions'][0]['request']['preferences']['hardFreeDays'],[])
        self.assertEqual(req,before)

    def test_unknown_or_existing_plans_never_propose_relaxation(self):
        probe=lambda *_:self.fail('must not probe')
        for baseline, status in (({'plans':[{}],'meta':{}},'not-needed'),
                                 ({'plans':[],'meta':{'status':'limited'}},'unknown')):
            answer=suggest_recovery(normalized(),CATALOG,baseline,probe)
            self.assertEqual(answer['status'],status);self.assertEqual(answer['testedCount'],0)
        answer=suggest_recovery(normalized(),CATALOG,{'plans':[],'meta':{'status':'infeasible'}},probe)
        self.assertEqual(answer['status'],'not-found')

    def test_probe_limit_is_explicit_and_no_empty_result_is_a_solution(self):
        req=normalized(preferences={'earliestStart':630,'hardFreeDays':[0]},pins={'architecture':'ca-A'})
        answer=suggest_recovery(req,CATALOG,{'plans':[],'meta':{'status':'infeasible'}},
            lambda *_:{'plans':[],'meta':{'status':'limited'}},max_probes=1)
        self.assertEqual(answer['testedCount'],1);self.assertTrue(answer['limited'])
        self.assertEqual(answer['suggestions'],[])

    def test_replacement_preserves_other_sections_and_exact_credits(self):
        req=normalized(goalCredits=12)
        catalog=swap_catalog()
        base=recommend_journey(req,catalog,19)['plans'][0];before=deepcopy(base)
        target=base['addedCourseIds'][0]
        def materialize(value,identity):return recommend_journey(value,catalog,19,validated_plan_id=identity)
        answer=replace_elective(req,catalog,base,target,
            lambda value,cat:recommend_journey(value,cat,19),materialize)
        self.assertEqual(answer['status'],'ok',answer)
        self.assertEqual(base,before)
        self.assertEqual(req,normalized(goalCredits=12))
        retained=[s for s in base['sections'] if s['courseId']!=target]
        self.assertEqual(answer['request']['pins'],req['pins'])
        self.assertEqual(answer['request']['general']['excludedCourseIds'],[target])
        for plan in answer['result']['plans']:
            self.assertEqual(plan['credits'],base['credits'])
            self.assertEqual(len(plan['sections']),len(base['sections']))
            self.assertFalse(any(s['courseId']==target for s in plan['sections']))
            for old in retained:
                new=next(s for s in plan['sections'] if s['id']==old['id'])
                for key in ('courseId','professor','meetings','credits'):self.assertEqual(new[key],old[key])

    def test_replacement_no_spare_is_honest_and_explicit_target_rejected(self):
        req=normalized();base=recommend_journey(req,CATALOG,19)['plans'][0]
        probe=lambda value,cat:recommend_journey(value,cat,19)
        materialize=lambda value,identity:recommend_journey(value,CATALOG,19,validated_plan_id=identity)
        answer=replace_elective(req,CATALOG,base,base['addedCourseIds'][0],probe,materialize)
        self.assertEqual(answer['status'],'not-found')
        with self.assertRaises(RecommendationError):replace_elective(req,CATALOG,base,req['courseIds'][0],probe,materialize)
        pinned=deepcopy(req);target=base['addedCourseIds'][0];pinned['pins'][target]='x'
        with self.assertRaises(RecommendationError):replace_elective(pinned,CATALOG,base,target,probe,materialize)
        full=deepcopy(req);full['general']['excludedCourseIds']=[str(i) for i in range(30)]
        with self.assertRaises(RecommendationError):replace_elective(full,CATALOG,base,target,probe,materialize)

    def test_swap_preserves_another_auto_elective_and_old_exclusions(self):
        cat=swap_catalog()
        spare=deepcopy(cat[3]);spare.update(id='spare',name='가상 추가 교양',category='교양선택')
        spare['sections']=spare['sections'][:1]
        spare['sections'][0].update(id='spare-A',meetings=[{'day':4,'start':1200,'end':1290}])
        excluded=deepcopy(spare);excluded.update(id='excluded',credits=2)
        excluded['sections'][0]['id']='excluded-A';cat.extend([spare,excluded])
        req=normalized(general={**payload()['general'],'excludedCourseIds':['excluded']})
        base=recommend_journey(req,cat,19)['plans'][0];target=base['addedCourseIds'][0]
        self.assertEqual(len(base['addedCourseIds']),2)
        answer=replace_elective(req,cat,base,target,
            lambda value,subset:recommend_journey(value,subset,19),
            lambda value,identity:recommend_journey(value,cat,19,validated_plan_id=identity))
        self.assertEqual(answer['status'],'ok',answer)
        self.assertEqual(answer['request']['general']['excludedCourseIds'],['excluded',target])
        retained={s['id'] for s in base['sections'] if s['courseId']!=target}
        for plan in answer['result']['plans']:
            self.assertTrue(retained <= {s['id'] for s in plan['sections']})
            self.assertEqual(len(plan['addedCourseIds']),2)

    def test_fractional_credit_swap_and_legacy_engine(self):
        cat=swap_catalog()
        for course in cat:
            if course['category'].startswith('교양'):course['credits']=2.5
        req=normalized(courseIds=['data-structures'],goalCredits=6)
        with patch.dict(os.environ,{'SSU_JOURNEY_SOLVER':'legacy'}):
            base=recommend_journey(req,cat,19)['plans'][0]
            self.assertEqual(base['credits'],5.5)
            answer=replace_elective(req,cat,base,base['addedCourseIds'][0],
                lambda value,subset:recommend_journey(value,subset,19),
                lambda value,identity:recommend_journey(value,cat,19,validated_plan_id=identity))
            self.assertEqual(answer['status'],'ok',answer)
            self.assertTrue(all(p['credits']==5.5 for p in answer['result']['plans']))


class ActionApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'actions.sqlite3'),
            'SSU_ENABLE_USAINT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0'})
        self.env.start();database.cache_clear();journey_cache.forget()
        self.gates=[patch('backend.app.main.'+name,LoginGate(limit=100)) for name in ('journey_gate','action_gate')]
        for gate in self.gates:gate.start()
        self.client=TestClient(app);self.client.post('/api/auth/demo',json={})
        self.headers={'X-SSU-CSRF':self.client.get('/api/auth/me').json()['csrf']}

    def tearDown(self):
        self.client.close();journey_cache.forget();database.cache_clear()
        for gate in reversed(self.gates):gate.stop()
        self.env.stop();self.temp.cleanup()

    def body(self, req):
        response=self.client.post('/api/journey/recommend',json=req)
        self.assertEqual(response.status_code,200,response.text);answer=response.json();meta=answer['meta']
        review=meta.get('reviewAnalysis') or {}
        return {'request':req,'dataVersion':meta['dataVersion'],'policyVersion':meta.get('policyVersion'),
            'reviewVersion':review.get('analysisId') or review.get('fingerprint')},answer

    def test_recovery_authenticated_csrf_versioned_and_read_only(self):
        req=payload(preferences={'hardFreeDays':[0,1,2,3,4],'preferredFreeDays':[0,1,2,3,4]})
        body,_=self.body(req)
        self.assertEqual(self.client.post('/api/journey/recovery',json=body).status_code,403)
        for field,value in (('dataVersion','stale'),('reviewVersion','stale'),('policyVersion','f'*64)):
            response=self.client.post('/api/journey/recovery',json={**body,field:value},headers=self.headers)
            self.assertEqual(response.status_code,409,response.text)
        before=self.client.get('/api/journey/preferences').json()
        response=self.client.post('/api/journey/recovery',json=body,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()['suggestions'])
        self.assertEqual(self.client.get('/api/journey/preferences').json(),before)
        self.assertEqual(self.client.get('/api/journey/plans').json()['items'],[])
        other=TestClient(app)
        try:self.assertEqual(other.post('/api/journey/recovery',json=body).status_code,401)
        finally:other.close()
        bad_origin={**self.headers,'Origin':'https://evil.invalid'}
        self.assertEqual(self.client.post('/api/journey/recovery',json=body,headers=bad_origin).status_code,403)

    @patch('backend.app.storage.Store.catalog', return_value=swap_catalog())
    def test_swap_is_witness_checked_and_result_can_be_saved(self, _catalog):
        body,answer=self.body(payload(goalCredits=12));base=answer['plans'][0]
        body.update(planId=base['id'],courseId=base['addedCourseIds'][0])
        response=self.client.post('/api/journey/replace-elective',json=body,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text);value=response.json()
        self.assertEqual(value['status'],'ok',value)
        plan=value['result']['plans'][0]
        record={'requestId':'d'*32,'request':value['request'],'planId':plan['id'],'name':'가상 교체 확인',
            'dataVersion':body['dataVersion'],'policyVersion':body['policyVersion']}
        response=self.client.post('/api/journey/plans',json=record,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        forged={**body,'planId':'forged'}
        response=self.client.post('/api/journey/replace-elective',json=forged,headers=self.headers)
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.client.post('/api/journey/replace-elective',json=body).status_code,403)

    def test_cache_hit_owner_isolation_and_logout_purge(self):
        req=payload();_,first=self.body(req);_,second=self.body(req)
        self.assertFalse(first['meta']['recommendationCache']['hit'])
        self.assertTrue(second['meta']['recommendationCache']['hit'])
        second['plans'].clear();_,third=self.body(req);self.assertTrue(third['plans'])
        other=TestClient(app)
        try:
            other.post('/api/auth/demo',json={})
            fresh=other.post('/api/journey/recommend',json=req).json()
            self.assertFalse(fresh['meta']['recommendationCache']['hit'])
        finally:other.close()
        scopes={key[0] for key in journey_cache.entries};self.assertGreaterEqual(len(scopes),2)
        response=self.client.post('/api/auth/logout',json={},headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertLess(len({key[0] for key in journey_cache.entries}),len(scopes))

    def test_action_rate_limit(self):
        body,_=self.body(payload())
        with patch('backend.app.main.action_gate',LoginGate(limit=1)):
            self.assertEqual(self.client.post('/api/journey/recovery',json=body,headers=self.headers).status_code,200)
            response=self.client.post('/api/journey/recovery',json=body,headers=self.headers)
            self.assertEqual(response.status_code,429)
            self.assertEqual(response.headers['Retry-After'],'60')


if __name__=='__main__':unittest.main()
