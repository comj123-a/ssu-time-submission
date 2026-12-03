"""Entirely invented examples; these are not real university offerings or reviews."""

FEATURES = {
    "assignment": "과제량",
    "teamwork": "팀플·발표",
    "exam": "시험 부담",
    "difficulty": "난이도",
    "grading": "학점 부여 성향",
    "attendance": "출석 엄격함",
    "atmosphere": "수업 분위기",
}


def section(code, teacher, slots, assignment, teamwork, exam, *, reviews=12):
    # Invented demonstration levels, not an inferred relation or a real review score.
    difficulty, grading, attendance, atmosphere = {
        "A": (.3, .85, .2, .25),
        "B": (.7, .55, .8, .75),
        "C": (.5, .7, .55, .5),
    }[code.rsplit("-", 1)[-1]]
    return {
        "id": code,
        "professor": teacher,
        "division": code.rsplit("-", 1)[-1],
        "meetings": [
            {"day": day, "start": start, "end": end}
            for day, start, end in slots
        ],
        "features": None if reviews == 0 else {
            "assignment": assignment, "teamwork": teamwork, "exam": exam,
            "difficulty": difficulty, "grading": grading,
            "attendance": attendance, "atmosphere": atmosphere,
        },
        "evidenceCount": reviews,
        "featureSource": "synthetic-manual-values",
        "eligibility": "sample-eligible",
    }


CATALOG = [
    {
        "id": "data-structures", "name": "자료구조", "credits": 3,
        "category": "전공필수", "description": "자료 표현과 알고리즘의 기초",
        "eligible": True, "sections": [
            section("ds-A", "가상 A 교수", [(0, 540, 630), (2, 540, 630)], .15, .1, .35),
            section("ds-B", "가상 B 교수", [(1, 630, 720), (3, 630, 720)], .8, .75, .55),
            section("ds-C", "가상 C 교수", [(0, 810, 900), (2, 810, 900)], .45, .25, .6),
        ],
    },
    {
        "id": "architecture", "name": "컴퓨터구조", "credits": 3,
        "category": "전공필수", "description": "컴퓨터의 구성과 동작 원리",
        "eligible": True, "sections": [
            section("ca-A", "가상 D 교수", [(0, 630, 720), (2, 630, 720)], .2, .1, .25),
            section("ca-B", "가상 E 교수", [(1, 810, 900), (3, 810, 900)], .6, .2, .55),
            section("ca-C", "가상 F 교수", [(0, 900, 990), (2, 900, 990)], .85, .5, .7),
        ],
    },
    {
        "id": "web-programming", "name": "웹프로그래밍", "credits": 3,
        "category": "전공선택", "description": "HTML, CSS, JavaScript와 웹 서비스",
        "eligible": True, "sections": [
            section("web-A", "가상 G 교수", [(0, 810, 900), (4, 540, 630)], .25, .6, .2),
            section("web-B", "가상 H 교수", [(1, 540, 630), (3, 540, 630)], .85, .85, .45),
            section("web-C", "가상 I 교수", [(0, 900, 990), (2, 900, 990)], .55, .45, .5),
        ],
    },
    {
        "id": "writing", "name": "사고와 표현", "credits": 3,
        "category": "교양필수", "description": "논리적인 사고와 글쓰기",
        "eligible": True, "sections": [
            section("writing-A", "가상 J 교수", [(2, 810, 900), (4, 630, 720)], .1, .05, .15),
            section("writing-B", "가상 K 교수", [(1, 900, 990), (3, 900, 990)], .7, .45, .3),
            section("writing-C", "가상 L 교수", [(0, 990, 1080), (2, 990, 1080)], .4, .1, .25),
        ],
    },
    {
        "id": "humanities", "name": "인간과 사회", "credits": 3,
        "category": "교양선택", "description": "근거 부족 상태를 확인하는 예제 과목",
        "eligible": True, "sections": [
            section("human-A", "가상 M 교수", [(1, 720, 810), (3, 720, 810)], .5, .5, .5, reviews=0),
            section("human-B", "가상 N 교수", [(0, 720, 810), (2, 720, 810)], .5, .5, .5, reviews=0),
        ],
    },
    {
        "id": "linear-algebra", "name": "선형대수", "credits": 3,
        "category": "전공선택", "description": "이미 이수한 과목의 선택 제한 예제",
        "eligible": False, "ineligibleReason": "예제 학생이 이미 이수한 과목이에요.",
        "sections": [section("linear-A", "가상 O 교수", [(1, 990, 1080)], .4, .1, .5)],
    },
    {
        "id": "project", "name": "프로젝트 실습", "credits": 4,
        "category": "전공선택", "description": "분반 고정과 시간 충돌을 확인하는 예제",
        "eligible": True, "sections": [
            section("project-A", "가상 P 교수", [(0, 540, 720)], .8, .9, .1),
            section("project-B", "가상 Q 교수", [(4, 720, 900)], .7, .8, .2),
        ],
    },
]

SNAPSHOT = {
    "mode": "sample",
    "name": "예제 학생", "department": "컴퓨터 분야 예제 전공", "grade": 2,
    "term": "가상 학기", "maxCredits": 19,
    "creditLimitSource": "시연용 설정값 · 실제 개인 한도 아님",
    "graduation": {"completed": 64, "required": 133},
    "remaining": {"전공필수": 12, "전공선택": 18, "교양필수": 6},
    "academicConnected": False, "embeddingsConnected": False,
}

DEFAULT_COURSES = ["data-structures", "architecture", "web-programming", "writing"]
