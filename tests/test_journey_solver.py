"""Synthetic CP-SAT/legacy/exhaustive comparisons; no school or private data."""
from copy import deepcopy
from itertools import product
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.academic import LoginGate
from backend.app.engine import RecommendationError, allowed_section, conflicts, evaluate
from backend.app.journey import recommend_journey
from backend.app.journey_solver import SolverUnavailable, credit_units, load_cp_model
from backend.app.main import app, database
from backend.app.sample_data import CATALOG
from test_journey import payload
from test_journey_search import fixtures


try:
    load_cp_model()
    HAS_SOLVER = True
except SolverUnavailable:
    HAS_SOLVER = False


class SolverFallbackTests(unittest.TestCase):
    def test_missing_dependency_explicit_legacy_fallback(self):
        req = payload()
        with patch('backend.app.journey_solver.load_cp_model', side_effect=SolverUnavailable()):
            answer = recommend_journey(req, CATALOG, 19, solver='ortools')
        expected = recommend_journey(req, CATALOG, 19, solver='legacy')
        self.assertEqual(answer['plans'], expected['plans'])
        self.assertEqual(answer['meta']['solver']['engine'], 'legacy-dfs')
        self.assertEqual(answer['meta']['solver']['fallbackReason'], 'dependency_unavailable')

    def test_invalid_solver_config_not_silent_fallback(self):
        with self.assertRaises(RecommendationError):
            recommend_journey(payload(), CATALOG, 19, solver='typo')

    def test_fractional_credit_conversion_exact_and_precision_bounded(self):
        self.assertEqual(credit_units([1.5, .5, 3]), [3, 1, 6])
        self.assertEqual(credit_units([.1, .25, 1]), [2, 5, 20])
        with self.assertRaises(RecommendationError):
            credit_units([1.00000001])


@unittest.skipUnless(HAS_SOLVER, 'install requirements-solver.txt')
class CpSatTests(unittest.TestCase):
    def test_random_small_all_winners_equal_legacy_and_independent_oracle(self):
        # Independent exhaustive feasibility/credit/score oracle, not a mock of CP.
        for seed in range(30):
            req, courses = fixtures(seed)
            if seed % 3 == 0:
                req['preferences']['hardFreeDays'] = [3]
            if seed % 4 == 0:
                req['pins'] = {'c0': 'c0-s0'}
            if seed % 5 == 0:
                req['general']['excludedCourseIds'] = ['c3']
            before = deepcopy((req, courses))
            answer = recommend_journey(req, courses, 18, solver='ortools', max_seconds=10)
            legacy = recommend_journey(req, courses, 18, solver='legacy', max_seconds=10)
            with self.subTest(seed=seed):
                self.assertEqual(answer['plans'], legacy['plans'])
                lookup = {s['id']: c for c in courses for s in c['sections']}
                choices = []
                for c in courses:
                    options = [s for s in c['sections'] if allowed_section(s, req['preferences'])
                               and (not req['pins'].get(c['id']) or req['pins'][c['id']] == s['id'])]
                    if c['id'] in req['general']['excludedCourseIds']:
                        options = []
                    choices.append(options if c['id'] in req['courseIds'] else [None, *options])
                feasible = []
                for combo in product(*choices):
                    chosen = [s for s in combo if s]
                    if any(conflicts(s, chosen[:i]) for i, s in enumerate(chosen)):
                        continue
                    plan = evaluate(chosen, lookup, req['preferences'])
                    plan['credits'] = sum(lookup[s['id']]['credits'] for s in chosen)
                    if plan['credits'] <= req['goalCredits']:
                        feasible.append(plan)
                self.assertEqual(bool(answer['plans']), bool(feasible))
                if feasible:
                    optimal_credit = max(p['credits'] for p in feasible)
                    candidates = [p for p in feasible if p['credits'] == optimal_credit]
                    weights = (.45, .25, .15, .10)
                    winner = max(candidates, key=lambda p: (
                        sum(a*b for a, b in zip(weights, p['objectives'])),
                        p['objectives'][0], -p['metrics']['gapMinutes'], p['id']))
                    self.assertEqual(answer['plans'][0]['id'], winner['id'])
                    distinct={tuple(sorted((s['courseId'],s['professor'],tuple(sorted((m['day'],m['start'],m['end']) for m in s['meetings']))) for s in p['sections'])) for p in candidates}
                    self.assertEqual(len(answer['plans']), min(3,len(distinct)))
                    self.assertEqual(len({p['id'] for p in answer['plans']}),len(answer['plans']))
                    for plan in answer['plans']:
                        self.assertEqual(plan['credits'], optimal_credit)
                        self.assertIn(plan['id'], {p['id'] for p in candidates})
                    self.assertTrue(answer['meta']['solver']['creditOptimal'])
                    self.assertTrue(answer['meta']['solver']['rankingComplete'])
                self.assertEqual((req, courses), before)

    def test_zero_time_is_unknown_not_infeasible_or_conflict_core(self):
        answer = recommend_journey(payload(), CATALOG, 19, solver='ortools', max_seconds=0)
        self.assertEqual(answer['meta']['status'], 'limited')
        self.assertEqual(answer['plans'], [])
        self.assertIsNone(answer['meta']['conflictCore'])
        self.assertFalse(answer['meta']['solver']['creditOptimal'])
        self.assertEqual(answer['meta']['solver']['stopReason'], 'time_limit')

    def test_candidate_cap_retains_feasible_but_does_not_claim_global_ranking(self):
        answer = recommend_journey(payload(), CATALOG, 19, solver='ortools', max_nodes=1)
        self.assertTrue(answer['plans'])
        self.assertEqual(answer['meta']['status'], 'limited')
        self.assertLessEqual(answer['meta']['nodes'], 1)
        self.assertFalse(answer['meta']['solver']['rankingComplete'])
        self.assertEqual(answer['meta']['nodeMetric'], 'evaluated-combinations')

    def test_fractional_credits_required_group_exclusion_and_pins(self):
        req, courses = fixtures(1)
        for c in courses:
            c['credits'] = 1.5
        for c in courses[2:]:
            c['requiredGroup'] = 'one-only'
        req['goalCredits'] = 6
        req['pins'] = {'c0': 'c0-s0'}
        for c in courses:
            for s in c['sections']:
                s['meetings'] = [{'day': int(c['id'][1:]), 'start': 600, 'end': 660}]
        answer = recommend_journey(req, courses, 18, solver='ortools')
        self.assertTrue(answer['plans'])
        for p in answer['plans']:
            self.assertEqual(p['credits'], 4.5)
            self.assertIn('c0-s0', p['id'].split('|'))
            self.assertEqual(len(p['addedCourseIds']), 1)
        req['general']['excludedCourseIds'] = ['c2']
        answer = recommend_journey(req, courses, 18, solver='ortools')
        self.assertTrue(all(p['addedCourseIds'] == ['c3'] for p in answer['plans']))

    def test_infeasible_required_pair_proven_not_unknown(self):
        req, courses = fixtures(0)
        for c in courses[:2]:
            for s in c['sections']:
                s['meetings'] = [{'day': 0, 'start': 600, 'end': 660}]
        answer = recommend_journey(req, courses, 18, solver='ortools')
        self.assertEqual(answer['meta']['status'], 'infeasible')
        self.assertEqual(answer['meta']['solver']['creditStatus'], 'INFEASIBLE')
        self.assertTrue(answer['meta']['conflictCore'])

    def test_runtime_model_error_not_hidden_as_legacy_success(self):
        with patch('backend.app.journey.solve_candidates', side_effect=RecommendationError('test', 'solver_model_invalid')):
            with self.assertRaises(RecommendationError):
                recommend_journey(payload(), CATALOG, 19, solver='ortools')


class SavedWitnessTests(unittest.TestCase):
    def test_valid_combination_recomputed_without_search_even_if_not_top(self):
        req, courses = fixtures(1)
        for i, c in enumerate(courses):
            for s in c['sections']:
                s['meetings'] = [{'day': i, 'start': 600, 'end': 660}]
        # A feasible shortfall need not be the top credit-maximized recommendation.
        with patch('backend.app.journey.solve_candidates', side_effect=AssertionError('must not solve')):
            answer = recommend_journey(req, courses, 18, validated_plan_id='c0-s1|c1-s1')
        self.assertEqual(answer['plans'][0]['id'], 'c0-s1|c1-s1')
        self.assertEqual(answer['plans'][0]['credits'], 4)
        self.assertEqual(answer['meta']['solver']['engine'], 'validated-witness')

    def test_witness_rejects_missing_duplicate_extra_conflict_and_locked_sections(self):
        req, courses = fixtures(1)
        for i, c in enumerate(courses):
            for s in c['sections']:
                s['meetings'] = [{'day': i, 'start': 600, 'end': 660}]
        req['pins'] = {'c0': 'c0-s0'}
        invalid_ids = ['c0-s0', 'c0-s0|c0-s1|c1-s0', 'c0-s1|c1-s0',
                       'c0-s0|c0-s0|c1-s0', 'c1-s0|c0-s0', 'c0-s0|c1-s0|unknown']
        for value in invalid_ids:
            with self.subTest(value=value), self.assertRaises(RecommendationError):
                recommend_journey(req, courses, 18, validated_plan_id=value)
        req['general']['autoAdd'] = False
        with self.assertRaises(RecommendationError):
            recommend_journey(req, courses, 18, validated_plan_id='c0-s0|c1-s0|c2-s0')
        req['preferences']['blockedTimes'] = [{'day': 0, 'start': 600, 'end': 660}]
        with self.assertRaises(RecommendationError):
            recommend_journey(req, courses, 18, validated_plan_id='c0-s0|c1-s0')

    def test_api_save_does_not_depend_on_second_solver_run(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            'SSU_DATABASE_PATH': str(Path(folder)/'synthetic.sqlite3'), 'SSU_ENABLE_USAINT': '0',
            'SSU_SYNTHETIC_REVIEW_DEMO': '0'}), patch('backend.app.main.journey_gate', LoginGate(100)):
            database.cache_clear()
            try:
                with TestClient(app) as client:
                    client.post('/api/auth/demo', json={})
                    headers = {'X-SSU-CSRF': client.get('/api/auth/me').json()['csrf']}
                    req = payload()
                    answer = client.post('/api/journey/recommend', json=req).json()
                    body = {'requestId': '7'*32, 'request': req, 'planId': answer['plans'][0]['id'],
                            'name': '가상 저장', 'dataVersion': answer['meta']['dataVersion']}
                    with patch('backend.app.journey.solve_candidates', side_effect=AssertionError('must not solve')):
                        saved = client.post('/api/journey/plans', json=body, headers=headers)
                        self.assertEqual(saved.status_code, 200, saved.text)
                        replay = client.post('/api/journey/plans', json=body, headers=headers)
                        self.assertEqual(saved.json()['id'], replay.json()['id'])
                    self.assertEqual(len(client.get('/api/journey/plans').json()['items']), 1)
                    body.update(requestId='8'*32, planId='forged')
                    rejected = client.post('/api/journey/plans', json=body, headers=headers)
                    self.assertEqual(rejected.status_code, 409, rejected.text)
            finally:
                database.cache_clear()
