"""Invented text fixtures authored for the demo; never scraped real reviews."""
from .sample_data import CATALOG

PHRASES = {
    "assignment": ["과제가 적어요", "과제량은 보통이에요", "과제가 많아요"],
    "teamwork": ["팀플이 없어요", "팀플은 한 번 했어요", "팀플이 많아요"],
    "exam": ["시험 부담이 적어요", "시험 부담은 보통이에요", "시험 부담이 커요"],
    "difficulty": ["난이도가 쉬운 편이에요", "난이도는 보통이에요", "난이도가 어려워요"],
    "grading": ["학점을 짜게 줘요", "학점은 보통이에요", "학점을 후하게 줘요"],
    "attendance": ["출석을 안 불러요", "출석 기준은 보통이에요", "출석을 매번 체크해요"],
    "atmosphere": ["수업 분위기는 차분해요", "수업 분위기는 보통이에요", "수업 분위기는 활기차요"],
}

# Authored paraphrases (not scraped reviews). These expose real semantic fallback.
ASSIGNMENT_PARAPHRASES = ["과제는 한 학기에 손에 꼽을 정도예요", "과제량은 보통이에요", "과제가 상당한 분량이에요"]


def sample_reviews():
    reviews = []
    for course in CATALOG:
        for section in course["sections"]:
            if not section["features"]:
                continue
            phrases = [PHRASES[key][0 if v < .34 else 1 if v < .67 else 2] for key, v in section["features"].items()]
            reviews.append({"id": f"example-{section['id']}-1", "sectionId": section["id"], "text": ". ".join(phrases) + "."})
            paraphrases = list(phrases)
            value = section["features"]["assignment"]
            paraphrases[0] = ASSIGNMENT_PARAPHRASES[0 if value < .34 else 1 if value < .67 else 2]
            reviews.append({"id": f"example-{section['id']}-2", "sectionId": section["id"], "text": "가상 평가 예제입니다. " + ". ".join(reversed(paraphrases)) + "."})
    return reviews
