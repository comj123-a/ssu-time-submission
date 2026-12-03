"""Safe candidate reduction and enlarged pool on authored, disposable courses."""
from copy import deepcopy
import unittest

from backend.app.journey import recommend_journey
from backend.app.journey_candidates import equivalent_sections, MAX_ELECTIVE_COURSES
from backend.app.journey_solver import SolverUnavailable, load_cp_model


def course(cid, credits=3, day=0, start=600):
    return {'id': cid, 'name': '가상 ' + cid, 'category': '전공선택' if cid == 'required' else '교양선택',
            'credits': credits, 'eligible': True,
            'sections': [{'id': cid + '-A', 'professor': '가상 교수', 'division': '1', 'features': {},
                          'meetings': [{'day': day, 'start': start, 'end': start+60}]}]}


def request(goal=7):
    return {'courseIds': ['required'], 'pins': {}, 'preferences': {}, 'goalCredits': goal,
            'distribution': 'any', 'general': {'autoAdd': True, 'keywords': '',
                                              'priorityCategory': 'any', 'excludedCourseIds': []}}


class CandidateTests(unittest.TestCase):
    def test_identical_meetings_and_features_keep_existing_greatest_id_tie_break(self):
        item = course('required')
        original = deepcopy(item['sections'][0])
        other = {**deepcopy(original), 'id': 'required-Z'}
        before = deepcopy([original, other])
        self.assertEqual([s['id'] for s in equivalent_sections([original, other])], ['required-Z'])
        self.assertEqual([original, other], before)
        other['professor'] = '다른 가상 교수'
        self.assertEqual(len(equivalent_sections([original, other])), 2)
        other['professor'] = original['professor']
        other['features'] = {'assignment': .1}
        self.assertEqual(len(equivalent_sections([original, other])), 2)

    def test_best_credit_fill_after_old_twelfth_course_is_not_lost(self):
        catalog = [course('required')]
        catalog += [course(f'a{i:02}', day=1) for i in range(12)]
        catalog += [course('z0', credits=2, day=2), course('z1', credits=2, day=3)]
        for engine in ('legacy', 'ortools'):
            answer = recommend_journey(request(), catalog, 18, solver=engine)
            self.assertTrue(answer['meta']['goalMatched'])
            self.assertEqual(answer['meta']['generalCandidateCount'], 14)
            self.assertFalse(answer['meta']['candidatePoolLimited'])
            self.assertTrue(all(set(p['addedCourseIds']) == {'z0', 'z1'} for p in answer['plans']))

    def test_proven_pairwise_incompatible_electives_do_not_occupy_pool(self):
        catalog = [course('required')]
        catalog += [course(f'blocked{i:02}') for i in range(40)]
        catalog += [course('fits', day=1)]
        answer = recommend_journey(request(6), catalog, 18)
        self.assertEqual(answer['meta']['generalCandidateCount'], 1)
        self.assertTrue(answer['meta']['goalMatched'])
        self.assertFalse(answer['meta']['candidatePoolLimited'])
        self.assertTrue(all(p['addedCourseIds'] == ['fits'] for p in answer['plans']))

    def test_equivalent_reduction_preserves_pin_and_accepts_other_valid_saved_id(self):
        item = course('required')
        item['sections'].append({**deepcopy(item['sections'][0]), 'id': 'required-Z'})
        req = request(3)
        answer = recommend_journey(req, [item], 18)
        self.assertEqual(answer['plans'][0]['id'], 'required-Z')
        self.assertEqual(answer['meta']['equivalentSectionsPruned'], 1)
        req['pins'] = {'required': 'required-A'}
        self.assertEqual(recommend_journey(req, [item], 18)['plans'][0]['id'], 'required-A')
        req['pins'] = {}
        saved = recommend_journey(req, [item], 18, validated_plan_id='required-A')
        self.assertEqual(saved['plans'][0]['id'], 'required-A')

    def test_candidate_limit_remains_explicit_and_input_is_not_mutated(self):
        catalog = [course('required')] + [course(f'e{i:02}', day=1) for i in range(45)]
        before = deepcopy(catalog)
        answer = recommend_journey(request(6), catalog, 18, max_nodes=100)
        self.assertEqual(answer['meta']['generalCandidateLimit'], MAX_ELECTIVE_COURSES)
        self.assertEqual(answer['meta']['generalCandidateCount'], 36)
        self.assertEqual(answer['meta']['generalEligibleCandidateCount'], 45)
        self.assertTrue(answer['meta']['candidatePoolLimited'])
        self.assertEqual(answer['meta']['status'], 'limited')
        self.assertEqual(catalog, before)

    def test_optional_intervals_allow_touching_endpoints_and_same_clock_other_days(self):
        try:
            load_cp_model()
        except SolverUnavailable:
            self.skipTest('install requirements-solver.txt')
        catalog = [course('required'), course('adjacent', start=660), course('next-day', day=1)]
        req = request(9)
        req['courseIds'] = [c['id'] for c in catalog]
        req['general']['autoAdd'] = False
        answer = recommend_journey(req, catalog, 18, solver='ortools')
        self.assertTrue(answer['plans'])
        self.assertEqual(answer['meta']['solver']['engine'], 'ortools-cp-sat')
        self.assertTrue(all(len(p['sections']) == 3 for p in answer['plans']))

    def test_decimal_credit_witness_and_solver_do_not_report_negative_shortfall(self):
        catalog = [course('required', .1), course('b', .2, day=1),
                   course('c', .3, day=2), course('d', .4, day=3)]
        req = request(1)
        req['courseIds'] = [c['id'] for c in catalog]
        answer = recommend_journey(req, catalog, 18, solver='ortools')
        self.assertTrue(answer['meta']['goalMatched'])
        self.assertTrue(all(p['credits'] == 1 and p['shortfallCredits'] == 0 for p in answer['plans']))
