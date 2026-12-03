"""Offline dev/test leakage check. Emits counts only, never review texts or group identifiers."""
import argparse
import json
from pathlib import Path
import sys
import unicodedata
import re

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.evaluate_labeled_reviews import validate_dataset
from backend.app.prepared_data import read_json


def normalized(text):
    return re.sub(r'[^a-z0-9가-힣]', '', unicodedata.normalize('NFKC',text).casefold())


def grams(text):
    return {text[i:i+5] for i in range(max(1,len(text)-4))}


def check_split(dev, test, *, threshold=.85):
    validate_dataset(dev);validate_dataset(test)
    if dev['split']!='dev' or test['split']!='test' or dev['datasetKind']!=test['datasetKind']:
        raise ValueError('dev/test declaration mismatch')
    if not .5<=threshold<=1: raise ValueError('invalid overlap threshold')
    a=[normalized(c['text']) for c in dev['cases']];b=[normalized(c['text']) for c in test['cases']]
    group_overlap = len({c['group'] for c in dev['cases']} & {c['group'] for c in test['cases']})
    exact = len(set(a)&set(b))
    ga=[grams(t) for t in a];gb=[grams(t) for t in b]
    near=0
    for i,x in enumerate(a):
        for j,y in enumerate(b):
            if x==y or min(len(x),len(y))<20: continue
            union=ga[i]|gb[j]
            if union and len(ga[i]&gb[j])/len(union)>=threshold: near+=1
    return {'ok':not (group_overlap or exact or near), 'devCases':len(a),'testCases':len(b),
        'overlappingGroups':group_overlap,'normalizedExactTexts':exact,'nearDuplicatePairs':near,
        'method':'normalized-character-5gram-jaccard','threshold':threshold,
        'sourceVerified':False,'labelsIndependentlyVerified':False,
        'warning':'같은 익명 과목·교수·학기 그룹은 분리해야 합니다. 유사 복사 후보를 점검하는 휴리스틱이며 의미 누출·표본 독립성 전체를 보장하지 않습니다.'}


def load(path):
    path=Path(path)
    if path.stat().st_size>2_000_000:raise ValueError('oversized')
    return read_json(path.read_bytes(),limit=2_000_000)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dev');parser.add_argument('test');args=parser.parse_args()
    try:report=check_split(load(args.dev),load(args.test))
    except (OSError,ValueError):
        print(json.dumps({'ok':False,'message':'파일 규격·분할·종류를 확인하세요. 입력은 출력하지 않습니다.'},ensure_ascii=False));return 2
    print(json.dumps(report,ensure_ascii=False,indent=2));return 0 if report['ok'] else 1


if __name__=='__main__':raise SystemExit(main())
