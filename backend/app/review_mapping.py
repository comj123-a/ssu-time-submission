"""Metadata-only review matching preparation. Never fetches, persists or applies reviews."""
from pathlib import Path
from typing import Annotated, Literal
from pydantic import Field, StrictBool, StrictStr, TypeAdapter
from .academic import LoginGate
from .data_contracts import Contract, Identifier, ReviewReference, map_review, parse_catalog, preview
from .request_limits import validate_json

mapping_gate = LoginGate(limit=20, window=60)
REFERENCES = TypeAdapter(Annotated[list[ReviewReference], Field(min_length=1, max_length=100)])
EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"


class MappingRequest(Contract):
    # Preserve original JSON strings: parsing in a browser must not erase duplicate keys.
    catalogJson: Annotated[StrictStr, Field(min_length=2, max_length=240_000)]
    referencesJson: Annotated[StrictStr, Field(min_length=2, max_length=240_000)]
    referencesSource: Literal["synthetic", "authorized-provided"]
    rightsConfirmed: StrictBool = False
    resolutions: Annotated[dict[Identifier, Identifier], Field(max_length=100)] = Field(default_factory=dict)


class MappingInvalid(ValueError):
    pass


def example_input():
    return {
        "catalogJson": (EXAMPLES / "catalog-contract.json").read_text(encoding="utf-8"),
        "referencesJson": (EXAMPLES / "review-references.json").read_text(encoding="utf-8"),
        "referencesSource": "synthetic",
        "rightsConfirmed": False,
        "resolutions": {},
    }


def prepare_mapping(body: MappingRequest):
    if body.referencesSource != "synthetic" and not body.rightsConfirmed:
        raise MappingInvalid("제공받은 메타데이터의 사용 권한을 확인해 주세요.")
    try:
        validate_json(body.catalogJson.encode("utf-8"), 32)
        catalog = parse_catalog(body.catalogJson)
    except (ValueError, UnicodeError, RecursionError):
        raise MappingInvalid("강의 목록 JSON의 규격·중복 필드·학기·시간·사용 권한을 확인해 주세요.") from None
    try:
        validate_json(body.referencesJson.encode("utf-8"), 32)
        references = REFERENCES.validate_json(body.referencesJson)
        if len({r.id for r in references}) != len(references):
            raise ValueError("duplicate review ID")
    except (ValueError, UnicodeError, RecursionError):
        raise MappingInvalid("강의평 식별 정보 JSON은 고유 ID가 있는 1~100개 배열이어야 합니다. 원문·작성자·계정 정보는 넣지 마세요.") from None
    if set(body.resolutions) - {r.id for r in references}:
        raise MappingInvalid("분반 선택에 현재 입력에 없는 강의평 ID가 포함되어 있습니다.")
    diagnostics = preview(catalog)
    blockers = {item["sectionId"]: item["reasons"] for item in diagnostics["blockers"]}
    sections = {
        s.id: {"sectionId": s.id, "courseCode": c.code, "courseName": c.name,
               "division": s.division, "professors": s.professors, "credits": c.credits,
               "eligibility": s.eligibility.status, "blockers": blockers.get(s.id, [])}
        for c in catalog.courses for s in c.sections
    }
    items, counts, candidate_count = [], {}, 0
    for ref in references:
        initial = map_review(catalog, ref)
        candidate_count += len(initial["sectionIds"])
        if len(initial["sectionIds"]) > 200 or candidate_count > 5000:
            raise MappingInvalid("후보가 너무 많습니다. 과목 코드를 명시하거나 강의평 식별 정보를 나눠 검사해 주세요. 일부 후보만 남겨 확정하지 않습니다.")
        result, basis = initial, "metadata-exact" if initial["status"] == "matched" else "unresolved"
        if ref.sectionId and basis == "metadata-exact":
            basis = "provided-section"
        if ref.id in body.resolutions:
            chosen = body.resolutions[ref.id]
            if initial["status"] != "ambiguous" or chosen not in initial["sectionIds"]:
                raise MappingInvalid("직접 고른 분반은 해당 강의평의 모호한 후보 중 하나여야 합니다. 학기·교수·코드 불일치는 강제로 연결할 수 없습니다.")
            result = map_review(catalog, ref.model_copy(update={"sectionId": chosen}))
            basis = "manual-choice"
        status = result["status"]
        counts[status] = counts.get(status, 0) + 1
        items.append({"id": ref.id, "reference": ref.model_dump(mode="json"),
                      "status": status, "initialStatus": initial["status"], "basis": basis,
                      "selectedSectionId": result["sectionIds"][0] if status == "matched" else None,
                      "candidates": [sections[sid] for sid in initial["sectionIds"]],
                      "sourceVerified": False})
    return {"schemaVersion": "ssu-review-mapping-preview-v1", "items": items,
            "meta": {"catalog": diagnostics, "referencesSource": body.referencesSource,
                     "rightsAsserted": body.rightsConfirmed, "referenceCount": len(items), "counts": counts,
                     "sourceVerified": False, "persisted": False, "recommendationApplied": False,
                     "warning": "식별 정보 연결 준비 결과입니다. matched도 실제 출처·내용·수강 가능 여부를 검증한 뜻이 아닙니다. DB 저장·임베딩·추천 반영은 하지 않습니다."}}
