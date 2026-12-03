"""Evaluate provisional authored stress cases; no school/review acquisition."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.reviews import analyze_reviews, RULES_VERSION
from backend.app.sample_data import CATALOG, FEATURES
from backend.app.storage import save_hash
from scripts.evaluate_labeled_reviews import predicted_label, summarize, LABELS


def dataset(split):
    if split not in ('dev', 'validation'): raise ValueError('unsupported split')
    path = ROOT / f'data/examples/review-stress-{split}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    if (data.get('schemaVersion') != 'ssu-review-stress-v1' or data.get('source') != 'synthetic'
            or data.get('split') != split or data.get('labelOrigin') != 'assistant-authored-provisional'):
        raise ValueError('invalid authored dataset')
    ids, texts = set(), set()
    for case in data['cases']:
        text = ' '.join(case['text'].split())
        if case['id'] in ids or text in texts or not text or not set(case['expected']).issubset(FEATURES):
            raise ValueError('invalid case identity')
        if any(v not in LABELS for v in case['expected'].values()): raise ValueError('invalid labels')
        ids.add(case['id']); texts.add(text)
    return data


def evaluate(split='dev', analyzer='rules'):
    data = dataset(split)
    pairs, focused, failures = [], [], []
    for case in data['cases']:
        profile = analyze_reviews([{'id': case['id'], 'sectionId': 'ds-A', 'text': case['text']}],
                                  CATALOG, analyzer=analyzer)['profiles']['ds-A']
        for key in FEATURES:
            gold = case['expected'].get(key, 'missing')
            predicted = predicted_label(profile['featureProfiles'][key])
            pairs.append((gold, predicted))
            if key in case['expected']: focused.append((gold, predicted))
            if gold != predicted:
                failures.append({'caseId': case['id'], 'feature': key, 'expected': gold, 'predicted': predicted})
    return {'source': 'synthetic', 'labelOrigin': data['labelOrigin'], 'independentlyVerified': False,
            'realReviewAccuracyMeasured': False, 'split': split, 'analyzer': analyzer,
            'rulesVersion': RULES_VERSION, 'datasetFingerprint': save_hash(data), 'cases': len(data['cases']),
            'allFeatures': summarize(pairs), 'focusedFeatures': summarize(focused), 'failures': failures}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--split', choices=('dev', 'validation'), default='dev')
    parser.add_argument('--analyzer', choices=('rules', 'sbert-hybrid'), default='rules')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = evaluate(args.split, args.analyzer)
    if args.output:
        target = args.output.resolve()
        if not target.is_relative_to((ROOT / 'artifacts').resolve()):
            parser.error('reports must stay inside ignored artifacts/')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__': raise SystemExit(main())
