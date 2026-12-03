"""Deterministic section search and sampled Pareto comparison, independent of the API."""

from copy import deepcopy
from math import isfinite
from time import monotonic

from .sample_data import FEATURES
from .schedule_window import START_MINUTE, END_MINUTE


class RecommendationError(ValueError):
    def __init__(self, message, code="invalid_input"):
        super().__init__(message)
        self.code = code


def overlap(a, b):
    return a["day"] == b["day"] and a["start"] < b["end"] and b["start"] < a["end"]


def conflicts(section, selected):
    return any(overlap(a, b) for a in section["meetings"]
               for other in selected for b in other["meetings"])


def allowed_section(section, preferences):
    """Hard constraints apply equally to selected courses and optional electives."""
    hard = set(preferences.get('hardFreeDays', []))
    start = preferences.get('earliestStart', START_MINUTE)
    blocked = preferences.get('blockedTimes', [])
    return all(m['day'] not in hard and m['start'] >= start
               and not any(overlap(m, slot) for slot in blocked)
               for m in section['meetings'])


def level(value, feature=None):
    if value is None:
        return "근거 부족"
    labels = {"grading": ("엄격한 편", "보통", "후한 편"),
              "difficulty": ("쉬운 편", "보통", "어려운 편"),
              "attendance": ("자율적인 편", "보통", "엄격한 편"),
              "atmosphere": ("차분한 편", "보통", "활기찬 편")}.get(feature, ("적은 편", "보통", "많은 편"))
    return labels[0 if value < .34 else 1 if value < .67 else 2]


def validate(payload, catalog, credit_limit):
    if not isinstance(payload, dict):
        raise RecommendationError("입력은 JSON 객체여야 해요.")
    ids = payload.get("courseIds", [])
    if not isinstance(ids, list) or not ids or len(ids) > 10 or any(not isinstance(x, str) for x in ids):
        raise RecommendationError("추천할 과목을 1~10개 선택해 주세요.")
    if len(ids) != len(set(ids)):
        raise RecommendationError("같은 과목을 두 번 선택할 수 없어요.")
    lookup = {course["id"]: course for course in catalog}
    if any(x not in lookup for x in ids):
        raise RecommendationError("현재 목록에 없는 과목이에요.")
    courses = [lookup[x] for x in ids]
    for course in courses:
        if not course.get("eligible", False):
            raise RecommendationError(course.get("ineligibleReason", "선택할 수 없는 과목이에요."), "ineligible_course")
    credits = sum(c["credits"] for c in courses)
    if credits > credit_limit:
        raise RecommendationError(f"선택한 {credits}학점이 확인된 한도 {credit_limit}학점을 넘었어요. 과목을 직접 조정해 주세요.", "credit_limit")
    pins = payload.get("pins", {})
    if not isinstance(pins, dict) or any(k not in ids for k in pins):
        raise RecommendationError("분반 고정 정보가 선택한 과목과 맞지 않아요.")
    for course in courses:
        if course["id"] in pins and (not isinstance(pins[course["id"]], str) or pins[course["id"]] not in {s["id"] for s in course["sections"]}):
            raise RecommendationError("해당 과목에 없는 분반을 고정했어요.")
    preferences = payload.get("preferences", {})
    if not isinstance(preferences, dict):
        raise RecommendationError("선호 조건 형식이 올바르지 않아요.")
    if set(preferences) - {"targets", "preferredFreeDays", "hardFreeDays", "timeMode", "priority", "blockedTimes", "earliestStart"}:
        raise RecommendationError("정의되지 않은 선호 조건 항목은 저장하거나 추천에 사용할 수 없어요.")
    earliest = preferences.get('earliestStart', START_MINUTE)
    if type(earliest) is not int or not START_MINUTE <= earliest < END_MINUTE:
        raise RecommendationError('첫 수업 시작 한도는 평일 09–24시 범위로 입력해 주세요.')
    blocked = preferences.get('blockedTimes', [])
    if not isinstance(blocked, list) or len(blocked) > 12:
        raise RecommendationError('개인 일정은 최대 12개까지 입력해 주세요.')
    for slot in blocked:
        if (not isinstance(slot, dict) or set(slot) != {'day', 'start', 'end'}
            or any(type(slot[k]) is not int for k in ('day', 'start', 'end'))
            or slot['day'] not in range(5)
            or not START_MINUTE <= slot['start'] < slot['end'] <= END_MINUTE):
            raise RecommendationError('개인 일정은 평일 09–24시 안에서 시작보다 늦게 끝나도록 입력해 주세요.')
    targets = preferences.get("targets", {})
    if not isinstance(targets, dict) or any(k not in FEATURES for k in targets):
        raise RecommendationError("알 수 없는 수업 성향 항목이에요.")
    for item in targets.values():
        if not isinstance(item, dict):
            raise RecommendationError("수업 성향 선택 형식이 올바르지 않아요.")
        if set(item) - {"value", "weight"}:
            raise RecommendationError("수업 성향 항목에는 희망 수준과 중요도만 입력해 주세요.")
        target, weight = item.get("value"), item.get("weight", 1)
        if target is not None and (isinstance(target, bool) or not isinstance(target, (int, float)) or not isfinite(target) or not 0 <= target <= 1):
            raise RecommendationError("선호 수준은 0~1 또는 상관없음이어야 해요.")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not isfinite(weight) or not 0 <= weight <= 3:
            raise RecommendationError("중요도는 0~3이어야 해요.")
    for name in ("preferredFreeDays", "hardFreeDays"):
        days = preferences.get(name, [])
        if not isinstance(days, list) or any(type(d) is not int or d not in range(5) for d in days):
            raise RecommendationError("공강 요일 형식이 올바르지 않아요.")
    if preferences.get("timeMode", "any") not in ("any", "early", "late"):
        raise RecommendationError("시간대 선택이 올바르지 않아요.")
    if preferences.get("priority", "balanced") not in ("balanced", "taste", "lifestyle"):
        raise RecommendationError("추천 우선순위가 올바르지 않아요.")
    return courses, pins, preferences, credits


def section_fit(section, targets):
    total = weighted = 0.0
    notes = []
    for key, item in targets.items():
        target, weight = item.get("value"), item.get("weight", 1)
        if target is None or weight == 0:
            continue
        total += weight
        features = section.get("features") or {}
        actual = features.get(key)
        # Missing evidence has neutral utility, not a factual 'medium' feature.
        utility = .5 if actual is None else 1 - abs(target - actual)
        weighted += utility * weight
        notes.append({"feature": key, "label": FEATURES[key], "wanted": target,
                      "actual": actual, "importance": weight, "fit": round(utility * 100),
                      "support": section.get("reviewProfile", {}).get("featureProfiles", {}).get(key, {}).get("support")})
    return (weighted / total if total else .5), notes


def attendance_weights(preferred, distribution='any'):
    """Linear day-use coefficients shared with CP guidance (constant omitted).

    No distribution preference => no reward for fewer OR more attendance days.
    An explicitly preferred free day still counts independently.
    """
    preferred = set(preferred)
    if distribution not in ('any', 'compact', 'spread'):
        raise ValueError('invalid attendance distribution')
    scale = .55 if preferred else 1
    base = -scale / 4 if distribution == 'compact' else scale / 5 if distribution == 'spread' else 0
    free = (1 if distribution == 'any' else .45) / len(preferred) if preferred else 0
    return [base - (free if day in preferred else 0) for day in range(5)]


def attendance_score(days, preferred, distribution='any'):
    preferred = set(preferred)
    if distribution == 'any':
        return len(preferred - set(days)) / len(preferred) if preferred else .5
    if distribution not in ('compact', 'spread'):
        raise ValueError('invalid attendance distribution')
    score = (5 - len(days)) / 4 if distribution == 'compact' else len(days) / 5
    return .55 * score + .45 * len(preferred - set(days)) / len(preferred) if preferred else score


def evaluate(selected, course_by_section, preferences, *, details=True, fit_cache=None, distribution='any'):
    meetings = [m for section in selected for m in section["meetings"]]
    days = sorted({m["day"] for m in meetings})
    preferred = set(preferences.get("preferredFreeDays", []))
    day_score = attendance_score(days, preferred, distribution)
    gap = 0
    starts, ends = [], []
    for day in days:
        slots = sorted((m for m in meetings if m["day"] == day), key=lambda m: m["start"])
        starts.append(slots[0]["start"])
        ends.append(slots[-1]["end"])
        gap += sum(max(0, b["start"] - a["end"]) for a, b in zip(slots, slots[1:]))
    mode = preferences.get("timeMode", "any")
    time_score = .5
    if mode == "early":
        time_score = max(0, min(1, (END_MINUTE - sum(ends) / len(ends)) / (END_MINUTE - START_MINUTE)))
    elif mode == "late":
        time_score = max(0, min(1, (sum(starts) / len(starts) - START_MINUTE) / (END_MINUTE - START_MINUTE)))
    gap_score = max(0, 1 - gap / 600)
    fits, sections, evidence_missing, all_notes = [], [], [], []
    for section in selected:
        fit, notes = (fit_cache[section["id"]] if fit_cache is not None
                      else section_fit(section, preferences.get("targets", {})))
        fits.append(fit)
        all_notes.extend(notes)
        course = course_by_section[section["id"]]
        if details:
            sections.append({**deepcopy(section), "courseId": course["id"], "courseName": course["name"],
                             "category": course["category"], "credits": course["credits"],
                             "fit": round(fit * 100), "matches": notes})
        if any(n["actual"] is None for n in notes):
            evidence_missing.append(course["name"])
    active_weight = sum(n["importance"] for n in all_notes)
    known_matches = [n for n in all_notes if n['actual'] is not None]
    known_weight = sum(n["importance"] for n in known_matches)
    observed_fit = (sum((1-abs(n['wanted']-n['actual']))*n['importance'] for n in known_matches)
        / known_weight if known_weight else None)
    taste = sum(fits) / len(fits)
    weights = {"balanced": (.45, .30, .15, .10), "taste": (.70, .15, .10, .05),
               "lifestyle": (.20, .50, .20, .10)}[preferences.get("priority", "balanced")]
    objectives = [taste, day_score, time_score, gap_score]
    result = {
        "id": "|".join(sorted(s["id"] for s in selected)),
        "sections": sections, "objectives": objectives,
        "score": round(sum(a * b for a, b in zip(objectives, weights)) * 100),
        "metrics": {"fit": round(taste * 100), "days": len(days), "dayList": days,
                    "freeDays": [d for d in range(5) if d not in days], "gapMinutes": gap,
                    "latestEnd": max(ends), "earliestStart": min(starts),
                    "preferredFreeDaysMet": sorted(preferred - set(days)),
                    "missingEvidence": evidence_missing,
                    "observedFit": round(observed_fit*100) if observed_fit is not None else None,
                    "knownMatchCount": len(known_matches),
                    "activeMatchCount": len(all_notes),
                    "evidenceCoverage": round(100 * known_weight / active_weight) if active_weight else None},
    }
    if not details:
        # Do not duplicate raw review evidence for every enumerated combination.
        result["sectionIds"] = [s["id"] for s in selected]
        result["hasFeatures"] = any(s.get("features") is not None for s in selected)
        del result["sections"]
    return result


def dominates(a, b):
    return all(x >= y - 1e-9 for x, y in zip(a, b)) and any(x > y + 1e-9 for x, y in zip(a, b))


def pareto_front(plans):
    front = []
    for plan in plans:
        if any(dominates(other["objectives"], plan["objectives"]) for other in front):
            continue
        front = [other for other in front if not dominates(plan["objectives"], other["objectives"])]
        front.append(plan)
    return front


def pick_representatives(front, preferences, materialize=None):
    picked = []
    active_taste = any(item.get("value") is not None and item.get("weight", 1) > 0
                       for item in preferences.get("targets", {}).values())
    choices = [("balanced", "내 우선순위 균형안", lambda p: (p["score"], p["objectives"][0]))]
    if active_taste and any(p.get("hasFeatures") or any(s.get("features") is not None for s in p.get("sections", [])) for p in front):
        choices.append(("taste", "수업 성향 우선안", lambda p: (p["objectives"][0], p["score"])))
    choices.append(("lifestyle", "공강·생활시간 우선안", lambda p: (p["objectives"][1], p["objectives"][2], p["score"])))
    # Pick the actual objective winner. Do not label a runner-up as the winner.
    for kind, title, key in choices:
        if not front:
            break
        plan = deepcopy(max(front, key=lambda p: (*key(p), p["id"])))
        if plan["id"] in {x["id"] for x in picked}:
            continue
        plan["kind"], plan["title"] = kind, title
        picked.append(plan)
    if picked and len(picked) < 3:
        for candidate in sorted(front, key=lambda p: (-p["score"], p["id"])):
            if len(picked) >= 3:
                break
            if any(all(abs(a - b) < 1e-9 for a, b in zip(candidate["objectives"], p["objectives"])) for p in picked):
                continue
            plan = deepcopy(candidate)
            plan["kind"], plan["title"] = "alternative", "다른 절충안"
            picked.append(plan)
    if not picked:
        return []
    if materialize is not None:
        picked = [{**materialize(p), "kind": p["kind"], "title": p["title"]} for p in picked]
    baseline = picked[0]
    for plan in picked:
        plan["tradeoffs"] = []
        if plan["id"] != baseline["id"]:
            day_delta = plan["metrics"]["days"] - baseline["metrics"]["days"]
            fit_delta = plan["metrics"]["fit"] - baseline["metrics"]["fit"]
            gap_delta = plan["metrics"]["gapMinutes"] - baseline["metrics"]["gapMinutes"]
            plan["tradeoffs"].append(f"균형안 대비 등교일 {day_delta:+d}일 · 취향 점수 {fit_delta:+d}점 · 빈 시간 {gap_delta:+d}분")
        mismatches = sorted(
            ({**match, "courseName": section["courseName"]}
             for section in plan["sections"] for match in section["matches"]
             if match["actual"] is not None and match["fit"] < 70),
            key=lambda x: (-(100 - x["fit"]) * x["importance"], x["courseName"]),
        )
        plan["warnings"] = [f"{x['courseName']}: {x['label']}이 원하는 수준과 달라요 ({level(x['actual'], x['feature'])})."
                            for x in mismatches[:3]]
        if plan["metrics"]["missingEvidence"]:
            plan["warnings"].append("근거 부족: " + ", ".join(plan["metrics"]["missingEvidence"]))
    return picked


def pair_blockers(courses, groups, pins, collides, deadline, max_checks=20_000):
    """Report proven pairwise blockers, never claim a minimum unsatisfiable set."""
    findings, checks = [], 0
    for i, left in enumerate(courses):
        for j in range(i + 1, len(courses)):
            right = courses[j]
            compatible = False
            witness = None
            for a in groups[i]:
                for b in groups[j]:
                    if checks >= max_checks or monotonic() >= deadline:
                        return findings, False
                    checks += 1
                    if not collides(a, b):
                        compatible = True
                        break
                    if witness is None:
                        x, y = next((x, y) for x in a["meetings"] for y in b["meetings"] if overlap(x, y))
                        witness = {"sectionIds": [a["id"], b["id"]], "day": x["day"],
                                   "start": max(x["start"], y["start"]), "end": min(x["end"], y["end"])}
                if compatible:
                    break
            if not compatible:
                pinned = [c["id"] for c in (left, right) if c["id"] in pins]
                findings.append({"kind": "pair-time-conflict", "courseIds": [left["id"], right["id"]],
                                 "courseNames": [left["name"], right["name"]], "pinnedCourseIds": pinned,
                                 "witness": witness,
                                 "message": f"{left['name']} ↔ {right['name']}: 현재 허용한 모든 분반 쌍의 시간이 겹쳐요.",
                                 "suggestion": "두 과목의 분반 고정을 먼저 확인해 주세요. 고정이 없다면 과목이나 필수 공강을 직접 조정해야 해요."})
                if len(findings) == 3:
                    return findings, False
    return findings, True


def recommend(payload, catalog, credit_limit=19, *, max_nodes=100_000, max_seconds=3.0, max_frontier=512):
    courses, pins, preferences, credits = validate(payload, catalog, credit_limit)
    hard_days = set(preferences.get("hardFreeDays", []))
    groups, section_lookup = [], {}
    for course in courses:
        candidates = [s for s in course["sections"]
                      if (not pins.get(course["id"]) or pins[course["id"]] == s["id"])
                      and allowed_section(s, preferences)]
        if not candidates:
            return {"plans": [], "meta": {"status": "infeasible", "credits": credits,
                    "candidateCount": 0, "paretoCount": 0, "nodes": 0,
                    "reason": f"{course['name']}의 허용 분반이 필수 시간 조건과 맞지 않아요. 공강·개인 일정·첫 수업 한도나 분반 고정을 직접 바꿔 주세요.",
                    "diagnostics": [{"kind": "hard-time-constraint", "courseIds": [course["id"]],
                        "courseNames": [course["name"]], "pinnedCourseIds": [course["id"]] if course["id"] in pins else [],
                        "blockedDays": sorted({m["day"] for s in course["sections"]
                            if not pins.get(course["id"]) or pins[course["id"]] == s["id"]
                            for m in s["meetings"] if m["day"] in hard_days}),
                        "message": f"{course['name']}: 허용 분반이 필수 시간 조건과 맞지 않아요.",
                        "suggestion": "공강·개인 일정·첫 수업 한도나 분반 고정을 직접 조정해 주세요. 조건은 자동으로 변경하지 않아요."}],
                    "selectedCourseCount": len(courses), "dataVersion": "synthetic-catalog-v1",
                    "featureSource": "synthetic-manual-values", "academicConnected": False,
                    "embeddingsConnected": False}}
        groups.append(candidates)
        section_lookup.update({s["id"]: course for s in candidates})
    groups.sort(key=lambda group: (len(group), group[0]["id"]))
    front, nodes, candidate_count, limited, limit_reason = [], 0, 0, False, None
    started = monotonic()
    deadline = started + max_seconds
    fit_cache = {s["id"]: section_fit(s, preferences.get("targets", {})) for g in groups for s in g}
    sections_by_id = {s["id"]: s for g in groups for s in g}
    # Pairwise conflicts are immutable for a request; cache once, not per leaf.
    collision_cache = {}

    def collides(a, b):
        key = tuple(sorted((a["id"], b["id"])))
        if key not in collision_cache:
            collision_cache[key] = conflicts(a, [b])
        return collision_cache[key]

    def out_of_budget():
        nonlocal limited, limit_reason
        if monotonic() >= deadline:
            limited, limit_reason = True, "time"
        elif nodes >= max_nodes:
            limited, limit_reason = True, "nodes"
        return limited

    def add_to_front(plan):
        nonlocal front, limited, limit_reason
        survivors = []
        for i, other in enumerate(front):
            if i % 32 == 0 and monotonic() >= deadline:
                limited, limit_reason = True, "time"
                return
            if dominates(other["objectives"], plan["objectives"]):
                return
            if all(abs(x-y) < 1e-9 for x,y in zip(other["objectives"], plan["objectives"])):
                # Equivalent utilities need one representative, not N full copies.
                if plan["id"] > other["id"]:
                    front[i] = plan
                return
            if not dominates(plan["objectives"], other["objectives"]):
                survivors.append(other)
        if len(survivors) >= max_frontier:
            # Stop rather than silently dropping a nondominated objective winner.
            limited, limit_reason = True, "frontier"
            return
        front = [*survivors, plan]

    def search(index, chosen):
        nonlocal nodes, candidate_count
        if out_of_budget():
            return
        nodes += 1
        if index == len(groups):
            candidate_count += 1
            add_to_front(evaluate(chosen, section_lookup, preferences, details=False, fit_cache=fit_cache))
            return
        for candidate in groups[index]:
            if limited:
                return
            if any(collides(candidate, other) for other in chosen):
                continue
            extended = [*chosen, candidate]
            # Necessary (not sufficient) future feasibility check avoids dead branches.
            if any(not any(all(not collides(option, other) for other in extended) for option in group)
                   for group in groups[index+1:]):
                continue
            search(index + 1, extended)

    search(0, [])
    diagnostics, diagnostic_complete = [], None
    if not front and not limited:
        # Restore input-course order after the search-size ordering above.
        ordered_groups = [[s for s in sections_by_id.values() if section_lookup[s["id"]]["id"] == c["id"]] for c in courses]
        diagnostics, diagnostic_complete = pair_blockers(courses, ordered_groups, pins, collides, deadline)
    def materialize(plan):
        return evaluate([sections_by_id[id] for id in plan["sectionIds"]], section_lookup, preferences, fit_cache=fit_cache)
    reps = pick_representatives(front, preferences, materialize)
    reason = None
    if not reps:
        reason = ("탐색 시간 안에 후보를 찾지 못했어요. 불가능하다고 확정한 결과는 아니에요."
                  if limited else "선택 과목과 고정 분반을 모두 유지하는 충돌 없는 조합이 없어요. 분반 고정을 먼저 확인해 주세요.")
    return {"plans": reps, "meta": {
        "status": "limited" if limited else "complete" if reps else "infeasible",
        "credits": credits, "selectedCourseCount": len(courses), "candidateCount": candidate_count,
        "paretoCount": len(front), "nodes": nodes, "reason": reason,
        "paretoCountMeaning": "unique-objective-profiles", "limitReason": limit_reason,
        "diagnostics": diagnostics, "pairDiagnosticComplete": diagnostic_complete,
        "frontierLimit": max_frontier,
        "elapsedMs": round((monotonic() - started) * 1000),
        "dataVersion": "synthetic-catalog-v1", "featureSource": "synthetic-manual-values",
        "academicConnected": False, "embeddingsConnected": False,
    }}
