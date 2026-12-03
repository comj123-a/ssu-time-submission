"""Bounded synthetic current-flow benchmark; no DB, network or school accounts."""
import json
from pathlib import Path
import sys
from time import perf_counter
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.app.journey import recommend_journey
from backend.app.engine import overlap, allowed_section


def fixture(required=8, sections=12, electives=40):
    courses=[]
    for i in range(required+electives):
        courses.append({'id':f'bench-{i}','name':f'가상 검수 과목 {i}','credits':2,
            'category':'전공선택' if i<required else '교양선택','eligible':True,
            'sections':[{'id':f'bench-{i}-{j}','division':str(j),'professor':'가상 교수',
                'features':{'assignment':[.1,.5,.9][j%3]},
                'meetings':[{'day':i%5,'start':540+(i//5)*120,'end':600+(i//5)*120}]} for j in range(sections)]})
    # Electives have supported weekday hours; avoid ever constructing impossible clock values.
    for i,c in enumerate(courses[required:]):
        for s in c['sections']:s['meetings']=[{'day':i%5,'start':900+(i%3)*60,'end':960+(i%3)*60}]
    req={'courseIds':[c['id'] for c in courses[:required]],'goalCredits':20,'distribution':'any','pins':{},
        'preferences':{'earliestStart':540,'blockedTimes':[{'day':4,'start':1200,'end':1440}]},
        'general':{'autoAdd':True,'keywords':'','priorityCategory':'any','excludedCourseIds':[]}}
    return req,courses


def checked_run(name, req, courses, **budget):
    before=json.dumps([req,courses],sort_keys=True)
    start=perf_counter();result=recommend_journey(req,courses,30,**budget);elapsed=perf_counter()-start
    for p in result['plans']:
        ids=[s['courseId'] for s in p['sections']]
        assert set(req['courseIds']).issubset(ids) and len(ids)==len(set(ids)) and p['credits']<=req['goalCredits']
        assert all(allowed_section(s,req['preferences']) for s in p['sections'])
        assert all(any(s['courseId']==cid and s['id']==sid for s in p['sections']) for cid,sid in req['pins'].items())
        meetings=[m for s in p['sections'] for m in s['meetings']]
        assert not any(overlap(a,b) for i,a in enumerate(meetings) for b in meetings[i+1:])
    assert before==json.dumps([req,courses],sort_keys=True)
    assert result['meta'].get('nodes',0)<=budget.get('max_nodes',80000)
    if result['meta']['status']=='limited':assert result['meta'].get('conflictCore') is None
    return {'scenario':name,'seconds':round(elapsed,4),'status':result['meta']['status'],
        'plans':len(result['plans']),'nodes':result['meta'].get('nodes',0),
        'solver':result['meta'].get('solver'), 'nodeMetric':result['meta'].get('nodeMetric'),
        'bestReturnedScore':max((p['score'] for p in result['plans']),default=None),
        'bestReturnedCredits':max((p['credits'] for p in result['plans']),default=None),
        'poolLimited':result['meta'].get('candidatePoolLimited',False),'invariantsPassed':True}


def main():
    req,courses=fixture();results=[checked_run('8×12 sections + 40 electives',req,courses,max_nodes=12000,max_seconds=1)]
    req['pins']={c['id']:c['sections'][0]['id'] for c in courses[:8]}
    results.append(checked_run('same scale with 8 locks',req,courses,max_nodes=12000,max_seconds=1))
    req['preferences']['blockedTimes']=[{'day':0,'start':540,'end':1440}]
    results.append(checked_run('locked course conflicts with personal time',req,courses,max_nodes=12000,max_seconds=1))
    print(json.dumps({'ok':True,'synthetic':True,'optimalityOrRealSchoolPerformanceVerified':False,'results':results},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
