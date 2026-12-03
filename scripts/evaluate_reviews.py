"""Small authored regression set; not an independent real-review accuracy benchmark."""
import argparse
import json
from pathlib import Path
import sys

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from backend.app.reviews import analyze_reviews
from backend.app.sample_data import CATALOG


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--analyzer",choices=["rules","sbert-hybrid"],default="rules")
    args=parser.parse_args()
    cases=json.loads((root/"data/examples/review-cases.json").read_text(encoding="utf-8"))
    correct=abstentions=wrong_estimates=0
    failures=[]
    for index,case in enumerate(cases):
        a=analyze_reviews([{"id":str(index),"sectionId":"ds-A","text":case["text"]}],CATALOG,analyzer=args.analyzer)
        actual=a["profiles"]["ds-A"]["features"][case["feature"]]
        correct+=actual==case["expected"]
        abstentions+=actual is None
        wrong_estimates+=actual is not None and actual!=case["expected"]
        if actual!=case["expected"]:failures.append({"case":index,"feature":case["feature"],"expected":case["expected"],"actual":actual})
    print(json.dumps({"analyzer":args.analyzer,"cases":len(cases),"matching":correct,"abstentions":abstentions,"wrongEstimates":wrong_estimates,"failures":failures,"note":"Authored regression fixtures only; NOT measured real-world accuracy."},indent=2))
    return int(bool(failures))


if __name__=="__main__":raise SystemExit(main())
