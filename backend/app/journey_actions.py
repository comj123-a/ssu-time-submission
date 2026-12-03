"""Read-only counterfactuals and one-elective swaps; caller explicitly applies."""
from copy import deepcopy
from decimal import Decimal
from time import monotonic

from .engine import RecommendationError
from .journey_explanations import plan_summary
from .storage import save_hash
from .journey_solver import load_cp_model, SolverUnavailable

DAYS = ['월','화','수','목','금']


def recovery_variants(payload, catalog):
    """A bounded menu, not a proof that these are all/minimal possible changes."""
    prefs = payload['preferences']
    names = {c['id']:c['name'] for c in catalog}
    families = []
    hard = prefs.get('hardFreeDays', [])
    if hard:
        value = deepcopy(payload)
        value['preferences']['hardFreeDays'] = []
        families.append([(value, ['·'.join(DAYS[d] for d in hard)+'요일 필수 공강을 선호 조건으로 변경'])])
    if payload['pins']:
        pins = []
        for cid in payload['pins']:
            value = deepcopy(payload)
            del value['pins'][cid]
            pins.append((value, [names[cid]+' 분반 잠금 해제']))
        if len(payload['pins'])>1:
            value=deepcopy(payload);value['pins']={}
            pins.insert(0,(value,['모든 분반 잠금 해제 ('+str(len(payload['pins']))+'개)']))
        families.append(pins)
    if prefs.get('earliestStart',540)>540:
        value=deepcopy(payload);value['preferences']['earliestStart']=540
        families.append([(value,['첫 수업 한도를 09:00 이후로 변경'])])
    slots=prefs.get('blockedTimes',[])
    if slots:
        slots_family=[]
        for i, slot in enumerate(slots):
            value=deepcopy(payload);value['preferences']['blockedTimes']=slots[:i]+slots[i+1:]
            clock=lambda m:f'{m//60:02}:{m%60:02}'
            slots_family.append((value,[f"{DAYS[slot['day']]}요일 {clock(slot['start'])}–{clock(slot['end'])} 피할 시간 해제"]))
        if len(slots)>1:
            value=deepcopy(payload);value['preferences']['blockedTimes']=[]
            slots_family.insert(0,(value,['피할 시간 조건 모두 해제 ('+str(len(slots))+'개)']))
        families.append(slots_family)
    variants=[]
    # One candidate from each family first, so ten locks cannot hide a time fix.
    for i in range(max((len(f) for f in families),default=0)):
        variants.extend(f[i] for f in families if i<len(f))
    combined=deepcopy(payload);changes=[]
    for family in families:
        candidate, labels=family[0]
        if candidate['pins'] != payload['pins']:
            combined['pins']={}
            changes.append('모든 분반 잠금 해제')
        for key in ('hardFreeDays','blockedTimes','earliestStart'):
            if candidate['preferences'].get(key) != prefs.get(key):
                combined['preferences'][key]=[] if key!='earliestStart' else 540
        changes.extend(labels if candidate['pins']==payload['pins'] else [])
    if len(families)>1:
        variants.insert(min(4,len(variants)),(combined,changes))
    seen=set()
    for value, labels in variants:
        identity=save_hash(value)
        if identity not in seen:
            seen.add(identity)
            yield value, labels


def suggest_recovery(payload, catalog, baseline, probe, *, max_seconds=3, max_probes=10):
    if baseline['plans']:
        return {'status':'not-needed','suggestions':[],'testedCount':0,
                'message':'현재 조건으로 이미 가능한 시간표가 있어요.'}
    if baseline['meta']['status']!='infeasible':
        return {'status':'unknown','suggestions':[],'testedCount':0,
                'message':'탐색이 끝나지 않아 조건 충돌이 확정되지 않았어요. 먼저 다시 추천해 주세요.'}
    # A first CP import can exceed a short probe budget. Warm only this explicit
    # action, retaining the documented DFS fallback when not installed.
    try:
        load_cp_model()
    except SolverUnavailable:
        pass
    deadline=monotonic()+max_seconds
    suggestions=[];tested=0
    variants=list(recovery_variants(payload,catalog))
    for value, changes in variants:
        if tested>=max_probes or monotonic()>=deadline or len(suggestions)>=3:
            break
        answer=probe(value,min(.4,max(0,deadline-monotonic())))
        tested+=1
        if answer['plans']:
            # Include an actual witness, not an invented number of possibilities.
            suggestions.append({'id':save_hash(value)[:16], 'changes':changes,
                                'request':value,'result':answer})
    return {'status':'ok' if suggestions else 'not-found','suggestions':suggestions,
            'testedCount':tested,'candidateCount':len(variants),
            'limited':tested<len(variants),
            'message':'과목·목표 학점·수업 취향은 유지해요. 확인 버튼을 누르기 전에는 변경하지 않아요.' if suggestions
                else '확인한 범위에서 해결안을 찾지 못했어요. 과목이나 조건을 직접 살펴봐 주세요.'}


def replace_elective(payload, catalog, base, target_id, probe, materialize):
    target=next((s for s in base['sections'] if s['courseId']==target_id),None)
    if (not target or target_id not in base['addedCourseIds'] or target_id in payload['courseIds']
            or target_id in payload['pins'] or target.get('category') != '교양선택'):
        raise RecommendationError('자동 추가한 잠기지 않은 교양만 교체할 수 있어요.','replacement_not_allowed')
    excluded=payload['general']['excludedCourseIds']
    if target_id not in excluded and len(excluded)>=30:
        raise RecommendationError('제외한 교양이 30개예요. 교양 설정에서 먼저 정리해 주세요.','exclusion_limit')
    proposed=deepcopy(payload)
    proposed['general']['excludedCourseIds']=list(dict.fromkeys([*excluded,target_id]))
    retained=[s for s in base['sections'] if s['courseId']!=target_id]
    temporary=deepcopy(proposed)
    temporary['courseIds']=[s['courseId'] for s in retained]
    temporary['pins']={s['courseId']:s['id'] for s in retained}
    temporary['goalCredits']=base['credits']
    temporary['general']['autoAdd']=True
    # Exactly one same-credit elective: the goal cannot be filled by two small
    # replacements or by silently dropping another auto-added course.
    # Excluded courses remain in the validation catalog even if their credits
    # differ. The solver still cannot select them.
    allowed={s['courseId'] for s in retained}|{target_id}|set(excluded)
    subset=[c for c in catalog if c['id'] in allowed or Decimal(str(c['credits']))==Decimal(str(target['credits']))]
    answer=probe(temporary,subset)
    plans=[]
    for candidate in answer['plans']:
        if candidate['credits']!=base['credits'] or len(candidate['addedCourseIds'])!=1:
            continue
        if target_id in {s['courseId'] for s in candidate['sections']}:
            continue
        plan=materialize(proposed,candidate['id'])['plans'][0]
        plan.update(kind='replacement',title='교양 교체안')
        plan['summary']=plan_summary(plan,base,proposed['preferences'],proposed['distribution'])
        plan['tradeoffs']=plan['summary']['comparison']
        plans.append(plan)
    if not plans:
        return {'status':'not-found','message':'다른 수업과 학점을 그대로 유지하는 대체 교양을 현재 탐색 범위에서 찾지 못했어요.',
                'plans':[]}
    result=materialize(proposed,plans[0]['id'])
    result['plans']=plans
    result['meta'].update(status=answer['meta']['status'],solver=answer['meta']['solver'],
        fewerPlansReason=None,replacement={'removedCourseId':target_id,'retainedSectionIds':[s['id'] for s in retained]},
        candidatePoolLimited=answer['meta'].get('candidatePoolLimited',False))
    return {'status':'ok','request':proposed,'result':result,
            'message':'이번 교체에서는 다른 수업과 학점을 유지해요. 전체 재추천에서는 잠그지 않은 수업이 바뀔 수 있어요.'}
