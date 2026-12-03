"""CP-SAT candidate generation; nonlinear preference ranking stays in journey.py.

Only an exhausted enumeration proves the ranking within the supplied candidate
pool. Maximizing credits does NOT prove the preference score optimal.
"""
from decimal import Decimal
from importlib.metadata import version
from math import lcm
from time import monotonic

from .engine import RecommendationError, attendance_weights


class SolverUnavailable(RuntimeError):
    pass


def load_cp_model():
    try:
        from ortools.sat.python import cp_model
        return cp_model
    except (ImportError, OSError) as error:
        raise SolverUnavailable('Install requirements-solver.txt') from error


def credit_units(values):
    """Exact decimal scaling, never truncate half/fractional course credits."""
    fractions = [Decimal(str(value)).as_integer_ratio() for value in values]
    scale = lcm(*(denominator for _, denominator in fractions))
    # Catalog contracts normally use half credits. Bound malformed precision
    # instead of overflowing int64 or silently rounding it into another course.
    if scale > 1_000_000:
        raise RecommendationError('학점의 소수 정밀도가 지원 범위를 넘었습니다.', 'solver_credit_precision')
    return [numerator * (scale // denominator) for numerator, denominator in fractions]


def candidate_guidance(groups, electives, fit_cache, preferences, distribution, weights, keyword, category):
    """Cheap linear search guides, NOT replacements for the exact Python score.

Day-count/free-day and clipped gap terms are exact. Section-average taste,
per-day-average time and per-added-course interest use fixed-denominator
proxies to find useful candidates early. Only consider() ranks them.
    """
    count = max(1, min(10, len(groups) + len(electives)))
    preferred = set(preferences.get('preferredFreeDays', []))
    mode = preferences.get('timeMode', 'any')
    guides = []
    for kind, coefficients in weights.items():
        if kind.startswith('_'):
            continue
        taste, days, time, gap, interest = coefficients
        section_weights = {}
        for course, sections in [*groups, *electives]:
            added = any(c['id'] == course['id'] for c, _ in electives)
            for section in sections:
                value = taste * (fit_cache[section['id']][0] - .5) / count
                if mode != 'any':
                    boundary = (1440 - max(m['end'] for m in section['meetings'])) if mode == 'early' else (
                        min(m['start'] for m in section['meetings']) - 540)
                    value += time * boundary / 900 / count
                if added:
                    value += interest * (.7 * keyword[course['id']] + .3 * (category != 'any' and course['category'] == category)) / max(1, len(electives))
                section_weights[section['id']] = round(value * 100_000)
        day_weights = [round(days * value * 100_000)
                       for value in attendance_weights(preferred, distribution)]
        guides.append({'kind': kind, 'sections': section_weights, 'days': day_weights,
                       'gap': round(-gap * 100_000 / 600)})
    return guides


def search(groups, electives, goal, consider, *, deadline, max_candidates, guidance=None):
    cp = load_cp_model()
    meta = {'engine': 'ortools-cp-sat', 'version': version('ortools'),
            'creditStatus': 'NOT_RUN', 'enumerationStatus': 'NOT_RUN',
            'creditOptimal': False, 'rankingComplete': False,
            'solutionsEvaluated': 0, 'branches': 0, 'stopReason': None, 'guidedStatuses': []}
    seen = set()

    def expired():
        if monotonic() >= deadline:
            meta['stopReason'] = 'time_limit'
        elif len(seen) >= max_candidates:
            meta['stopReason'] = 'candidate_limit'
        return meta['stopReason'] is not None

    def finish():
        meta['solutionsEvaluated'] = len(seen)
        meta['feasibility'] = 'FEASIBLE' if seen else 'INFEASIBLE' if meta['rankingComplete'] else 'UNKNOWN'
        return meta

    if expired():
        return finish()
    model = cp.CpModel()
    rows, variables, choices = [], [], []
    all_groups = [*groups, *electives]
    units = credit_units([c['credits'] for c, _ in all_groups] + [goal])
    for i, (course, sections) in enumerate(all_groups):
        ids = []
        for section in sections:
            variable = model.new_bool_var(f's{len(rows)}')
            ids.append(len(rows))
            rows.append((course, section, i >= len(groups)))
            variables.append(variable)
        choices.append(ids)
        expression = sum(variables[j] for j in ids)
        model.add(expression == 1 if i < len(groups) else expression <= 1)
    model.add(sum(variables) <= 10)
    total = sum(units[i] * variables[j] for i, ids in enumerate(choices) for j in ids)
    model.add(total <= units[-1])
    required_groups = {}
    for i, (course, _) in enumerate(all_groups):
        if course.get('requiredGroup'):
            required_groups.setdefault(course['requiredGroup'], []).extend(choices[i])
    for ids in required_groups.values():
        model.add(sum(variables[j] for j in ids) <= 1)
    # Optional meeting intervals avoid constructing every pair of sections.
    # Catalog validation already rejects overlaps inside a single section.
    # Day offsets prevent Monday and Tuesday at the same time from colliding.
    intervals = []
    for i, (_, section, _) in enumerate(rows):
        if expired():
            return finish()
        for j, meeting in enumerate(section['meetings']):
            intervals.append(model.new_optional_fixed_size_interval_var(
                meeting['day'] * 1440 + meeting['start'], meeting['end'] - meeting['start'],
                variables[i], f'm{i}_{j}'))
    model.add_no_overlap(intervals)
    invalid = model.validate()
    if invalid:
        raise RecommendationError('시간표 제약 모델을 검증하지 못했습니다.', 'solver_model_invalid')

    class Collector(cp.CpSolverSolutionCallback):
        def on_solution_callback(self):
            if expired():
                self.stop_search()
                return
            selected = [row for row, variable in zip(rows, variables) if self.value(variable)]
            identity = tuple(sorted(s['id'] for _, s, _ in selected))
            if identity not in seen:
                seen.add(identity)
                credits = float(sum((Decimal(str(c['credits'])) for c, _, _ in selected), Decimal(0)))
                consider([s for _, s, _ in selected], credits,
                         [c for c, _, added in selected if added])
            if expired():
                self.stop_search()

    def solve(seconds, enumerate_all=False):
        solver = cp.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_time_in_seconds = max(.000001, seconds)
        solver.parameters.enumerate_all_solutions = enumerate_all
        status = solver.solve(model, Collector())
        meta['branches'] += solver.num_branches
        if status == cp.MODEL_INVALID:
            raise RecommendationError('시간표 제약 모델 실행에 실패했습니다.', 'solver_model_invalid')
        return solver, status

    # The credit objective is exact. Reserve most of the request budget for
    # enumerating alternatives and evaluating the existing nonlinear score.
    if electives:
        model.maximize(total)
        solver, status = solve(min(.75, max(0, deadline - monotonic()) * .35))
        meta['creditStatus'] = solver.status_name(status)
        if status == cp.INFEASIBLE:
            meta.update(rankingComplete=True)
            return finish()
        if status == cp.OPTIMAL:
            meta['creditOptimal'] = True
            model.add(total == solver.value(total))
        model.clear_objective()
    else:
        meta['creditStatus'] = 'FIXED_REQUIRED_CREDITS'
    # Directed candidates prevent a short enumeration from spending the entire
    # budget in one arbitrary corner. These proxy optima are never advertised
    # as exact preference optima. Keep credits fixed only when proven optimal.
    if guidance and (meta['creditOptimal'] or not electives) and not expired():
        day_vars, gaps = [], []
        for day in range(5):
            slots = [(i, m) for i, (_, s, _) in enumerate(rows) for m in s['meetings'] if m['day'] == day]
            used = model.new_bool_var(f'day{day}')
            day_vars.append(used)
            if not slots:
                model.add(used == 0)
                continue
            model.add_max_equality(used, [variables[i] for i in sorted({i for i, _ in slots})])
            first = model.new_int_var(0, 1440, f'first{day}')
            last = model.new_int_var(0, 1440, f'last{day}')
            actual_first = model.new_int_var(0, 1440, f'used_first{day}')
            model.add_min_equality(first, [m['start'] * variables[i] + 1440 * (1 - variables[i]) for i, m in slots])
            model.add_max_equality(last, [m['end'] * variables[i] for i, m in slots])
            model.add(actual_first == first).only_enforce_if(used)
            model.add(actual_first == 0).only_enforce_if(used.Not())
            gaps.append(last - actual_first - sum((m['end'] - m['start']) * variables[i] for i, m in slots))
        positive_gap = model.new_int_var(0, 7200, 'positive_gap')
        clipped_gap = model.new_int_var(0, 600, 'clipped_gap')
        model.add_max_equality(positive_gap, [0, sum(gaps)])
        model.add_min_equality(clipped_gap, [600, positive_gap])
        for guide in guidance:
            if expired():
                break
            model.maximize(sum(guide['sections'][s['id']] * x for (_, s, _), x in zip(rows, variables))
                           + sum(w*x for w, x in zip(guide['days'], day_vars)) + guide['gap'] * clipped_gap)
            solver, status = solve(min(.25, max(0, deadline-monotonic()) * .2))
            meta['guidedStatuses'].append({'kind': guide['kind'], 'status': solver.status_name(status)})
        model.clear_objective()
    if not expired():
        solver, status = solve(deadline - monotonic(), enumerate_all=True)
        meta['enumerationStatus'] = solver.status_name(status)
        if status in (cp.OPTIMAL, cp.INFEASIBLE) and not meta['stopReason']:
            meta.update(creditOptimal=bool(seen), rankingComplete=True)
        elif not meta['stopReason']:
            meta['stopReason'] = 'time_limit'
    return finish()
