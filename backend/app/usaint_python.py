"""Read-only rusaint 0.16.3 integration. Never persist/log credentials or native records."""
import asyncio
import importlib
import importlib.metadata
from math import isfinite
import re
from datetime import datetime, timezone
from .credit_limits import login_term, previous_term, registration_totals, SUPPORTED_TERM


class UsaintPythonUnavailable(RuntimeError):
    pass


def load_api():
    return importlib.import_module("rusaint")


def python_status():
    try:
        version = importlib.metadata.version("rusaint")
    except Exception:
        return {"installed": False, "available": False, "version": None}
    try:
        api = load_api()  # Loads the local DLL only; does not create a session or contact school.
        supported = version == "0.16.3" and all(hasattr(api, name) for name in (
            "USaintSessionBuilder", "StudentInformationApplicationBuilder",
            "CourseGradesApplicationBuilder", "GraduationRequirementsApplicationBuilder"))
        return {"installed": True, "available": supported, "version": version}
    except Exception:
        return {"installed": True, "available": False, "version": version}


def points(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if not re.fullmatch(r"\d+(?:\.\d+)?", value.strip()):
            return None
        value = float(value.strip())
    return float(value) if isinstance(value, (int, float)) and isfinite(value) and 0 <= value <= 5000 else None


def completion_status(grade, credits):
    """Bucket only explicit final passing marks; never persist the native mark itself."""
    mark = grade.strip().upper() if isinstance(grade, str) else ''
    if mark in {'F', 'NP', 'U'}:
        return '미이수'
    earned = points(credits)
    if earned is not None and earned > 0 and (
        re.fullmatch(r'[ABCD](?:[+0-])?', mark) or mark == 'P'
    ):
        return 'completed'
    return '성적 기록 · 이수 판정 추가 확인'


async def read_profile(api, student_id, password):
    # A new native session belongs only to this request. No session serialization/cookie files.
    session = await asyncio.wait_for(api.USaintSessionBuilder().with_password(student_id, password), 25)
    password = None  # Not a promise of Python/native memory secure erasure.
    application = await asyncio.wait_for(api.StudentInformationApplicationBuilder().build(session), 10)
    general = await asyncio.wait_for(application.general(), 10)
    # Do not serialize general: it can contain rrn, contact, address and image fields.
    profile = {"name": general.name, "department": general.department,
               "college": getattr(general, "collage", None), "major": getattr(general, "major", None),
               "admissionYear": getattr(general, "apply_year", None),
               "grade": general.grade, "term": general.term, "completedCourses": [],
               "graduation": {}, "requirements": [], "maxCredits": None,
               "creditLimitSource": "개인 수강 학점 한도는 아직 연결하지 않았습니다.",
               "sourceStatus": {"profile": "fresh", "grades": "unknown", "graduation": "unknown"},
               "creditHistory": {"status": "unknown"}}
    transfer = getattr(general, 'is_transfer_student', None)
    general = application = None
    grades_app = None
    try:
        async def grades():
            nonlocal grades_app
            grades_app = await api.CourseGradesApplicationBuilder().build(session)
            return await grades_app.grades_by_classification(api.CourseType.BACHELOR)
        result = await asyncio.wait_for(grades(), 12)
        if len(result.grades) > 500:
            raise ValueError("too many grades")
        profile["completedCourses"] = [{"code": row.course_code, "name": row.course_name,
            "credits": points(row.credits), "category": row.classification,
            "status": completion_status(row.grade, row.credits)}
            for row in result.grades]
        profile["sourceStatus"]["grades"] = "fresh"
    except Exception:
        # Partial retrieval is unknown, never an invented success/empty graduation requirement.
        pass
    try:
        profile['creditHistory'] = await asyncio.wait_for(
            read_credit_history(api, session, grades_app, transfer), 18)
    except Exception:
        # Optional failure: never copy native exceptions or partial course lists.
        pass
    try:
        audit = await asyncio.wait_for(api.GraduationRequirementsApplicationBuilder().build(session), 8)
    except Exception:
        return profile
    try:
        student = await asyncio.wait_for(audit.student_info(), 6)
        profile["graduation"] = {"completed": points(student.completed_points), "required": points(student.graduation_points)}
    except Exception:
        pass
    try:
        result = await asyncio.wait_for(audit.requirements(), 6)
        if len(result.requirements) > 100:
            raise ValueError("too many requirements")
        rows = []
        for row in result.requirements.values():
            required, completed = points(row.requirement), points(row.calculation)
            remaining = max(0.0, required - completed) if required is not None and completed is not None else None
            rows.append({"name": row.name, "category": row.category, "required": required,
                         "completed": completed, "remaining": remaining, "satisfied": row.result,
                         "unit": "unknown"})  # Audit rows can be credits/counts; never guess units.
        profile["requirements"] = rows
        profile["sourceStatus"]["graduation"] = "fresh"
    except Exception:
        pass
    return profile


async def read_credit_history(api, session, grades_app, transfer):
    term = login_term()
    if term != SUPPORTED_TERM or transfer is not False:
        return {'status': 'unknown'}
    if grades_app is None:
        grades_app = await api.CourseGradesApplicationBuilder().build(session)
    rows = await grades_app.semesters(api.CourseType.BACHELOR)
    if not isinstance(rows, list) or len(rows) > 80:
        raise ValueError('invalid semester history')
    previous = previous_term(term)
    native_term = api.SemesterType.ONE if previous['semester'] == '1' else api.SemesterType.TWO
    matches = [r for r in rows if r.year == previous['year'] and r.semester == native_term]
    if len(matches) != 1:
        raise ValueError('missing or ambiguous previous regular term')
    row = matches[0]
    gpa = points(row.grade_points_average)
    probation, flunked = row.academic_probation, row.flunked
    if gpa is None or gpa > 4.5 or type(probation) is not bool or type(flunked) is not bool:
        raise ValueError('invalid semester summary')
    registration = await api.CourseRegistrationStatusApplicationBuilder().build(session)
    lectures = await registration.lectures(previous['year'], native_term)
    totals = registration_totals(lectures)
    return {'status': 'fresh', 'targetTerm': term,
        'capturedAt': datetime.now(timezone.utc).isoformat(), 'isTransferStudent': transfer,
        'semesters': [{**previous, 'gpa': gpa, **totals,
            'academicProbation': probation, 'flunked': flunked}]}


def fetch_snapshot(student_id, password):
    try:
        api = load_api()
        return asyncio.run(asyncio.wait_for(read_profile(api, student_id, password), 110))
    except Exception:
        # Never parse/echo native error strings: they may contain upstream or credential values.
        raise UsaintPythonUnavailable("학교 인증 또는 학사정보 조회를 완료하지 못했습니다. 입력 정보와 학교 접속 상태를 확인해 주세요.") from None
    finally:
        password = None
