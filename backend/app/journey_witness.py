"""Validate an exact saved combination without rerunning a bounded search."""
from decimal import Decimal

from .engine import RecommendationError, conflicts


def validate_witness(plan_id, groups, electives, goal):
    def invalid():
        raise RecommendationError('현재 과목과 조건에 맞지 않는 시간표입니다. 다시 추천해 주세요.', 'plan_changed')

    ids = plan_id.split('|')
    if not ids or len(ids) > 10 or len(ids) != len(set(ids)) or '|'.join(sorted(ids)) != plan_id:
        invalid()
    lookup = {s['id']: (c, s, False) for c, sections in groups for s in sections}
    lookup.update({s['id']: (c, s, True) for c, sections in electives for s in sections})
    if any(sid not in lookup for sid in ids):
        invalid()
    rows = [lookup[sid] for sid in ids]
    courses = [c for c, _, _ in rows]
    course_ids = [c['id'] for c in courses]
    if len(course_ids) != len(set(course_ids)) or not {c['id'] for c, _ in groups}.issubset(course_ids):
        invalid()
    required_groups = [c['requiredGroup'] for c in courses if c.get('requiredGroup')]
    if len(required_groups) != len(set(required_groups)):
        invalid()
    credits = sum((Decimal(str(c['credits'])) for c in courses), Decimal(0))
    if credits > Decimal(str(goal)):
        invalid()
    chosen = [s for _, s, _ in rows]
    if any(conflicts(s, chosen[:i]) for i, s in enumerate(chosen)):
        invalid()
    # Reuse the normal ordering for floating score accumulation and UI details.
    order = {c['id']: i for i, (c, _) in enumerate([*groups, *electives])}
    rows.sort(key=lambda row: order[row[0]['id']])
    return [s for _, s, _ in rows], float(credits), [c for c, _, added in rows if added]
