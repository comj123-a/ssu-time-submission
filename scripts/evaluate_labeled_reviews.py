"""Offline, text-redacted six-class evaluation; never acquires reviews."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.reviews import analyze_reviews, RULES_VERSION
from backend.app.sample_data import CATALOG, FEATURES
from backend.app.review_embeddings import EmbeddingUnavailable, model_identity, model_revision

from backend.app.evaluation_metrics import LABELS, LEVELS, predicted_label, summarize

def validate_dataset(data):
    if not isinstance(data, dict) or set(data) != {"schemaVersion", "datasetKind", "split", "rightsConfirmed", "annotators", "adjudicated", "cases"}:
        raise ValueError("평가 파일 최상위 필드가 규격과 달라요.")
    if data["schemaVersion"] != "ssu-review-labels-v1" or data["datasetKind"] not in ("synthetic", "independent-labeled") or data["split"] not in ("dev", "test"):
        raise ValueError("평가 파일 버전·종류·분할을 확인해 주세요.")
    if data["rightsConfirmed"] is not True or type(data["annotators"]) is not int or data["annotators"] not in (1, 2) or type(data["adjudicated"]) is not bool:
        raise ValueError("이용 권한과 라벨 작성 정보를 확인해 주세요.")
    if data["datasetKind"] == "independent-labeled" and (data["annotators"] != 2 or not data["adjudicated"]):
        raise ValueError("독립 평가 표시는 두 사람이 라벨링하고 불일치를 조정한 자료에만 사용해 주세요.")
    cases = data["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 500:
        raise ValueError("평가 문장은 1~500개여야 해요.")
    identifiers, texts = set(), set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "group", "text", "labels"}:
            raise ValueError("평가 문장 필드가 규격과 달라요.")
        if any(not isinstance(case[k], str) or not case[k].strip() for k in ("id", "group", "text")) or len(case["id"]) > 80 or len(case["group"]) > 80 or len(case["text"]) > 2000:
            raise ValueError("문장·익명 ID·그룹 형식을 확인해 주세요.")
        digest = sha256(" ".join(case["text"].split()).encode()).hexdigest()
        if case["id"] in identifiers or digest in texts:
            raise ValueError("중복 ID나 같은 문장을 제거해 주세요.")
        identifiers.add(case["id"])
        texts.add(digest)
        labels = case["labels"]
        if not isinstance(labels, dict) or set(labels) != set(FEATURES) or any(not isinstance(v, str) or v not in LABELS for v in labels.values()):
            raise ValueError("각 문장에 일곱 항목의 여섯 종류 라벨을 모두 지정해 주세요.")
    return data


def evaluate(data, analyzer="rules"):
    validate_dataset(data)
    all_pairs, by_feature, failures = [], {key: [] for key in FEATURES}, []
    for index, case in enumerate(data["cases"]):
        # Per-review evaluation, not a claim about professor-level aggregation.
        profile = analyze_reviews([{"id": str(index), "sectionId": "ds-A", "text": case["text"]}], CATALOG, analyzer=analyzer)["profiles"]["ds-A"]
        for key in FEATURES:
            pair = (case["labels"][key], predicted_label(profile["featureProfiles"][key]))
            all_pairs.append(pair)
            by_feature[key].append(pair)
            if pair[0] != pair[1]:
                failures.append({"caseIndex": index, "feature": key, "gold": pair[0], "predicted": pair[1]})
    return {"analyzer": analyzer, "rulesVersion": RULES_VERSION,
            "model": model_identity() if analyzer == "sbert-hybrid" else None,
            "modelRevision": model_revision() if analyzer == "sbert-hybrid" else None,
            "datasetKind": data["datasetKind"], "split": data["split"],
            "sourceVerified": False, "labelsIndependentlyVerified": False,
            "caseCount": len(data["cases"]), "groupCount": len({c["group"] for c in data["cases"]}),
            "overall": summarize(all_pairs), "perFeature": {k: summarize(v) for k, v in by_feature.items()},
            "failures": failures,
            "note": "Declared labels/rights are not verified. Synthetic results are NOT real-review accuracy. No raw texts or identifying IDs emitted."}


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 중복 키를 제거해 주세요.")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--analyzer", choices=("rules", "sbert-hybrid"), default="rules")
    args = parser.parse_args()
    try:
        if args.input.stat().st_size > 2_000_000:
            raise ValueError("평가 파일은 2MB 이하여야 해요.")
        data = json.loads(args.input.read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_keys)
        report = evaluate(data, args.analyzer)
    except (OSError, ValueError, RecursionError, EmbeddingUnavailable):
        # Parsing errors can contain excerpts: never print exception text/raw input.
        print("평가 실패: 파일 규격·라벨·권한 표시·로컬 모델 설정을 확인해 주세요.", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0  # A low score is an evaluation outcome, not an execution failure.


if __name__ == "__main__":
    raise SystemExit(main())
