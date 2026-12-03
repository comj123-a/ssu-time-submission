"""Evaluate authored frozen cases locally; preserve first outputs, never tune labels.

Only metrics go to stdout. Detailed reports go to the ignored artifacts folder.
Model failures count as missed claims, never as successful abstentions.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.review_instruct import InstructExtractor, fingerprint, ATTRIBUTES, POLICY


def evaluate(cases, report, manifest):
    if report.exists():
        raise ValueError('preserve the original report; choose a new output path')
    report.parent.mkdir(parents=True, exist_ok=True)
    out = {'manifest':manifest, 'results':[], 'promptFrozenBeforeInference':True,
           'humanReferenceIndependentlyVerified':False, 'semanticAccuracyGuaranteed':False}
    report.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf8')
    model = InstructExtractor()
    for case in cases:
        start = monotonic()
        try:
            claims = model.extract(case['text'])
            pred = {}
            for feature in ATTRIBUTES:
                levels = {c['level'] for c in claims if c['attribute']==feature and c['verified']}
                if levels:
                    pred[feature] = next(iter(levels)) if len(levels)==1 else 'mixed'
            row = {'id':case['id'], 'labels':case['labels'], 'predictions':pred, 'claims':claims}
        except Exception as error:
            row = {'id':case['id'], 'labels':case['labels'], 'predictions':{}, 'error':type(error).__name__}
        row['seconds'] = round(monotonic()-start, 3)
        out['results'].append(row)
        report.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf8')
        print(json.dumps({'completed':len(out['results']), 'total':len(cases), 'id':case['id'],
            'error':row.get('error'), 'seconds':row['seconds']}, ensure_ascii=False), flush=True)
    wrong, missed, correct = [], [], 0
    case_by_id = {c['id']:c for c in cases}
    for r in out['results']:
        for f in ATTRIBUTES:
            if f in case_by_id[r['id']].get('exclude', []):
                continue
            gold, pred = r['labels'].get(f), r['predictions'].get(f)
            if pred is not None:
                if pred == gold:
                    correct += 1
                else:
                    wrong.append({'id':r['id'], 'feature':f, 'gold':gold, 'predicted':pred})
            if gold is not None and pred != gold:
                missed.append({'id':r['id'], 'feature':f, 'gold':gold, 'predicted':pred})
    out['metrics'] = {'correctLevelClaims':correct, 'wrongLevelClaims':len(wrong),
        'goldLevelClaims':sum(len(c['labels']) for c in cases), 'missedOrWrongGoldClaims':len(missed),
        'errors':sum('error' in r for r in out['results']), 'wrong':wrong, 'missed':missed,
        'meanSeconds':round(sum(r['seconds'] for r in out['results'])/len(cases),3)}
    report.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(out['metrics'], ensure_ascii=False), flush=True)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cases', type=Path, default=ROOT/'tests/fixtures/review_instruct_holdout_v1.json')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if not args.output.resolve().is_relative_to((ROOT/'artifacts').resolve()):
        p.error('use an ignored artifacts output path')
    raw = args.cases.read_bytes()
    cases = json.loads(raw)['cases']
    evaluate(cases,args.output,{'datasetSha256':sha256(raw).hexdigest(),
        'promptFingerprint':fingerprint(), 'policy':POLICY,
        'previousV1OutputsInspected':True})


if __name__=='__main__':
    main()
