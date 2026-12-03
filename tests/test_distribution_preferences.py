"""Neutral/explicit preference regressions, fictional courses only. No school access."""
from copy import deepcopy
from itertools import combinations
from pathlib import Path
import tempfile
from unittest.mock import patch
import unittest
from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.engine import attendance_score, attendance_weights, evaluate
from backend.app.journey import recommend_journey
from backend.app.journey_solver import candidate_guidance
from backend.app.main import JourneyRequest
from backend.app.main import app, journey_cache
from backend.app.storage import Store, COOKIE


def section(identifier, day, start=540, **changes):
    return {'id':identifier, 'professor':'가상 '+identifier, 'division':identifier,
        'meetings':[{'day':day,'start':start,'end':start+60}], 'features':None, **changes}


def fixture():
    catalog=[{'id':f'c{i}','name':f'가상 {i}','credits':3,'category':'전공선택',
        'eligible':True,'sections':[section(f'fixed-{i}',i)]} for i in range(4)]
    catalog.append({'id':'c4','name':'가상 선택','credits':3,'category':'전공선택','eligible':True,
        'sections':[section('choice-mon',0,600),section('choice-tue',1,600),
            section('choice-wed',2,600),section('choice-fri',4)]})
    return catalog


def request(distribution='any', **preferences):
    return JourneyRequest.model_validate({'courseIds':[f'c{i}' for i in range(5)],
        'goalCredits':15,'distribution':distribution,'general':{'autoAdd':False},
        'preferences':{'targets':{},'timeMode':'any','preferredFreeDays':[],
            'hardFreeDays':[],**preferences}}).model_dump()


class DistributionPreferenceTests(unittest.TestCase):
    def test_any_neither_rewards_nor_penalizes_four_vs_five_days(self):
        catalog=fixture();lookup={s['id']:c for c in catalog for s in c['sections']}
        fixed=[c['sections'][0] for c in catalog[:4]]
        plans=[evaluate([*fixed,s],lookup,request()['preferences'],distribution='any') for s in catalog[-1]['sections']]
        self.assertEqual({p['metrics']['days'] for p in plans},{4,5})
        self.assertEqual({p['objectives'][1] for p in plans},{.5})
        self.assertEqual(len({tuple(p['objectives']) for p in plans}),1)
        self.assertEqual(len({p['score'] for p in plans}),1)

    def test_any_returns_day_pattern_alternative_without_forcing_five_day_A(self):
        for solver in ('legacy','ortools'):
            req=request();catalog=fixture();before=deepcopy((req,catalog))
            result=recommend_journey(req,catalog,19,solver=solver,max_seconds=5)
            self.assertEqual(result['meta']['status'],'complete')
            self.assertEqual(result['meta']['candidateCount'],4)
            self.assertEqual({p['metrics']['days'] for p in result['plans']},{4,5})
            self.assertEqual({p['objectives'][1] for p in result['plans']},{.5})
            self.assertEqual(len({p['score'] for p in result['plans']}),1)
            self.assertEqual(result['plans'][0]['metrics']['days'],4)
            for plan in result['plans']:
                self.assertEqual(plan['credits'],15)
                self.assertEqual({s['courseId'] for s in plan['sections']},set(req['courseIds']))
            self.assertEqual((req,catalog),before)

    def test_explicit_compact_and_spread_have_opposite_winners_in_both_solvers(self):
        for solver in ('legacy','ortools'):
            for distribution,days in (('compact',4),('spread',5)):
                with self.subTest(solver=solver,distribution=distribution):
                    answer=recommend_journey(request(distribution),fixture(),19,solver=solver)
                    self.assertEqual(answer['plans'][0]['metrics']['days'],days)

    def test_explicit_soft_free_day_still_matters_but_does_not_invent_other_days(self):
        for solver in ('legacy','ortools'):
            for preference in ([4],[0]):
                catalog=fixture()
                # Compare Monday-vs-Friday against fixed Tue-Thu, no unrelated day bonus.
                catalog[0]['sections']=[section('fixed-empty-monday',1,660)]
                catalog[-1]['sections']=[section('choice-mon',0,600),section('choice-fri',4)]
                answer=recommend_journey(request(preferredFreeDays=preference),catalog,19,solver=solver)
                winner=answer['plans'][0]
                self.assertIn('choice-mon' if preference==[4] else 'choice-fri',winner['id'])
                self.assertEqual(winner['objectives'][1],1)
        self.assertEqual(attendance_score([0,1],[4],'any'),attendance_score([0,1,2,3],[4],'any'))

    def test_hard_free_days_are_constraints_even_when_distribution_is_any(self):
        for solver in ('legacy','ortools'):
            result=recommend_journey(request(hardFreeDays=[4]),fixture(),19,solver=solver)
            self.assertTrue(result['plans'])
            self.assertTrue(all(4 not in p['metrics']['dayList'] for p in result['plans']))
            self.assertEqual(result['plans'][0]['objectives'][1],.5)

    def test_witness_rescores_exactly_like_recommendation_for_all_distributions(self):
        for distribution in ('any','compact','spread'):
            req=request(distribution);catalog=fixture()
            result=recommend_journey(req,catalog,19)
            for p in result['plans']:
                saved=recommend_journey(req,catalog,19,validated_plan_id=p['id'])['plans'][0]
                for field in ('objectives','metrics','score','credits'):
                    self.assertEqual(saved[field],p[field])

    def test_linear_day_guidance_matches_exact_score_differences_exhaustively(self):
        day_sets=[set(c) for count in range(1,6) for c in combinations(range(5),count)]
        for distribution in ('any','compact','spread'):
            for preferred in ([],[0],[1,4],list(range(5))):
                weights=attendance_weights(preferred,distribution)
                baseline=attendance_score(day_sets[0],preferred,distribution)-sum(weights[d] for d in day_sets[0])
                for days in day_sets:
                    self.assertAlmostEqual(attendance_score(days,preferred,distribution),baseline+sum(weights[d] for d in days))

    def test_candidate_guidance_has_no_day_bias_for_any_and_only_requested_days_for_soft(self):
        groups=[(c,c['sections']) for c in fixture()]
        fits={s['id']:(.5,[]) for _,ss in groups for s in ss}
        for preferred in ([],[4]):
            guide=candidate_guidance(groups,[],fits,{'preferredFreeDays':preferred},'any',
                {'balanced':(.45,.25,.15,.1,.05)},{},'any')[0]
            self.assertEqual(guide['days'][:4],[0,0,0,0])
            self.assertEqual(guide['days'][4],-25000 if preferred else 0)

    def test_time_any_and_taste_any_or_zero_weight_do_not_create_hidden_preferences(self):
        for mode in ('any','early','late'):
            catalog=fixture();catalog[-1]['sections']=[section('choice-early',4,540),section('choice-late',4,900)]
            for s in catalog[-1]['sections']:s['features']={'assignment':.1 if s['id']=='choice-early' else .9}
            req=request(timeMode=mode,targets={'assignment':{'value':None,'weight':3}})
            result=recommend_journey(req,catalog,19)
            if mode=='any':self.assertEqual(len({tuple(p['objectives']) for p in result['plans']}),1)
            else:self.assertIn('choice-'+mode,result['plans'][0]['id'])
            self.assertTrue(all(p['summary']['tasteEvidenceStatus']=='indifferent' for p in result['plans']))
        no_targets=recommend_journey(request(),catalog,19)
        zero_weight=recommend_journey(request(targets={'assignment':{'value':.1,'weight':0}}),catalog,19)
        self.assertEqual([p['id'] for p in no_targets['plans']],[p['id'] for p in zero_weight['plans']])
        self.assertEqual([p['score'] for p in no_targets['plans']],[p['score'] for p in zero_weight['plans']])

    def test_only_five_day_solution_remains_valid_not_infeasible(self):
        catalog=fixture();catalog[-1]['sections']=[section('must-fri',4)]
        result=recommend_journey(request(),catalog,19)
        self.assertEqual(result['plans'][0]['metrics']['days'],5)
        self.assertEqual(result['plans'][0]['metrics']['freeDays'],[])

    def test_api_cache_preferences_and_saved_scores_match_current_neutral_rules(self):
        self.addCleanup(journey_cache.forget)
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'fake.sqlite3')
            token,_=store.create_session('usaint',{'name':'가상 검수','maxCredits':19})
            catalog=fixture()
            context={'catalog':catalog,'creditLimit':19,'graduationAreas':[],'analyzer':'rules',
                'meta':{'dataVersion':'fictional-distribution-v1','analysisId':None,'policyVersion':'a'*64,
                    'sample':False,'reviewAnalysis':None,'academicConnected':True,'catalogConnected':True}}
            with patch('backend.app.main.store',return_value=store),patch(
                    'backend.app.main.journey_context',return_value=context),patch(
                    'backend.app.main.session_cookie',return_value=COOKIE),patch(
                    'backend.app.main.journey_gate',LoginGate(100)),TestClient(app) as client:
                client.cookies.set(COOKIE,token)
                csrf={'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
                req=request()
                first=client.post('/api/journey/recommend',json=req)
                self.assertEqual(first.status_code,200,first.text)
                result=first.json()
                self.assertEqual({p['metrics']['days'] for p in result['plans']},{4,5})
                cached=client.post('/api/journey/recommend',json=req).json()
                self.assertEqual(result['plans'],cached['plans'])
                spread=client.post('/api/journey/recommend',json=request('spread')).json()
                self.assertEqual(spread['plans'][0]['metrics']['days'],5)
                body={'requestId':'b'*32,'request':req,'planId':result['plans'][1]['id'],
                    'name':'가상 저장','dataVersion':result['meta']['dataVersion'],'policyVersion':'a'*64}
                saved=client.post('/api/journey/plans',json=body,headers=csrf)
                self.assertEqual(saved.status_code,200,saved.text)
                rows=client.get('/api/journey/plans').json()['items']
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]['payload']['distribution'],'any')
                self.assertEqual(rows[0]['plan']['metrics'],result['plans'][1]['metrics'])
                self.assertEqual(rows[0]['plan']['score'],result['plans'][1]['score'])


if __name__=='__main__':unittest.main()
