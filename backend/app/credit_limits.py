"""Conservative, unofficial credit-cap calculation. No credentials/native serialization.

Verified scope: 2026-2 guide printed pp.5-6 and undergraduate regulation art.11.
Semester GPA is NOT earned credits, and summer/winter are never the previous term.
"""
from datetime import datetime, timedelta, timezone
import math
import re
import unicodedata

VERSION = 'school-credit-rules-2026-2-v1'
SUPPORTED_TERM = {'year': 2026, 'semester': '2'}
GUIDE = 'https://scatch.ssu.ac.kr/공지사항/?slug=2026학년도-2학기-주요-학사제도-안내학사제도'


def login_term():
    date = datetime.now(timezone(timedelta(hours=9)))
    return {'year': date.year, 'semester': '1' if date.month <= 7 else '2'}


def previous_term(term):
    return {'year': term['year'], 'semester': '1'} if term['semester'] == '2' else {
        'year': term['year'] - 1, 'semester': '2'}


def finite(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def registration_totals(rows):
    """Count final registrations, including F; persist only aggregates, not course records.

    Unknown syntax, ambiguous exempt-course labels and duplicate registrations fail closed.
    Exemption matching is deliberately narrow, never substring '봉사' => exempt.
    """
    if not isinstance(rows, list) or not 1 <= len(rows) <= 40:
        raise ValueError('unavailable final registrations')
    counted = exempt = 0.0
    seen = set()
    compact = lambda value: re.sub(r'\s+', '', unicodedata.normalize('NFKC', value))
    for row in rows:
        code, name, category, time_points = (
            getattr(row, key, None) for key in ('code', 'name', 'category', 'time_points'))
        if not all(isinstance(v, str) and v.strip() and len(v) <= 200 and
                not re.search(r'[\x00-\x1f\x7f]', v) for v in (code, name, category, time_points)):
            raise ValueError('invalid registration')
        code = code.strip()
        if code in seen:
            raise ValueError('duplicate registration')
        seen.add(code)
        match = re.fullmatch(r'\s*\d+(?:\.\d+)?\s*/\s*(\d+(?:\.\d+)?)(?:\s*\(\s*\d+(?:\.\d+)?\s*\))?\s*', time_points)
        if not match or not finite(float(match[1]), 0, 20):
            raise ValueError('unknown registration credits')
        credits = float(match[1])
        title, kind = compact(name), compact(category)
        excluded = (kind in {'채플', '군사학', 'K-MOOC'} or
            title in {'한반도평화와통일', '사회봉사실천', '교육봉사활동'} or
            re.fullmatch(r'채플(?:\(?\d\)?)?', title) is not None or
            re.fullmatch(r'군사학(?:\(?[1-8]\)?)?', title) is not None or
            title.startswith('[K-MOOC]'))
        if not excluded and (re.search(r'K.?MOOC|군사학|교육봉사|사회봉사실천|한반도평화와통일|채플', title, re.I)):
            raise ValueError('ambiguous exempt course')
        if excluded:
            exempt += credits
        else:
            counted += credits
    if not 0 < counted <= 40 or exempt > 20:
        raise ValueError('implausible final registered total')
    return {'registeredCredits': counted, 'excludedCredits': exempt}


def calculated_limit(snapshot, term, *, clock=None):
    """Return a term/freshness-bound estimate, or None (never guess missing history).

    Current supported ordinary cases: first-year second term and regular grades2-4.
    First term/promotion-year cumulative GPA, transfer, gaps/leave, probation,
    excess semesters and future policies intentionally require manual verification.
    """
    if term != SUPPORTED_TERM or snapshot.get('sourceStatus', {}).get('profile') != 'fresh':
        return None
    history = snapshot.get('creditHistory') or {}
    if history.get('status') != 'fresh' or history.get('targetTerm') != term or history.get('isTransferStudent') is not False:
        return None
    try:
        captured = datetime.fromisoformat(history['capturedAt'])
        if captured.tzinfo is None:
            return None
        age = ((clock or datetime.now(timezone.utc)) - captured).total_seconds()
        if not -300 <= age < 86400:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    grade, semester_count = snapshot.get('grade'), snapshot.get('term')
    if isinstance(grade, str) and re.fullmatch('[1-4]', grade):
        grade = int(grade)
    if isinstance(semester_count, str) and re.fullmatch('[1-8]', semester_count):
        semester_count = int(semester_count)
    # Only an ordinary on-track term: no inferred leave/return/exchange progression.
    if type(grade) is not int or not 1 <= grade <= 4 or type(semester_count) is not int or semester_count != grade * 2:
        return None
    semesters = history.get('semesters') or []
    if len(semesters) != 1:
        return None
    prev = semesters[0]
    if {k: prev.get(k) for k in ('year', 'semester')} != previous_term(term):
        return None
    gpa, registered = prev.get('gpa'), prev.get('registeredCredits')
    if not finite(gpa, 0, 4.5) or not finite(registered, 0.5, 40):
        return None
    if prev.get('academicProbation') is not False or prev.get('flunked') is not False or gpa < 1.5:
        return None
    if not finite(prev.get('excludedCredits'), 0, 20):
        return None
    if grade == 1:
        if registered > 22:
            return None
        base, honors, carry = min(22, 38 - registered), 0, 0
        reasons = ['1학년 연간 38학점·학기 최대 22학점 기준', '1학년 2학기에는 성적 우수 추가·이월을 적용하지 않음']
    else:
        base = 19
        honors = 3 if gpa >= 4 else 0
        carry = min(3, max(0, 19 - registered))
        reasons = ['기본 19학점', '직전 정규학기 평점 4.0 이상: +3학점' if honors else '성적 우수 추가학점 없음',
            f'직전 최종 신청 {registered:g}학점 기준 이월: +{carry:g}학점']
    exact = min(25, base + honors + carry)
    cap = math.floor(exact)  # Existing goal/manual input contract is integer credits.
    if not 1 <= cap <= 25:
        return None
    if exact != cap:
        reasons.append('목표 학점은 정수 입력이므로 소수점 이하는 보수적으로 내림')
    if prev['excludedCredits']:
        reasons.append(f"채플 등 한도 제외 과목 {prev['excludedCredits']:g}학점은 이월 계산에서 제외")
    return {'cap': cap, 'calculatedLimit': exact, 'schoolLimit': None, 'userLimit': None,
        'kind': 'calculated-school-rules', 'confirmed': False,
        'source': '학교 조회 이력으로 앱 계산 · 학교 확정 한도 아님',
        'baseCredits': base, 'honorsCredits': honors, 'carryCredits': carry,
        'reasons': reasons, 'ruleVersion': VERSION, 'guideUrl': GUIDE,
        'targetTerm': term, 'capturedAt': history['capturedAt'],
        'caveat': '휴학·교환 등 예외와 최종 수강 가능 학점은 u-SAINT에서 확인해 주세요.'}
