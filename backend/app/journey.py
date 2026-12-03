"""Desktop flow: bounded elective combinations with explicit externally reviewed constraints."""
from collections import Counter
from copy import deepcopy
from math import log, sqrt
import re
import os
from time import monotonic
from .engine import RecommendationError, conflicts, evaluate, validate, section_fit, allowed_section
from .journey_explanations import plan_summary, score_breakdown
from .journey_conflicts import conflict_core
from .journey_solver import search as solve_candidates, SolverUnavailable, candidate_guidance
from .journey_witness import validate_witness
from .journey_candidates import MAX_ELECTIVE_COURSES, equivalent_sections, compatible_elective_sections
from .journey_alternatives import AlternativePool, choose_alternatives, signature


def automatic_elective_sections(course, general):
    """School scope membership is server-derived; direct picks bypass only this filter."""
    fields = set(general.get('fields', []))
    return [s for s in course['sections'] if s.get('autoEligible', True)
            and (not fields or fields.intersection(s.get('generalFields', course.get('generalFields', []))))]


def keyword_scores(courses, keywords):
    """Small, deterministic TF-IDF over supplied course metadata; no network or new dependency."""
    tokens = lambda text: re.findall(r"[a-z0-9가-힣]+", text.casefold())
    docs = [Counter(tokens(" ".join(str(c.get(k, "")) for k in ("name", "category", "description")))) for c in courses]
    query = Counter(tokens(keywords))
    # Korean metadata is often unspaced (e.g. 심리학, 영화로보는...). Add only
    # literal Hangul substring occurrences, not invented semantic matches.
    for doc in docs:
        for word in query:
            if re.fullmatch(r'[가-힣]{2,}', word) and word not in doc:
                count = sum(n for token, n in doc.items() if word in token)
                if count:
                    doc[word] = count
    vocabulary = set(query).union(*(set(d) for d in docs))
    idf = {word: log((1 + len(docs)) / (1 + sum(word in d for d in docs))) + 1 for word in vocabulary}
    vector = lambda counts: {word: count * idf[word] for word, count in counts.items()}
    q = vector(query)
    norm = lambda v: sqrt(sum(x*x for x in v.values()))
    scores = {}
    for course, doc in zip(courses, docs):
        v = vector(doc)
        denominator = norm(v) * norm(q)
        scores[course["id"]] = sum(value * v.get(word, 0) for word, value in q.items()) / denominator if denominator else 0.0
    return scores


def validate_journey(payload, catalog, credit_limit):
    required, pins, preferences, required_credits = validate(payload, catalog, credit_limit)
    goal = payload["goalCredits"]
    if goal > credit_limit:
        raise RecommendationError("목표 학점이 현재 확인된 수강 한도를 넘었습니다.", "credit_limit")
    if required_credits > goal:
        raise RecommendationError("직접 선택한 과목의 학점이 목표 학점보다 많습니다. 선택 과목이나 목표를 직접 조정해 주세요.", "goal_too_small")
    general = payload["general"]
    fields = general.get('fields', [])
    if (not isinstance(fields, list) or len(fields) > 3
            or any(not isinstance(f, str) or not f.strip() or len(f) > 200 for f in fields)
            or len(fields) != len(set(fields))):
        raise RecommendationError('교양선택 분야는 서로 다른 분야를 최대 3개 골라 주세요.')
    lookup = {c["id"]: c for c in catalog}
    if any(cid not in lookup or not lookup[cid]["category"].startswith("교양") for cid in general["excludedCourseIds"]):
        raise RecommendationError("제외 교양은 현재 목록의 교양 과목이어야 합니다.")
    if set(general["excludedCourseIds"]) & {c["id"] for c in required}:
        raise RecommendationError("직접 선택한 교양을 동시에 제외할 수 없습니다.")
    if len(general['excludedCourseIds']) != len(set(general['excludedCourseIds'])):
        raise RecommendationError('제외 교양을 중복 입력할 수 없습니다.')
    groups=[c['requiredGroup'] for c in required if c.get('requiredGroup')]
    if len(groups)!=len(set(groups)):
        raise RecommendationError('같은 교양필수 교과목군은 한 과목만 선택할 수 있어요.','duplicate_required_group')
    return required, pins, preferences, required_credits


def recommend_journey(payload, catalog, credit_limit, *, graduation_areas=None, graduation_diversity=None,
                      max_nodes=80_000, max_seconds=3, solver=None, validated_plan_id=None):
    required, pins, preferences, required_credits = validate_journey(payload,catalog,credit_limit)
    goal = payload['goalCredits']
    general = payload['general']
    hard = set(preferences.get("hardFreeDays", []))
    raw_options = lambda course: [s for s in course["sections"] if (not pins.get(course["id"]) or pins[course["id"]] == s["id"])
                                 and allowed_section(s, preferences)]
    raw_groups = [(c, raw_options(c)) for c in required]
    reduced_groups = [(c, equivalent_sections(choices)) for c, choices in raw_groups]
    options_cache = {c['id']: choices for c, choices in raw_groups}
    def options(course):
        if course['id'] not in options_cache:
            automatic = {s['id'] for s in automatic_elective_sections(course, general)}
            options_cache[course['id']] = compatible_elective_sections(course,
                [s for s in raw_options(course) if s['id'] in automatic], reduced_groups)
        return options_cache[course['id']]
    # Required general courses are explicit user choices, never credit fillers.
    candidates = [c for c in catalog if c["category"] == "교양선택" and c.get("eligible")
                  and c["id"] not in payload["courseIds"] and c["id"] not in general["excludedCourseIds"]
                  and c['credits'] <= goal - required_credits and options(c)] if general["autoAdd"] else []
    keyword = keyword_scores(candidates, general["keywords"])
    # Accept old saved requests without letting their 교양필수 priority restore
    # the previous mixed automatic pool.
    category = "교양선택" if general["priorityCategory"] == "교양필수" else general["priorityCategory"]
    graduation_areas = graduation_areas or []
    remaining_areas = [a for a in graduation_areas if a['remainingCredits'] > 0]
    diversity = graduation_diversity or {}
    completed_areas=set(diversity.get('completedAreas',[]))
    course_areas=diversity.get('courseAreas',{})
    remaining_count=max(0,diversity.get('requiredCount',0)-len(completed_areas))
    area_ids = {cid for a in remaining_areas for cid in a['courseIds']}
    candidates.sort(key=lambda c: (-(c['id'] in area_ids), -(c["category"] == category), -keyword[c["id"]], c["id"]))
    pool_limited = len(candidates) > MAX_ELECTIVE_COURSES
    # Reserve representatives so one required-course group cannot occupy the entire
    # bounded pool when only one course in that group may be added.
    reserved = []
    for area in remaining_areas:
        match = next((c for c in candidates if c['id'] in area['courseIds']), None)
        if match and match not in reserved:reserved.append(match)
    seen_groups = set()
    for c in candidates:
        if c.get('requiredGroup') and c['requiredGroup'] not in seen_groups:
            seen_groups.add(c['requiredGroup'])
            if c not in reserved:reserved.append(c)
    if remaining_count:
        represented=set()
        for c in candidates:
            area=course_areas.get(c['id'])
            if area and area not in completed_areas and area not in represented:
                represented.add(area)
                if c not in reserved:reserved.append(c)
    candidates = reserved + [c for c in candidates if c not in reserved]
    all_candidates = candidates[:]
    candidates = candidates[:MAX_ELECTIVE_COURSES]
    groups = raw_groups if validated_plan_id is not None else reduced_groups
    if any(not choices for _, choices in groups):
        if validated_plan_id is not None:
            raise RecommendationError('현재 필수 조건을 지킬 수 없는 시간표입니다.', 'plan_changed')
        blocked = [c['name'] for c, choices in groups if not choices]
        reason = '공강·개인 일정·첫 수업 한도 또는 잠금 조건을 만족하는 분반이 없어요.'
        return {"plans":[], "meta":{"status":"infeasible", "reason":' · '.join(blocked) + ': ' + reason,
                "goalCredits":goal, "dataVersion":"synthetic-catalog-v1", "academicConnected":False, "embeddingsConnected":False,
                "solver":{"engine":"constraint-precheck", "feasibility":"INFEASIBLE", "rankingComplete":True, "creditOptimal":False}}}
    groups.sort(key=lambda item: (len(item[1]), item[0]["id"]))
    candidate_groups = [(c, equivalent_sections(options(c))) for c in candidates]
    pruned_sections = sum(len(raw) - len(reduced) for (_, raw), (_, reduced) in zip(raw_groups, reduced_groups))
    pruned_sections += sum(len(options(c)) - len(choices) for c, choices in candidate_groups)
    section_to_course = {s["id"]: c for c in catalog for s in c["sections"]}
    sections_by_id = {s['id']: s for c in catalog for s in c['sections']}
    fit_cache = {s['id']: section_fit(s, preferences.get('targets', {})) for c in catalog for s in c['sections']}
    collision_cache = {}
    def collides(section, chosen):
        for other in chosen:
            key = tuple(sorted((section['id'], other['id'])))
            if key not in collision_cache: collision_cache[key] = conflicts(section, [other])
            if collision_cache[key]: return True
        return False
    started = monotonic()
    deadline = started + max_seconds
    nodes, valid_count, limited, best_shortfall = 0, 0, False, None
    winners = {}
    alternative_pool = AlternativePool()
    priority = preferences.get('priority', 'balanced')
    active_targets = {k for k, item in preferences.get('targets', {}).items()
        if item.get('value') is not None and item.get('weight', 1) > 0}
    has_taste_evidence = any((s.get('features') or {}).get(k) is not None
        for _, sections in [*groups, *candidate_groups] for s in sections for k in active_targets)
    applied_priority = 'balanced' if priority == 'taste' and not has_taste_evidence else priority
    main_weights = {'balanced':(.45,.25,.15,.10,.05),
        'taste':(.70,.10,.10,.05,.05), 'lifestyle':(.20,.45,.20,.10,.05)}
    weights = {"balanced":main_weights[applied_priority],
        "days":(.20,.55,.10,.10,.05), "time":(.20,.15,.50,.10,.05)}
    if priority == 'taste' and has_taste_evidence:
        weights['_fallback'] = main_weights['balanced']
    best_has_taste_evidence = False
    if preferences.get('timeMode', 'any') == 'any':
        weights.pop('time')  # No fake time-preference winner when no time preference was chosen.
    if payload['distribution'] == 'any' and not preferences.get('preferredFreeDays'):
        weights.pop('days')  # No hidden compact-day winner under "상관없음" either.

    def budget():
        nonlocal nodes, limited
        if monotonic() >= deadline or nodes >= max_nodes:
            limited = True
            return False
        nodes += 1
        return True

    def consider(chosen, credits, added):
        nonlocal best_shortfall, valid_count, winners, best_has_taste_evidence, alternative_pool
        valid_count += 1
        shortfall = goal - credits
        if best_shortfall is not None and shortfall > best_shortfall:
            return
        if best_shortfall is None or shortfall < best_shortfall:
            best_shortfall, winners = shortfall, {}
            alternative_pool = AlternativePool()
            best_has_taste_evidence = False
        # Reuse measured timetable metrics and evidence-aware fits, never invent reviews.
        # Keep only metrics/IDs during search: materialize evidence for at most three winners.
        plan = evaluate(chosen, section_to_course, preferences, details=False, fit_cache=fit_cache,
                        distribution=payload['distribution'])
        best_has_taste_evidence |= plan['metrics']['knownMatchCount'] > 0
        objectives = list(plan["objectives"])
        interest = sum(keyword[c["id"]] for c in added) / len(added) if added else 0.0
        area = sum(c["category"] == category for c in added) / len(added) if added and category != "any" else 0.0
        chosen_courses = [section_to_course[s['id']] for s in chosen]
        progress = [{'name': a['name'], 'remainingCredits': a['remainingCredits'],
                     'coveredCredits': min(a['remainingCredits'], sum(c['credits'] for c in chosen_courses if c['id'] in a['courseIds']))}
                    for a in remaining_areas]
        # Normalize each reviewed, non-overlapping credit area; never sum native audit rows.
        graduation_score = sum(p['coveredCredits']/p['remainingCredits'] for p in progress)/len(progress) if progress else 0
        new_areas=sorted({course_areas[c['id']] for c in chosen_courses if c['id'] in course_areas}-completed_areas)
        if remaining_count:
            diversity_score=min(len(new_areas),remaining_count)/remaining_count
            graduation_score=(graduation_score+diversity_score)/2 if progress else diversity_score
        if progress: area = .5 * area + .5 * graduation_score
        elif remaining_count:area=.5*area+.5*graduation_score
        objectives.append(.7 * interest + .3 * area)
        plan["credits"] = credits
        plan["shortfallCredits"] = shortfall
        plan["objectives"] = objectives
        plan["addedCourseIds"] = [c["id"] for c in added]
        plan['graduationProgress'] = progress
        if diversity:
            plan['graduationAreaProgress']={'requiredCount':diversity['requiredCount'],
                'completedCount':len(completed_areas),'newAreas':new_areas,
                'plannedCount':len(completed_areas)+len(new_areas),
                'remainingCount':max(0,remaining_count-len(new_areas)),'sourceVerified':False}
        plan["generalReasons"] = [{"courseId":c["id"], "courseName":c["name"], "keywordMatch":round(keyword[c["id"]]*100),
                                  "categoryPrioritized": category != "any" and c["category"] == category,
                                  'graduationAreas': [a['name'] for a in remaining_areas if c['id'] in a['courseIds']]} for c in added]
        identity = signature(plan, sections_by_id, section_to_course)
        for kind, coefficients in weights.items():
            score = sum(a*b for a,b in zip(objectives, coefficients))
            key = (score, objectives[0], -plan["metrics"]["gapMinutes"], plan["id"])
            if kind not in winners or key > winners[kind][0]:
                winners[kind] = (key, plan)
            alternative_pool.add(kind, key, plan, identity)

    def electives(index, chosen, credits, added):
        if not budget(): return
        if index == len(candidate_groups) or credits == goal or len(chosen) >= 10:
            consider(chosen, credits, added)
            return
        course, sections = candidate_groups[index]
        # Include first so full-credit candidates are found early; skip remains a real option.
        duplicate_group = course.get('requiredGroup') and any(
            section_to_course[s['id']].get('requiredGroup')==course['requiredGroup'] for s in chosen)
        if credits + course["credits"] <= goal and not duplicate_group:
            for section in sections:
                if limited: return
                if not collides(section, chosen):
                    electives(index+1, [*chosen, section], credits+course["credits"], [*added, course])
        if not limited: electives(index+1, chosen, credits, added)

    def mandatory(index, chosen):
        if not budget(): return
        if index == len(groups):
            electives(0, chosen, required_credits, [])
            return
        _, sections = groups[index]
        for section in sections:
            if limited: return
            if not collides(section, chosen) and all(any(not collides(future, [*chosen, section]) for future in choices)
                for _, choices in groups[index+1:]): mandatory(index+1, [*chosen, section])

    selected_solver = solver or os.environ.get('SSU_JOURNEY_SOLVER', 'ortools')
    if selected_solver not in ('ortools', 'legacy'):
        raise RecommendationError('추천 엔진 설정을 확인해 주세요.', 'solver_configuration')
    solver_meta = {'engine':'legacy-dfs', 'requested':selected_solver}
    if validated_plan_id is not None:
        witness = validate_witness(validated_plan_id, groups,
            [(c, options(c)) for c in all_candidates], goal)
        consider(*witness)
        solver_meta = {'engine':'validated-witness', 'rankingComplete':False,
                       'creditOptimal':False, 'feasibility':'FEASIBLE', 'validation':'exact-constraints-and-current-scores'}
    elif selected_solver == 'ortools':
        try:
            solver_meta = solve_candidates(groups, candidate_groups, goal, consider,
                deadline=deadline, max_candidates=max_nodes, guidance=candidate_guidance(
                    groups, candidate_groups, fit_cache, preferences, payload['distribution'], weights, keyword, category))
            solver_meta['requested'] = selected_solver
            limited = not solver_meta['rankingComplete']
            nodes = solver_meta['solutionsEvaluated']
        except SolverUnavailable:
            solver_meta.update(fallbackReason='dependency_unavailable',
                               installHint='pip install -r requirements-solver.txt')
            mandatory(0, [])
    else:
        mandatory(0, [])
    if solver_meta['engine'] == 'legacy-dfs':
        solver_meta.update(rankingComplete=not limited, creditOptimal=not limited and bool(winners),
                           feasibility='FEASIBLE' if winners else 'UNKNOWN' if limited else 'INFEASIBLE')
    if priority == 'taste' and not best_has_taste_evidence:
        applied_priority = 'balanced'
        if '_fallback' in winners:
            winners['balanced'] = winners['_fallback']
    winners.pop('_fallback', None)
    chosen_plans = choose_alternatives(winners['balanced'][1], alternative_pool,
        main_weights[applied_priority], sections_by_id, section_to_course,
        limit=1 if validated_plan_id is not None else 3) if winners else []
    plans, titles = [], {"balanced":"균형형", "alternative-1":"다른 조합", "alternative-2":"또 다른 조합"}
    titles['balanced'] = {'balanced':'균형형', 'taste':'수업 취향 중심', 'lifestyle':'공강·시간 중심'}[applied_priority]
    for index, candidate in enumerate(chosen_plans):
        kind = 'balanced' if index == 0 else f'alternative-{index}'
        plan = deepcopy(candidate)
        materialized = evaluate([next(s for s in section_to_course[sid]['sections'] if s['id']==sid)
                                 for sid in candidate['sectionIds']], section_to_course, preferences, fit_cache=fit_cache,
                                 distribution=payload['distribution'])
        plan['sections'] = materialized['sections']
        plan.pop('sectionIds', None)
        plan.pop('hasFeatures', None)
        score = sum(a*b for a, b in zip(candidate['objectives'], main_weights[applied_priority]))
        plan.update(kind=kind, title=titles[kind], score=round(score*100), tradeoffs=[], warnings=[])
        plan['scoreBreakdown']=score_breakdown(plan,main_weights[applied_priority],priority,applied_priority)
        if kind == 'balanced' and applied_priority == 'taste' and plan['metrics']['observedFit'] is None:
            plan['title'] = '시간·학점 중심'
        if validated_plan_id is not None:
            plan.update(title='저장한 시간표', kind='saved')
        missing = plan["metrics"]["missingEvidence"]
        if missing: plan["warnings"].append("강의평 근거 부족: " + ", ".join(missing))
        if plan["shortfallCredits"]: plan["warnings"].append(f"목표보다 {plan['shortfallCredits']:g}학점 부족합니다.")
        plans.append(plan)
    for plan in plans:
        plan['summary'] = plan_summary(plan, plans[0], preferences, payload['distribution'])
        plan['tradeoffs'] = plan['summary']['comparison']
    diagnostic = conflict_core(groups) if not plans and not limited else None
    reason = None if plans else '현재 선택 과목과 필수 조건을 모두 유지하는 조합을 찾지 못했습니다.' if limited else '선택 과목을 모두 유지하는 충돌 없는 조합이 없습니다.'
    if diagnostic:
        names = ' · '.join(c['name'] for c in diagnostic['courses'])
        constrained = hard or pins or preferences.get('blockedTimes') or preferences.get('earliestStart', 540) > 540
        reason = f"{names}: 현재 불러온 분반에서 " + ('필수 조건을 지키면 ' if constrained else '공강 제한 없이도 ') + '모든 과목을 함께 담으면 수업 시간이 겹쳐요. 과목이나 필수 조건을 직접 바꿔 주세요.'
    return {"plans":plans, "meta":{"status":"limited" if limited or (pool_limited and plans) else "complete" if plans else "infeasible",
            "reason":reason, 'conflictCore':diagnostic,
            "goalCredits":goal, "requiredCredits":required_credits, "requiredCourseIds":payload["courseIds"],
            "generalEnabled":general["autoAdd"], "autoGeneralCategory":"교양선택", "generalCandidateCount":len(candidates), "candidatePoolLimited":pool_limited,
            "generalCandidateLimit":MAX_ELECTIVE_COURSES, "generalEligibleCandidateCount":len(all_candidates),
            "equivalentSectionsPruned":pruned_sections,
            "candidateCount":valid_count, "nodes":nodes, "elapsedMs":round((monotonic()-started)*1000),
            "solver":solver_meta,
            "nodeMetric":"evaluated-combinations" if solver_meta['engine']=='ortools-cp-sat' else 'dfs-visits' if solver_meta['engine']=='legacy-dfs' else 'not-applicable',
            "keywordMethod":"metadata-tfidf-korean-literal", "dataVersion":"synthetic-catalog-v1", "academicConnected":False,
            'graduationMappingApplied': bool(remaining_areas),
            'priorityRequested': priority, 'priorityApplied': applied_priority,
            'tasteEvidenceAvailable': best_has_taste_evidence,
            'recommendationVersion':'journey-constraints-v13-neutral-distribution',
            'alternativeSelection':'main-winner-then-quality85-diversity15-bounded',
            'alternativePoolSize':len(list(alternative_pool.candidates())),
            "embeddingsConnected":False, "goalMatched":best_shortfall == 0,
            "fewerPlansReason":("현재 탐색 범위에서 교수·시간·교양이 다른 안을 충분히 찾지 못했어요." if limited or pool_limited
                else "같은 학점을 유지하면서 교수·시간·교양이 다른 조합이 더 없어요.") if validated_plan_id is None and plans and len(plans)<3 else None}}
