"""Small exhaustive synthetic preference checks, no model, DB or school connection."""
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.journey import recommend_journey
from backend.app.main import JourneyRequest
from backend.app.sample_data import FEATURES
from backend.app.journey_solver import load_cp_model


def catalog(feature='assignment'):
    return [{'id':'fictional-choice', 'name':'검증 전용 가상 수업', 'category':'전공선택',
             'credits':3, 'eligible':True, 'sections':[
                 {'id':name, 'professor':'가상 교수', 'division':name,
                  'meetings':[{'day':0, 'start':720, 'end':780}],
                  'features':{feature:value}, 'featureSource':'synthetic-manual-values'}
                 for name, value in (('low',.1), ('medium',.5), ('high',.9))]}]


def request(targets):
    return JourneyRequest.model_validate({'courseIds':['fictional-choice'], 'goalCredits':3,
        'general':{'autoAdd':False}, 'preferences':{'targets':targets}}).model_dump()


def run_case(req, courses, solver):
    before = deepcopy((req, courses))
    result = recommend_journey(req, courses, 19, solver=solver, max_seconds=5)
    assert (req, courses) == before, 'recommendation mutated input'
    if solver == 'ortools' and result['plans']:
        assert result['meta']['solver']['engine'] == 'ortools-cp-sat', 'unexpected fallback'
    assert len(result['plans']) <= 3
    for plan in result['plans']:
        assert plan['credits'] == 3 and len(plan['sections']) == 1
        restored = recommend_journey(req, courses, 19, validated_plan_id=plan['id'])['plans'][0]
        assert (restored['score'],restored['metrics']) == (plan['score'],plan['metrics'])
    return result


def check(solvers=('legacy','ortools')):
    if 'ortools' in solvers: load_cp_model()  # Never report CP verification through fallback.
    results = []
    for solver in solvers:
        for feature in FEATURES:
            for wanted, expected in ((.15,'low'),(.5,'medium'),(.85,'high')):
                answer = run_case(request({feature:{'value':wanted,'weight':1}}), catalog(feature), solver)
                winner = answer['plans'][0]
                assert winner['sections'][0]['id'] == expected, (solver, feature, wanted)
                assert winner['metrics']['observedFit'] == (100 if expected == 'medium' else 95)
                assert winner['metrics']['evidenceCoverage'] == 100
                results.append({'solver':solver,'scenario':feature,'target':wanted,'winner':expected})

        courses = catalog()
        courses[0]['sections'] = [courses[0]['sections'][0],courses[0]['sections'][2]]
        for section in courses[0]['sections']:
            section['features']['teamwork'] = 1 - section['features']['assignment']
        for starred, expected in (('assignment','low'),('teamwork','high')):
            targets = {key:{'value':.15,'weight':3 if key == starred else 1} for key in ('assignment','teamwork')}
            answer = run_case(request(targets), courses, solver)
            assert answer['plans'][0]['sections'][0]['id'] == expected
            results.append({'solver':solver,'scenario':'star-'+starred,'winner':expected})

        indifferent = run_case(request({}), courses, solver)
        for label, target in (('any',{'value':None,'weight':3}),('zero-weight',{'value':.15,'weight':0})):
            answer = run_case(request({'assignment':target}), courses, solver)
            assert [(p['id'],p['score']) for p in answer['plans']] == [(p['id'],p['score']) for p in indifferent['plans']]
            assert all(p['metrics']['observedFit'] is None for p in answer['plans'])
            results.append({'solver':solver,'scenario':label})

        req = request({'assignment':{'value':.85,'weight':3}})
        req['pins'] = {'fictional-choice':'low'}
        assert run_case(req, courses, solver)['plans'][0]['sections'][0]['id'] == 'low'
        results.append({'solver':solver,'scenario':'pin-over-taste'})
        req['preferences']['hardFreeDays'] = [0]
        assert run_case(req, courses, solver)['plans'] == []
        results.append({'solver':solver,'scenario':'hard-free-over-taste'})

        for course in courses:
            for section in course['sections']: section['features'] = None
        answer = run_case(request({'assignment':{'value':.15,'weight':3}}), courses, solver)
        assert all(p['metrics']['observedFit'] is None and p['metrics']['evidenceCoverage'] == 0 for p in answer['plans'])
        assert all(p['summary']['tasteEvidenceStatus'] == 'missing' for p in answer['plans'])
        results.append({'solver':solver,'scenario':'missing-is-not-medium'})
    return {'ok':True, 'checks':len(results), 'synthetic':True, 'schoolNetworkUsed':False,
            'modelRequired':False, 'realReviewAccuracyVerified':False, 'results':results}


if __name__ == '__main__':
    print(json.dumps(check(), ensure_ascii=False, indent=2))
