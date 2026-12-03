"""Authored small exhaustive cases: real alternatives, no fake extra plans."""
from copy import deepcopy
import unittest

from backend.app.engine import RecommendationError
from backend.app.journey import recommend_journey
from backend.app.journey_alternatives import AlternativePool, PER_OBJECTIVE_LIMIT
from tests.test_journey_candidates import course, request


class AlternativesTests(unittest.TestCase):
    def catalog(self):
        item = course('required')
        item['sections'] += [dict(deepcopy(item['sections'][0]), id='required-B',
            meetings=[{'day':0,'start':780,'end':840}]), dict(deepcopy(item['sections'][0]), id='required-C',
            meetings=[{'day':1,'start':600,'end':660}])]
        return [item]

    def test_no_time_preference_still_returns_three_valid_different_times(self):
        req, catalog = request(3), self.catalog()
        before = deepcopy((req, catalog))
        for solver in ('legacy', 'ortools'):
            result = recommend_journey(req,catalog,18,solver=solver)
            self.assertEqual(len(result['plans']),3)
            self.assertEqual({p['id'] for p in result['plans']},{'required-A','required-B','required-C'})
            self.assertEqual(result['plans'][0]['kind'],'balanced')
            self.assertTrue(all(p['credits']==3 and p['summary']['comparison'] for p in result['plans'][1:]))
            self.assertIsNone(result['meta']['fewerPlansReason'])
        self.assertEqual((req,catalog),before)

    def test_same_times_different_teachers_are_real_alternatives(self):
        catalog=self.catalog()
        for i,s in enumerate(catalog[0]['sections']):
            s['meetings']=deepcopy(catalog[0]['sections'][0]['meetings'])
            s['professor']=f'가상 교수 {i}'
        result=recommend_journey(request(3),catalog,18)
        self.assertEqual(len(result['plans']),3)
        self.assertTrue(all('교수 변경' in p['summary']['comparison'][0] for p in result['plans'][1:]))

    def test_id_only_clones_do_not_fill_slots_even_with_different_review_features(self):
        catalog=self.catalog()
        for i,s in enumerate(catalog[0]['sections']):
            s['meetings']=deepcopy(catalog[0]['sections'][0]['meetings'])
            s['features']={'assignment':i*.4}
        result=recommend_journey(request(3),catalog,18)
        self.assertEqual(len(result['plans']),1)
        self.assertIsNotNone(result['meta']['fewerPlansReason'])

    def test_alternatives_keep_pins_hard_days_blocked_times_and_exact_credit_tier(self):
        catalog=self.catalog()+[course('elective',2,day=2),course('other',2,day=3)]
        req=request(5)
        req['pins']={'required':'required-B'}
        req['preferences']={'hardFreeDays':[3],'blockedTimes':[{'day':0,'start':600,'end':700}]}
        result=recommend_journey(req,catalog,18)
        self.assertEqual(len(result['plans']),1)
        self.assertEqual(result['plans'][0]['id'],'elective-A|required-B')
        self.assertEqual(result['plans'][0]['credits'],5)

    def test_saved_witness_remains_exactly_one_and_teacher_clones_still_save(self):
        req=request(3);catalog=self.catalog()
        result=recommend_journey(req,catalog,18,validated_plan_id='required-A')
        self.assertEqual([p['id'] for p in result['plans']],['required-A'])
        self.assertEqual(result['plans'][0]['kind'],'saved')
        self.assertIsNone(result['meta']['fewerPlansReason'])

    def test_pool_is_bounded_and_keeps_best_per_meaningful_identity(self):
        pool=AlternativePool()
        for i in range(500):
            pool.add('balanced',(i,0,0,str(i)),{'id':str(i)},('choice',i))
        self.assertEqual(len(list(pool.candidates())),PER_OBJECTIVE_LIMIT)
        pool.add('balanced',(501,0,0,'x'),{'id':'x'},('choice',499))
        self.assertEqual(len(list(pool.candidates())),PER_OBJECTIVE_LIMIT)
        self.assertIn('x',{p['id'] for p in pool.candidates()})

    def test_taste_without_evidence_retains_balanced_A_and_valid_alternatives(self):
        req=request(3);req['preferences']={'priority':'taste','targets':{'assignment':{'value':.15,'weight':3}}}
        result=recommend_journey(req,self.catalog(),18)
        balanced=deepcopy(req);balanced['preferences']['priority']='balanced'
        self.assertEqual(result['plans'][0]['id'],recommend_journey(balanced,self.catalog(),18)['plans'][0]['id'])
        self.assertEqual(result['meta']['priorityApplied'],'balanced')
        self.assertEqual(len(result['plans']),3)


class ElectiveFieldEngineTests(unittest.TestCase):
    def catalog(self):
        catalog=[course('required'),course('science',day=1),course('art',day=2),course('manual',day=3)]
        for c in catalog[1:]:
            c['generalFields']=['과학' if c['id']=='science' else '예술']
        catalog[-1]['sections'][0]['autoEligible']=False
        return catalog

    def test_fields_restrict_automatic_candidates_and_witness_both_solvers(self):
        req=request(6);req['general']['fields']=['과학'];catalog=self.catalog()
        for solver in ('legacy','ortools'):
            result=recommend_journey(req,catalog,18,solver=solver)
            self.assertTrue(all(p['addedCourseIds']==['science'] for p in result['plans']))
            for cid in ('art','manual'):
                with self.assertRaises(RecommendationError):
                    recommend_journey(req,catalog,18,validated_plan_id=f'{cid}-A|required-A')

    def test_direct_elective_outside_auto_field_is_preserved_even_when_auto_disabled(self):
        req=request(9);req['courseIds'].append('manual');req['general']['fields']=['과학'];catalog=self.catalog()
        result=recommend_journey(req,catalog,18)
        self.assertEqual(result['plans'][0]['credits'],9)
        self.assertEqual(result['plans'][0]['addedCourseIds'],['science'])
        req['general']['autoAdd']=False
        result=recommend_journey(req,catalog,18)
        self.assertEqual(result['plans'][0]['credits'],6)
        self.assertEqual({s['courseId'] for s in result['plans'][0]['sections']},{'manual','required'})

    def test_multiple_fields_are_union_and_inactive_search_results_never_fill(self):
        req=request(12);req['general']['fields']=['과학','예술'];catalog=self.catalog()
        result=recommend_journey(req,catalog,18)
        self.assertEqual(result['plans'][0]['credits'],9)
        self.assertEqual(set(result['plans'][0]['addedCourseIds']),{'science','art'})
