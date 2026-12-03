"""Fixed authored workload. Bounded search, correctness assertions, local profiling."""
import cProfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pstats
import secrets
from time import perf_counter as monotonic
from .journey import recommend_journey
from .journey_cache import JourneyCache
from .journey_solver import load_cp_model,SolverUnavailable
from .sample_data import FEATURES
from .storage import dumps,now,save_hash

SUITE='authored-load-v1'


def workload(count,sections,*,electives=0,blocked=False):
    catalog=[]
    for c in range(count+electives):
        catalog.append({'id':f'load-{c}','name':f'가상 성능 과목 {c}','category':'전공선택' if c<count else '교양선택','credits':3,'eligible':True,
            'sections':[{'id':f'load-{c}-{s}','professor':f'가상 교수 {c}-{s}','division':str(s),
                'meetings':[{'day':c%5,'start':540+(c//5+s%4)*90,'end':615+(c//5+s%4)*90}],
                'features':{k:(.1,.5,.9)[(s+i)%3] for i,k in enumerate(FEATURES)},'featureSource':'authored-performance-values'} for s in range(sections)]})
    req={'courseIds':[c['id'] for c in catalog[:count]],'goalCredits':min(30,(count+(1 if electives else 0))*3),'pins':{},'distribution':'any',
        'general':{'autoAdd':bool(electives),'keywords':'','priorityCategory':'any','excludedCourseIds':[],'fields':[]},
        'preferences':{'targets':{'assignment':{'value':.1,'weight':3}},'blockedTimes':[{'day':d,'start':540,'end':1440} for d in range(5)] if blocked else []}}
    return req,catalog


def check_plans(request,catalog,answer):
    lookup={s['id']:(c,s) for c in catalog for s in c['sections']}
    assert len(answer['plans'])<=3
    for plan in answer['plans']:
        ids=[s['id'] for s in plan['sections']];courses=[lookup[i][0] for i in ids]
        assert set(request['courseIds']).issubset({c['id'] for c in courses})
        assert len({c['id'] for c in courses})==len(courses)
        assert sum(c['credits'] for c in courses)==plan['credits']<=request['goalCredits']
        meetings=[m for i in ids for m in lookup[i][1]['meetings']]
        overlaps=lambda a,b:a['day']==b['day'] and a['start']<b['end'] and b['start']<a['end']
        assert all(not overlaps(a,b) for index,a in enumerate(meetings) for b in meetings[index+1:])
        assert all(not overlaps(m,b) for m in meetings for b in request['preferences'].get('blockedTimes',[]))


def evaluate_case(name,request,catalog,solver,*,profile=False):
    frozen=save_hash([request,catalog]);clock=monotonic();profiler=cProfile.Profile() if profile else None
    if profiler:profiler.enable()
    try:answer=recommend_journey(request,catalog,30,solver=solver,max_seconds=.4,max_nodes=2500)
    finally:
        if profiler:profiler.disable()
    elapsed=round((monotonic()-clock)*1000,2);check_plans(request,catalog,answer)
    assert save_hash([request,catalog])==frozen
    meta=answer['meta'];top=[]
    if profiler:
        stats=pstats.Stats(profiler).stats
        for (filename,line,function),(primitive,calls,self_time,cumulative,_) in sorted(stats.items(),key=lambda item:-item[1][3]):
            if Path(filename).name not in ('journey.py','journey_solver.py','engine.py','journey_candidates.py','journey_alternatives.py'):continue
            top.append({'function':Path(filename).name+':'+function,'calls':calls,'selfMs':round(self_time*1000,2),'cumulativeMs':round(cumulative*1000,2)})
            if len(top)==8:break
    solver_meta=meta.get('solver') or {'engine':'not-needed'}
    return {'scenario':name,'requestedSolver':solver,'engine':solver_meta['engine'],'status':meta['status'],
        'elapsedMs':elapsed,'engineMs':meta.get('elapsedMs'),'courseCount':len(catalog),'sectionCount':sum(len(c['sections']) for c in catalog),
        'requiredCount':len(request['courseIds']),'plans':len(answer['plans']),'nodes':meta.get('nodes',0),'candidateCount':meta.get('candidateCount',0),
        'candidatePoolLimited':meta.get('candidatePoolLimited',False),'rankingComplete':solver_meta.get('rankingComplete',False),
        'correctnessChecked':True,'profiled':profile,'hotspots':top},answer


def run_suite(task=None):
    if task:task.check();task.progress('작성한 성능 시나리오 준비',0,9)
    scenarios=[('기본 5과목·4분반',workload(5,4)),('많은 분반 8과목·12분반',workload(8,12)),
        ('자동 교양 후보 40과목',workload(3,3,electives=40)),('모든 시간 제외·불가능 조건',workload(5,4,blocked=True))]
    started=monotonic();warm=monotonic();available=True
    try:load_cp_model()
    except SolverUnavailable:available=False
    warm_ms=round((monotonic()-warm)*1000,2)
    results=[];cache_result=None
    for solver in ('legacy','ortools'):
        if solver=='ortools' and not available:continue
        for name,(req,catalog) in scenarios:
            if task:task.check();task.progress(f'{solver} · {name}',len(results),9)
            row,answer=evaluate_case(name,req,catalog,solver,profile='8과목' in name)
            results.append(row)
            if solver=='legacy' and name.startswith('기본'):cache_result=answer
    if task:task.check();task.progress('캐시 반복 조회·동시 요청 확인',len(results),9)
    req,catalog=workload(2,2);cache_result=recommend_journey(req,catalog,30,solver='legacy')
    cache=JourneyCache();cache.put(('authored','owner'),'same',cache_result)
    t=monotonic();hits=[cache.get(('authored','owner'),'same') for _ in range(30)]
    cache_ms=round((monotonic()-t)*1000/30,3)
    assert all(h and h['meta']['recommendationCache']['hit'] for h in hits)
    assert cache.get(('authored','other'),'same') is None
    t=monotonic()
    def concurrent_case(_):
        req,catalog=workload(3,3);row,_=evaluate_case('동시 4요청',req,catalog,'legacy');return row
    with ThreadPoolExecutor(max_workers=4) as pool:concurrent=list(pool.map(concurrent_case,range(4)))
    return {'suite':SUITE,'synthetic':True,'createdAt':now(),'ortoolsAvailable':available,'solverPreparationMs':warm_ms,
        'durationMs':round((monotonic()-started)*1000,2),'cases':results,'concurrency':{'requests':4,'wallMs':round((monotonic()-t)*1000,2),'results':concurrent},
        'cache':{'requests':30,'meanLookupMs':cache_ms,'ownerIsolationChecked':True},
        'notice':'이 PC에서 작성한 가상 자료로 측정한 실행 시간입니다. 학교 조회·강의평 모델 분석 시간은 포함하지 않으며 동시 서버 부하와 프로파일러 영향이 있습니다. 제한 탐색은 전체 최적해를 보장하지 않습니다.'}


def perform_benchmark(store,current,payload,task):
    report=run_suite(task);task.committing();identifier=secrets.token_hex(16)
    with store.connection(write=True) as db:
        task.check(db)
        db.execute('INSERT INTO benchmark_runs VALUES (?,?,?,?)',(identifier,current['id'],dumps(report),now()))
        db.execute('DELETE FROM benchmark_runs WHERE user_id=? AND id NOT IN (SELECT id FROM benchmark_runs WHERE user_id=? ORDER BY rowid DESC LIMIT 10)',(current['id'],)*2)
    return {'benchmarkId':identifier,'message':'성능 측정과 조합 제약 검사를 완료했어요.'}
