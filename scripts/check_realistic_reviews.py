"""Realistic authored reviews: CPU analysis, persistence, API recommendation and evidence.

No real identities, school calls, Everytime access or injected feature values.
"""
from copy import deepcopy
import argparse
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.storage import Store
from backend.app.synthetic_review_demo import context, documents, validate_database
from backend.app.prepared_data import PreparedStore
from backend.app.review_vectors import ReviewVectorStore
from backend.app.review_embeddings import get_embedder, MODEL_NAME
from backend.app.engine import overlap, allowed_section


def scenarios():
    base = {'courseIds': ['realistic-fixed', 'realistic-web'], 'goalCredits': 6,
        'analyzer': 'sbert-hybrid', 'general': {'autoAdd': False},
        'preferences': {'priority': 'taste', 'targets': {'assignment': {'value': .15, 'weight': 3}}}}
    cases = []
    def add(name, expected=None):
        body = deepcopy(base)
        cases.append({'name': name, 'request': body, 'expectedSection': expected})
        return body
    add('과제 적음', 'realistic-web-A')
    body = add('과제 많음', 'realistic-web-B')
    body['preferences']['targets']['assignment']['value'] = .85
    body = add('팀플 적음', 'realistic-web-A')
    body['preferences']['targets'] = {'teamwork': {'value': .15, 'weight': 3}}
    body = add('시험 부담 적음', 'realistic-web-B')
    body['preferences']['targets'] = {'exam': {'value': .15, 'weight': 3}}
    body = add('공강 우선 절충', 'realistic-web-B')
    body['preferences']['priority'] = 'lifestyle'
    body['distribution'] = 'compact'  # Attendance preference must be explicit, not inherited from "any".
    body = add('기초 수업과 시간 충돌 회피', 'realistic-db-B')
    body['courseIds'] = ['realistic-fixed', 'realistic-db']
    body = add('분반 고정', 'realistic-web-B')
    body['pins'] = {'realistic-web': 'realistic-web-B'}
    body = add('개인 일정 준수')
    body['preferences']['blockedTimes'] = [{'day': 1, 'start': 540, 'end': 630}]
    body = add('교양 추가')
    body.update(goalCredits=8, general={'autoAdd': True, 'keywords': '심리'})
    body = add('상반된 리뷰 보류', 'realistic-web-C')
    body.update(courseIds=['realistic-web'], goalCredits=3, pins={'realistic-web':'realistic-web-C'})
    body = add('상관없음')
    body['preferences']['targets']['assignment']['value'] = None
    body = add('필수 공강 충돌')
    body['preferences']['hardFreeDays'] = [0]
    body = add('6과목 18학점')
    body.update(courseIds=['realistic-fixed','realistic-web','realistic-db','realistic-os','realistic-ai','realistic-net'], goalCredits=18)
    return cases


def require(value, message):
    if not value: raise AssertionError(message)


def check(path, *, embedder=None):
    path = validate_database(path)
    model = embedder or get_embedder()
    store = Store(path)
    ctx = context(store, embedder=model, fixture_name='realistic')
    meta = ctx['meta']['reviewAnalysis']
    require(len(ctx['catalog']) == 8 and meta['reviewCount'] == 80, 'authored fixture count mismatch')
    require(meta['vectorDimension'] == 384, 'expected 384-dimensional vectors')
    catalog, fixture = documents('realistic')
    prepared = PreparedStore(store)
    analysis = prepared.analysis(meta['analysisId'], meta['catalogFingerprint'])
    require(analysis['profiles']['realistic-web-C']['featureProfiles']['assignment']['status'] == 'mixed', 'contradiction flattened')
    vectors = ReviewVectorStore(store)
    rows = vectors.source_rows('prepared', meta['analysisId'], {'id':'synthetic-check-only'})
    _, cached, count = vectors.ensure_index('prepared', meta['analysisId'], rows, analysis, model)
    with patch.object(model, 'encode', side_effect=AssertionError('persisted cache must not encode')):
        again = context(Store(path), embedder=model, fixture_name='realistic')
        _, reopened, _ = ReviewVectorStore(Store(path)).ensure_index('prepared', meta['analysisId'], rows, analysis, model)
    require(again['meta']['reviewAnalysis']['cached'] and reopened, 'restart cache not reused')
    env = {'SSU_DATABASE_PATH':str(path), 'SSU_SYNTHETIC_REVIEW_DEMO':'1',
           'SSU_SYNTHETIC_REVIEW_FIXTURE':'realistic', 'SSU_ENABLE_USAINT':'0'}
    from fastapi.testclient import TestClient
    from backend.app.main import app, database
    from backend.app.academic import LoginGate
    checked = []
    with (patch.dict(os.environ, env),
          patch('backend.app.main.synthetic_review_context', side_effect=lambda s: context(s, embedder=model, fixture_name='realistic')),
          patch('backend.app.main.get_embedder', return_value=model),
          patch('backend.app.main.journey_gate', LoginGate(limit=100)),
          patch('backend.app.main.evidence_gate', LoginGate(limit=100)), TestClient(app) as client):
        database.cache_clear()
        client.post('/api/auth/demo', json={})
        headers = {'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
        require(client.get('/api/journey/bootstrap').json()['dataVersion'] == meta['catalogFingerprint'], 'wrong dataset in web')
        for case in scenarios():
            response = client.post('/api/journey/recommend', json=case['request'])
            require(response.status_code == 200, 'API failed: ' + case['name'])
            answer = response.json()
            plans = answer['plans']
            if case['name'] == '필수 공강 충돌':
                require(not plans and answer['meta']['status'] == 'infeasible', 'mandatory day silently relaxed')
            else:
                require(plans, 'no plan: ' + case['name'])
                if case['expectedSection']:
                    require(case['expectedSection'] in [s['id'] for s in plans[0]['sections']], 'unexpected section: ' + case['name'])
                for plan in plans:
                    require(set(case['request']['courseIds']).issubset(s['courseId'] for s in plan['sections']), 'selected course lost')
                    require(plan['credits'] <= case['request']['goalCredits'], 'credit goal exceeded')
                    require(all(allowed_section(s, case['request']['preferences']) for s in plan['sections']), 'hard time constraint violated')
                    meetings = [m for s in plan['sections'] for m in s['meetings']]
                    require(not any(overlap(a,b) for i,a in enumerate(meetings) for b in meetings[i+1:]), 'time overlap')
                if case['name'] == '상반된 리뷰 보류':
                    require(plans[0]['metrics']['observedFit'] is None, 'mixed reviews became a fit')
                if case['name'] == '교양 추가':
                    require(plans[0]['credits'] == 8 and plans[0]['addedCourseIds'] == ['realistic-psych'], 'wrong elective fill')
            require(all(r['text'] not in response.text for r in fixture['reviews']), 'raw review in recommendation')
            checked.append({'name':case['name'], 'passed':True, 'plans':len(plans)})
        first = scenarios()[0]['request']
        answer = client.post('/api/journey/recommend', json=first).json()
        evidence_request = {'request':first, 'sectionId':'realistic-web-A',
            'dataVersion':meta['catalogFingerprint'], 'reviewVersion':meta['analysisId']}
        response = client.post('/api/journey/evidence', json=evidence_request, headers=headers)
        require(response.status_code == 200, 'evidence endpoint failed')
        evidence = response.json()
        items = evidence['groups'][0]['items']
        require(items and evidence['meta']['synthetic'], 'missing or mislabeled authored evidence')
        original = {r['id']:r for r in fixture['reviews']}
        for item in items:
            require(item['quote'] in original[item['reviewId']]['text'], 'generated or mismatched quote')
            require(original[item['reviewId']]['sectionId'] == 'realistic-web-A', 'another professor quote')
        # Opposite preferences must not turn the same review into supporting evidence.
        evidence_request.update(sectionId='realistic-web-B')
        different = client.post('/api/journey/evidence', json=evidence_request, headers=headers).json()
        require(all(i['relation'] != 'aligned' for i in different['groups'][0]['items']), 'contrary review labeled aligned')
        saved = client.post('/api/journey/plans', headers=headers, json={
            'requestId':'c'*32, 'request':first, 'planId':answer['plans'][0]['id'],
            'name':'생활형 가상 리뷰 검증', 'dataVersion':meta['catalogFingerprint'],
            'analysisId':meta['analysisId'], 'policyVersion':None})
        require(saved.status_code == 200, 'plan save failed')
        listing = client.get('/api/journey/plans')
        require(listing.json()['items'], 'saved plan not restored')
        require(all(item['quote'] not in listing.text for item in items), 'evidence persisted into plan')
        client.cookies.clear(); client.post('/api/auth/demo', json={})
        require(client.get('/api/journey/plans').json()['items'] == [], 'another user plan exposed')
        database.cache_clear()
    return {'ok':True, 'source':'synthetic', 'realReviewAccuracyMeasured':False,
        'realCpuModelUsed':meta['model'] == MODEL_NAME, 'model':meta['model'],
        'courseCount':len(catalog.courses), 'sectionCount':sum(len(c.sections) for c in catalog.courses),
        'reviewCount':meta['reviewCount'], 'dimension':meta['vectorDimension'], 'sentenceCount':count,
        'initialIndexCached':cached, 'databaseRestartCacheVerified':True,
        'scenarios':checked, 'evidenceAndSaveVerified':True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'artifacts/realistic-review-check.json')
    parser.add_argument('--with-stress', action='store_true', help='Evaluate both authored splits using the already loaded CPU model')
    args = parser.parse_args()
    target = args.output.resolve()
    if not target.is_relative_to((ROOT/'artifacts').resolve()): parser.error('output must stay in artifacts/')
    report = check(ROOT / 'artifacts/synthetic-review-realistic-check.sqlite3')
    require(report['realCpuModelUsed'], 'CLI must use the configured real MiniLM model')
    if args.with_stress:
        from scripts.evaluate_review_stress import evaluate
        report['stressEvaluation'] = []
        for split in ('dev', 'validation'):
            result = evaluate(split, 'sbert-hybrid')
            report['stressEvaluation'].append({k: result[k] for k in (
                'split', 'cases', 'datasetFingerprint', 'focusedFeatures', 'failures',
                'labelOrigin', 'independentlyVerified', 'realReviewAccuracyMeasured')})
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__': raise SystemExit(main())
