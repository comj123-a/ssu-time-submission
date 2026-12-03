"""Conservative exact identities and explicitly reviewed academic rules. No school requests."""
import re
from typing import Annotated, Literal
from pydantic import Field, StrictInt, model_validator
from .data_contracts import Contract, Identifier, Name, normalize


def course_code(value):
    value = value.strip() if isinstance(value,str) else ''
    return value[:8] if re.fullmatch(r'\d{10}', value) else value


def grade_lookup_status(snapshot):
    status = snapshot.get('sourceStatus')
    return 'fresh' if isinstance(status, dict) and status.get('grades') == 'fresh' else 'unknown'


def academic_warnings(snapshot):
    return [] if grade_lookup_status(snapshot) == 'fresh' else [
        '성적 조회 미완료 · 이수 과목 확인을 위해 다시 로그인해 주세요.']


def history_status(snapshot, course):
    raw=snapshot.get('completedCourses')
    records = [r for r in raw if isinstance(r,dict)] if isinstance(raw,list) else []
    identity=course_code(course.get('code'))
    same = [r for r in records if identity and course_code(r.get('code')) == identity]
    named = [r for r in records if isinstance(r.get('name'),str) and normalize(r['name']) == normalize(course.get('name') or '')]
    if not same:
        return 'uncertain' if named else 'none' if grade_lookup_status(snapshot) == 'fresh' else 'unknown'
    if not isinstance(snapshot.get('sourceStatus'),dict) or snapshot['sourceStatus'].get('grades') != 'fresh':
        return 'uncertain'
    # A transcript row alone, a matching name, or enrollment in this term is NOT a completion.
    statuses = {r.get('status') for r in same if isinstance(r.get('status'),str)}
    # A later passing attempt remains completed even when an earlier attempt failed.
    if 'completed' in statuses:
        return 'completed'
    if any(not isinstance(r.get('status'),str) for r in same):return 'uncertain'
    if statuses.issubset({'미이수', 'failed'}) and statuses:
        return 'not-completed'
    return 'uncertain'


class Prerequisite(Contract):
    courseCode: Identifier
    requiredCourseCodes: Annotated[list[Identifier], Field(min_length=1, max_length=30)]
    mode: Literal['all', 'any'] = 'all'
    source: Name

    @model_validator(mode='after')
    def unique(self):
        if len(self.requiredCourseCodes) != len(set(self.requiredCourseCodes)) or self.courseCode in self.requiredCourseCodes:
            raise ValueError('invalid prerequisite identities')
        return self


class GeneralDiversity(Contract):
    requiredCount: Annotated[StrictInt, Field(ge=1, le=10)]
    completedAreas: Annotated[list[Name], Field(max_length=30)] = Field(default_factory=list)
    courseAreas: Annotated[dict[Identifier, Name], Field(min_length=1, max_length=500)]
    source: Name

    @model_validator(mode='after')
    def unique(self):
        if len({normalize(a) for a in self.completedAreas}) != len(self.completedAreas):
            raise ValueError('duplicate completed general area')
        return self


def apply_reviewed_rules(courses, policy):
    """Only a validated, snapshot-bound preparer's assertions; never official certification."""
    completed = set(policy.completedCourseCodes)
    retakes = set(policy.retakeAllowedCodes)
    prerequisites = {r.courseCode: r for r in policy.prerequisites}
    groups = policy.requiredCourseGroups
    done_groups = {normalize(g) for g in policy.completedRequiredGroups}
    for course in courses:
        code = course['code']
        if code in completed - retakes:
            course.update(eligible=False, ineligibleReason='이미 이수한 과목입니다. 검수된 재수강 허용이 필요해요.')
        if code in groups:
            course['requiredGroup'] = groups[code]
            if normalize(groups[code]) in done_groups and code not in retakes:
                course.update(eligible=False, ineligibleReason='이미 이수한 교양필수 교과목군입니다.')
        rule = prerequisites.get(code)
        if rule:
            results = [r in completed for r in rule.requiredCourseCodes]
            if not (all(results) if rule.mode == 'all' else any(results)):
                course.update(eligible=False, ineligibleReason='검수된 선수과목 이수 조건을 충족하지 않았어요.')
    if not policy.generalDiversity:
        return None
    d = policy.generalDiversity
    return {'requiredCount': d.requiredCount, 'completedAreas': [normalize(a) for a in d.completedAreas],
            'courseAreas': {c['id']: normalize(d.courseAreas[c['code']]) for c in courses if c['code'] in d.courseAreas},
            'source': d.source, 'sourceVerified': False}
