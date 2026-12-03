"""Small independent exhaustive oracle and bounded large synthetic fixtures, not real-school benchmarks."""
from copy import deepcopy
from itertools import product
import random
import unittest
from backend.app.engine import conflicts, evaluate
from backend.app.journey import recommend_journey


def fixtures(seed):
    rng=random.Random(seed)
    courses=[]
    for i in range(4):
        sections=[]
        for j in range(2):
            start=540+rng.randrange(8)*60
            sections.append({'id':f'c{i}-s{j}','division':str(j),'professor':'가상 교수',
                'meetings':[{'day':rng.randrange(5),'start':start,'end':start+60}],
                'features':{'assignment':rng.choice([.1,.5,.9])}})
        courses.append({'id':f'c{i}','name':f'가상 과목 {i}','category':'전공선택' if i<2 else '교양선택',
            'credits':2,'eligible':True,'sections':sections})
    req={'courseIds':['c0','c1'],'pins':{},'goalCredits':8,'distribution':'any',
        'preferences':{'targets':{'assignment':{'value':.15,'weight':3}},'timeMode':'late','preferredFreeDays':[4]},
        'general':{'autoAdd':True,'keywords':'','priorityCategory':'any','excludedCourseIds':[]}}
    return req,courses


class JourneySearchTests(unittest.TestCase):
    def test_small_exhaustive_oracle_preserves_goal_and_true_objective_winners(self):
        for seed in range(30):
            req,courses=fixtures(seed)
            if seed%3==0:req['preferences']['hardFreeDays']=[3]
            if seed%4==0:req['pins']={'c0':'c0-s0'}
            if seed%5==0:req['general']['excludedCourseIds']=['c3']
            lookup={s['id']:c for c in courses for s in c['sections']}
            groups=[]
            for c in courses:
                choices=[s for s in c['sections'] if not any(m['day'] in req['preferences'].get('hardFreeDays',[]) for m in s['meetings'])
                    and (not req['pins'].get(c['id']) or req['pins'][c['id']]==s['id'])]
                if c['id'] in req['general']['excludedCourseIds']:choices=[]
                groups.append(choices if c['id'] in req['courseIds'] else [None,*choices])
            feasible=[]
            for combo in product(*groups):
                chosen=[s for s in combo if s]
                if any(conflicts(s,chosen[:i]) for i,s in enumerate(chosen)):continue
                score=evaluate(chosen,lookup,req['preferences'])
                score['credits']=sum(lookup[s['id']]['credits'] for s in chosen)
                feasible.append(score)
            answer=recommend_journey(req,courses,18,max_seconds=10)
            with self.subTest(seed=seed):
                self.assertEqual(bool(answer['plans']),bool(feasible))
                if not feasible:continue
                credits=max(p['credits'] for p in feasible)
                optimal=[p for p in feasible if p['credits']==credits]
                w=(.45,.25,.15,.10)
                winner=max(optimal,key=lambda p:(sum(x*y for x,y in zip(w,p['objectives'])),p['objectives'][0],-p['metrics']['gapMinutes'],p['id']))
                self.assertEqual(answer['plans'][0]['id'],winner['id'])
                distinct={tuple(sorted((s['courseId'],s['professor'],tuple(sorted((m['day'],m['start'],m['end']) for m in s['meetings']))) for s in p['sections'])) for p in optimal}
                self.assertEqual(len(answer['plans']),min(3,len(distinct)))
                self.assertEqual(len({p['id'] for p in answer['plans']}), len(answer['plans']))
                for returned in answer['plans']:
                    self.assertIn(returned['id'], {p['id'] for p in optimal})
                    self.assertEqual(returned['credits'],credits)

    def test_large_catalog_explicit_candidate_cap_and_selected_course_never_dropped(self):
        req,courses=fixtures(1)
        for i in range(40):
            c=deepcopy(courses[2]);c['id']=f'large-{i}';c['name']=f'가상 교양 {i}'
            for j,s in enumerate(c['sections']):s['id']=f'large-{i}-{j}'
            courses.append(c)
        answer=recommend_journey(req,courses,18,max_seconds=10)
        self.assertTrue(answer['meta']['candidatePoolLimited']);self.assertEqual(answer['meta']['status'],'limited')
        for p in answer['plans']:self.assertTrue(set(req['courseIds']).issubset(s['courseId'] for s in p['sections']))

    def test_node_budget_and_materialized_plans_do_not_mutate_review_evidence(self):
        req,courses=fixtures(2)
        for c in courses:
            for s in c['sections']:s['reviewProfile']={'featureProfiles':{'assignment':{'support':1,'evidence':[{'quote':'가상 근거'}]}}}
        before=deepcopy(courses)
        answer=recommend_journey(req,courses,18,max_nodes=20,max_seconds=10)
        self.assertLessEqual(answer['meta']['nodes'],20)
        self.assertEqual(courses,before)
        if answer['plans']:
            answer['plans'][0]['sections'][0]['reviewProfile']['featureProfiles']['assignment']['evidence'].clear()
            self.assertEqual(courses,before)


if __name__=='__main__':unittest.main()
