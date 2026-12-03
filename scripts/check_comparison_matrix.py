"""Deterministic synthetic API transitions against an independent tiny brute-force oracle.

No real reviews, external models, school login or user DB. Generated catalogs are
injected at the data boundary; the real HTTP schemas, guards, engine and cache run.
"""
from copy import deepcopy
from itertools import product
import json
from math import ceil
import os
from pathlib import Path
import random
import sys
import tempfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from backend.app.main import app,database,JourneyRequest,journey_cache
from backend.app.academic import LoginGate
from backend.app.sample_data import FEATURES
from backend.app.journey_solver import load_cp_model

WEIGHTS={'balanced':(.45,.25,.15,.10,.05),'taste':(.70,.10,.10,.05,.05),'lifestyle':(.20,.45,.20,.10,.05)}


def world(seed, *, missing=False):
    rng=random.Random(seed)
    catalog=[];count=1+seed%4
    for c in range(count+2):
        optional=c>=count
        course={'id':f'c{c}','name':f'가상 과목 {c}','category':'교양선택' if optional else '전공선택',
            'credits':(1 if c%2 else 2) if optional else (2.5 if seed%11==0 and c==0 else 3),
            'eligible':True,'generalFields':['science' if c%2 else 'society'],'sections':[]}
        for s in range(1+(seed+c)%3):
            start=rng.choice([540,630,720,810,900,1080,1320,1365])
            values={key:None if missing or rng.random()<.2 else rng.choice([.1,.5,.9]) for key in FEATURES}
            course['sections'].append({'id':f'c{c}s{s}','professor':f'가상 교수 {c}-{s}', 'division':str(s),
                'meetings':[{'day':rng.randrange(5),'start':start,'end':start+75}],
                'features':values,'featureSource':'authored-matrix-values'})
        catalog.append(course)
    required=catalog[:count];total=sum(c['credits'] for c in required)
    req=JourneyRequest.model_validate({'courseIds':[c['id'] for c in required],
        'goalCredits':ceil(total)+(2 if seed%3 else 0),'distribution':['any','compact','spread'][seed%3],
        'general':{'autoAdd':seed%3!=0,'fields':['science'] if seed%5==0 else [],
            'excludedCourseIds':[catalog[-1]['id']] if seed%7==0 else []},
        'preferences':{'priority':['balanced','taste','lifestyle'][seed%3],
            'timeMode':['any','early','late'][seed%3], 'preferredFreeDays':[seed%5] if seed%2 else [],
            'hardFreeDays':[4] if seed%4==0 else [],
            'blockedTimes':[{'day':0,'start':600,'end':630}] if seed%6==0 else [],
            'earliestStart':630 if seed%8==0 else 540,
            'targets':{k:{'value':rng.choice([.15,.5,.85,None]),'weight':rng.choice([1,3])} for k in FEATURES}}}).model_dump()
    context={'catalog':catalog,'analyzer':'rules','creditLimit':30,'graduationAreas':[],
        'meta':{'sample':True,'academicConnected':False,'syntheticReviewDemo':True,
            'dataVersion':f'matrix-{seed}','reviewAnalysis':{'fingerprint':f'{seed:064x}',
                'analyzer':'rules','algorithmVersion':'authored-matrix-only'}}}
    return req,context


def feasible(req,catalog):
    """Independent enumeration: no production validate/evaluate/fit/score helpers."""
    prefs=req['preferences'];choices=[]
    for c in catalog:
        required=c['id'] in req['courseIds']
        if not required and (not req['general']['autoAdd'] or c['category']!='교양선택'
            or c['id'] in req['general']['excludedCourseIds'] or
            req['general']['fields'] and not set(req['general']['fields']).intersection(c['generalFields'])):continue
        options=[]
        for s in c['sections']:
            if c['id'] in req['pins'] and req['pins'][c['id']]!=s['id']:continue
            if any(m['day'] in prefs.get('hardFreeDays',[]) or m['start']<prefs.get('earliestStart',540)
                or any(m['day']==b['day'] and m['start']<b['end'] and b['start']<m['end'] for b in prefs.get('blockedTimes',[])) for m in s['meetings']):continue
            options.append((c,s))
        choices.append(options if required else [None,*options])
    valid=[]
    for selection in product(*choices):
        selection=[r for r in selection if r]
        credits=sum(c['credits'] for c,s in selection)
        if not selection or len(selection)>10 or credits>req['goalCredits']:continue
        slots=[m for c,s in selection for m in s['meetings']]
        if any(a['day']==b['day'] and a['start']<b['end'] and b['start']<a['end'] for i,a in enumerate(slots) for b in slots[i+1:]):continue
        valid.append(selection)
    if not valid:return []
    maximum=max(sum(c['credits'] for c,s in rows) for rows in valid)
    return [rows for rows in valid if sum(c['credits'] for c,s in rows)==maximum]


def measured(rows,req,priority):
    prefs=req['preferences'];targets={k:t for k,t in prefs.get('targets',{}).items() if t['value'] is not None and t.get('weight',1)>0}
    known=[];fits=[];active=0
    for c,s in rows:
        score=weight=0
        for key,t in targets.items():
            w=t.get('weight',1);actual=(s.get('features') or {}).get(key)
            active+=w;weight+=w
            score+=w*(.5 if actual is None else 1-abs(t['value']-actual))
            if actual is not None:known.append((w,1-abs(t['value']-actual)))
        fits.append(score/weight if weight else .5)
    evidence=sum(w for w,u in known)
    observed=round(100*sum(w*u for w,u in known)/evidence) if evidence else None
    slots=[m for c,s in rows for m in s['meetings']];days={m['day'] for m in slots}
    preferred=set(prefs.get('preferredFreeDays',[]));free=len(preferred-days)/len(preferred) if preferred else .5
    distribution=req['distribution']
    attendance=free if distribution=='any' else (.55*((5-len(days))/4 if distribution=='compact' else len(days)/5)+.45*free if preferred else (5-len(days))/4 if distribution=='compact' else len(days)/5)
    daily=[sorted((m for m in slots if m['day']==d),key=lambda m:m['start']) for d in days]
    gaps=sum(b['start']-a['end'] for row in daily for a,b in zip(row,row[1:]))
    mode=prefs.get('timeMode','any')
    time=.5 if mode=='any' else max(0,min(1,(1440-sum(row[-1]['end'] for row in daily)/len(daily))/900)) if mode=='early' else max(0,min(1,(sum(row[0]['start'] for row in daily)/len(daily)-540)/900))
    values=[sum(fits)/len(fits),attendance,time,max(0,1-gaps/600),0]
    score=sum(a*b for a,b in zip(values,WEIGHTS[priority]))*100
    return {'observedFit':observed,'evidenceCoverage':round(100*evidence/active) if active else None,
        'score':score,'credits':sum(c['credits'] for c,s in rows),'days':len(days),'gapMinutes':gaps,
        'earliestStart':min(m['start'] for m in slots),'latestEnd':max(m['end'] for m in slots)}


def verify_plan(plan,req,catalog):
    lookup={s['id']:(c,s) for c in catalog for s in c['sections']}
    assert plan['id']=='|'.join(sorted(s['id'] for s in plan['sections']))
    rows=[lookup[s['id']] for s in plan['sections']]
    valid_ids={'|'.join(sorted(s['id'] for c,s in item)) for item in feasible(req,catalog)}
    assert plan['id'] in valid_ids, 'returned a nonmaximal or invalid-credit plan'
    expected=measured(rows,req,plan['scoreBreakdown']['appliedPriority'])
    assert abs(plan['score']-expected['score'])<=.500001, ('score',plan['score'],expected)
    assert abs(sum(c['contribution'] for c in plan['scoreBreakdown']['components'])-expected['score'])<.00001
    for key in ('observedFit','evidenceCoverage','days','gapMinutes','earliestStart','latestEnd'):
        assert plan['metrics'][key]==expected[key],(key,plan['metrics'][key],expected[key])
    assert plan['credits']==expected['credits']


def check():
    load_cp_model()
    records=[]
    artifact=ROOT/'artifacts/comparison-matrix';artifact.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=artifact) as folder,patch.dict(os.environ,{
        'SSU_DATABASE_PATH':str(Path(folder)/'matrix.sqlite3'),'SSU_ENABLE_USAINT':'0',
        'SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS':'0','SSU_PRIVATE_REVIEW_PILOT':'0','SSU_SYNTHETIC_REVIEW_DEMO':'0'}),\
        patch('backend.app.main.action_gate',LoginGate(limit=10000)),\
        patch('backend.app.main.journey_gate',LoginGate(limit=10000)),TestClient(app) as client:
        database.cache_clear();journey_cache.forget()
        client.post('/api/auth/demo',json={});me=client.get('/api/auth/me').json()
        headers={'X-SSU-CSRF':me['csrf']}
        cases=[]
        for i,(feature,value,important,priority) in enumerate(product(FEATURES,[.15,.5,.85,None],[False,True],WEIGHTS)):
            cases.append(('legacy',1+i%32,feature,value,important,priority,False))
        for i,(feature,value) in enumerate(product(FEATURES,[.15,.5,.85,None])):
            cases.append(('ortools',1+i%16,feature,value,bool(i%2),'taste',False))
        for seed in range(1,13):
            cases.append(('legacy',seed,'teamwork',.15,True,'taste',True))
        for engine,seed,feature,value,important,priority,missing in cases:
            req,context=world(seed,missing=missing);req['preferences']['priority']=priority
            original=deepcopy((req,context));valid=feasible(req,context['catalog'])
            label={'engine':engine,'seed':seed,'feature':feature,'value':value,'important':important,'priority':priority,'missing':missing}
            try:
                with patch.dict(os.environ,{'SSU_JOURNEY_SOLVER':engine}),patch('backend.app.main.journey_context',side_effect=lambda _:deepcopy(context)):
                    response=client.post('/api/journey/recommend',json=req)
                    assert response.status_code==200,response.text
                    baseline=response.json()
                    if not valid:
                        assert not baseline['plans'];records.append({**label,'status':'infeasible'});continue
                    assert baseline['plans']
                    # Compare arbitrary alternatives too, not just the first winner.
                    base=baseline['plans'][(seed-1)%len(baseline['plans'])]
                    version=baseline['meta']['reviewAnalysis']['fingerprint']
                    body={'request':req,'planId':base['id'],'dataVersion':context['meta']['dataVersion'],
                        'reviewVersion':version,'feature':feature,'value':value,'important':important}
                    r=client.post('/api/journey/compare-taste',headers=headers,json=body)
                    assert r.status_code==200,r.text
                    answer=r.json();updated=deepcopy(req)
                    updated['preferences']['targets'][feature]={'value':value,'weight':0 if value is None else 3 if important else 1}
                    assert answer['request']==updated
                    assert answer['before']['id']==answer['beforeReevaluated']['id']==base['id']
                    assert answer['result']['plans']
                    assert len({p['id'] for p in answer['result']['plans']})==len(answer['result']['plans'])
                    for plan in answer['result']['plans']:verify_plan(plan,updated,context['catalog'])
                    # The baseline may have fewer elective credits than a newly found plan only when bounded.
                    verify_plan(answer['beforeReevaluated'],updated,context['catalog'])
                    candidates=feasible(updated,context['catalog'])
                    has_evidence=any(measured(rows,updated,'balanced')['observedFit'] is not None for rows in candidates)
                    applied='balanced' if priority=='taste' and not has_evidence else priority
                    expected=max(measured(rows,updated,applied)['score'] for rows in candidates)
                    actual=answer['result']['plans'][0]
                    assert abs(actual['score']-expected)<=.500001,('winner-not-optimal',actual['score'],expected)
                    assert abs(sum(c['contribution'] for c in actual['scoreBreakdown']['components'])-expected)<.00001, 'unrounded winner not optimal'
                    if engine=='ortools':assert answer['result']['meta']['solver']['engine']=='ortools-cp-sat'
                    assert (req,context)==original,'input mutation'
                    assert client.get('/api/journey/plans').json()['items']==[]
                    records.append({**label,'status':'passed','plans':len(answer['result']['plans']),
                        'changed':base['id']!=actual['id'],'observedBefore':answer['beforeReevaluated']['metrics']['observedFit'],
                        'observedAfter':actual['metrics']['observedFit']})
            except Exception as error:
                report={'ok':False,'failedCase':label,'reason':str(error),'completed':len(records),'records':records}
                (artifact/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
                raise
    return {'ok':True,'checks':len(records),'transitions':sum(r['status']=='passed' for r in records),
        'infeasible':sum(r['status']=='infeasible' for r in records),'solvers':sorted({r['engine'] for r in records}),
        'planCounts':sorted({r['plans'] for r in records if r['status']=='passed'}),
        'schoolNetworkUsed':False,'externalModelsUsed':False,'realReviewAccuracyVerified':False,'records':records}


if __name__=='__main__':
    result=check()
    (ROOT/'artifacts/comparison-matrix/report.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:v for k,v in result.items() if k!='records'},ensure_ascii=False,indent=2))
