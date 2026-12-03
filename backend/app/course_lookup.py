"""Explicit public course lookup only. No credential/session persistence or recommendation import."""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import math
import re
from .academic import academic_status, LoginGate
from .usaint_python import load_api

lookup_gate = LoginGate(limit=10, window=60)


class CatalogUnavailable(RuntimeError):
    pass


def safe_text(value, limit, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError("invalid course field")
    value.encode("utf-8")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
        raise ValueError("invalid course field")
    return value.strip()


def credits_from_text(value):
    # Only the displayed hours/credits(design) syntax; never pick an arbitrary number.
    match = re.fullmatch(r"\s*\d+(?:\.\d+)?\s*/\s*(\d+(?:\.\d+)?)(?:\s*\(\s*\d+(?:\.\d+)?\s*\))?\s*", value or "")
    if not match:
        return None
    credits = float(match[1])
    return credits if math.isfinite(credits) and 0 <= credits <= 20 else None


def normalize_lectures(rows, year, semester, *, max_rows=200):
    if not isinstance(rows, list):
        raise ValueError("invalid course list")
    items = []
    for row in rows[:max_rows]:
        code, name = safe_text(row.code, 80, required=True), safe_text(row.name, 200, required=True)
        division = safe_text(row.division, 30)
        professor = safe_text(row.professor, 200)
        time_points = safe_text(row.time_points, 80)
        schedule = safe_text(row.schedule_room, 800)
        target = safe_text(row.target, 400)
        identity = f"{year}:{semester}:{code}:{division}:{professor}"
        items.append({"id": sha256(identity.encode()).hexdigest()[:24], "code": code, "name": name,
                      "division": division, "professor": professor,
                      "department": safe_text(row.department, 200), "category": safe_text(row.category, 80),
                      "credits": credits_from_text(time_points), "timePointsText": time_points,
                      "scheduleText": schedule, "targetText": target,
                      "eligibility": "unknown", "scheduleParsed": False})
    identities = [row["id"] for row in items]
    for row in items:
        row["duplicateIdentity"] = identities.count(row["id"]) > 1
    return {"items": items, "meta": {"year": year, "semester": semester,
        "source": "usaint-public", "capturedAt": datetime.now(timezone.utc).isoformat(),
        "totalMatched": len(rows), "displayed": len(items), "limited": len(rows) > max_rows,
        "sourceVerified": False, "catalogConnected": False, "academicConnected": False,
        "warning": "개설 정보 조회이며 개인 수강 가능·자리 확보를 확인한 결과가 아닙니다. 시간표 추천에는 아직 적용하지 않습니다."}}


async def read_lectures(api, year, semester, search_by, query):
    kinds = {"1": api.SemesterType.ONE, "2": api.SemesterType.TWO,
             "summer": api.SemesterType.SUMMER, "winter": api.SemesterType.WINTER}
    # Anonymous session has no student identifier/password. Do not serialize it.
    session = api.USaintSessionBuilder().anonymous()
    application = await api.CourseScheduleApplicationBuilder().build(session)
    categories = api.LectureCategoryBuilder()
    category = categories.find_by_lecture(query) if search_by == "course" else categories.find_by_professor(query)
    return await application.find_lectures(year, kinds[semester], category)


def search_courses(year, semester, search_by, query):
    if type(year) is not int or not 2000 <= year <= 2100 or semester not in ("1", "2", "summer", "winter") or search_by not in ("course", "professor"):
        raise ValueError("invalid course query")
    query = safe_text(query, 80, required=True)
    if len(query) < 2:
        raise ValueError("invalid course query")
    setup = academic_status()
    if not setup["enabled"] or setup.get("provider") != "python-rusaint":
        raise CatalogUnavailable("학교 조회가 비활성입니다. start-usaint.cmd로 실행해 주세요.")
    try:
        api = load_api()
        rows = asyncio.run(asyncio.wait_for(read_lectures(api, year, semester, search_by, query), 60))
        result = normalize_lectures(rows, year, semester)
        result["meta"].update({"searchBy": search_by, "query": query})
        return result
    except Exception:
        raise CatalogUnavailable("공개 강의 조회를 완료하지 못했습니다. 학교 접속 상태·학기·검색어를 확인해 주세요.") from None
