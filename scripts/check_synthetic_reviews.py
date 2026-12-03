"""Reproducible real-CPU integration check; never reads the school/user database."""
import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.synthetic_review_demo import DEMO_DATABASE, context, documents, scenarios
from backend.app.storage import Store
from backend.app.prepared_data import PreparedStore
from backend.app.reviews import rule_votes
from backend.app.review_embeddings import get_embedder


def require(value, message):
    if not value:
        raise AssertionError(message)


def check():
    # Fix the database explicitly; SSU_DATABASE_PATH from a user server is not inherited.
    started = perf_counter()
    store = Store(DEMO_DATABASE)
    embedder = get_embedder()
    ctx = context(store, embedder=embedder)
    meta = ctx['meta']['reviewAnalysis']
    require(meta['vectorDimension'] == 384, 'expected real MiniLM vectors')
    require(meta['model'] == 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', 'wrong model')
    require(meta['modelEvidenceCount'] > 0, 'model evidence was not exercised')
    catalog, reviews = documents()
    paraphrase = next(r for r in reviews['reviews'] if r['id'] == 'syn-b-3')
    require(rule_votes(paraphrase['text'], 'assignment')[0] == [], 'semantic probe must not be classified by rules')
    prepared = PreparedStore(store)
    analysis = prepared.analysis(meta['analysisId'], meta['catalogFingerprint'])
    require(any(e['method'] == 'nli' and e['reviewId'] == 'syn-b-3'
                for e in analysis['profiles']['synthetic-web-B']['featureProfiles']['assignment']['evidence']),
            'semantic probe was not used')
    semantic = analysis['profiles']['synthetic-semantic-E']['featureProfiles']['assignment']
    require(semantic['value'] == .9 and semantic['support'] == 1
            and semantic['evidence'][0]['method'] == 'nli', 'semantic-only section used non-model evidence')
    with store.connection() as db:
        rows = db.execute('SELECT id,vector FROM prepared_reviews WHERE analysis_id=? ORDER BY id',
                          (meta['analysisId'],)).fetchall()
        original_vectors = {r['id']: r['vector'] for r in rows}
        require(len(rows) == len(reviews['reviews']), 'review rows missing')
        require(all(len(json.loads(r['vector'])) == 384 for r in rows), 'vectors missing or malformed')
    # A new Store opens a fresh SQLite connection, analogous to server restart.
    restarted = Store(DEMO_DATABASE)
    with (patch.object(embedder, 'encode', side_effect=AssertionError('cache should not encode')),
          patch.object(embedder, 'vote', side_effect=AssertionError('cache should not analyze'))):
        cached_ctx = context(restarted, embedder=embedder)
    require(cached_ctx['meta']['reviewAnalysis']['cached'], 'restart did not reuse database cache')
    with restarted.connection() as db:
        persisted = {r['id']: r['vector'] for r in db.execute(
            'SELECT id,vector FROM prepared_reviews WHERE analysis_id=? ORDER BY id', (meta['analysisId'],))}
    require(original_vectors == persisted, 'cache changed saved vectors')

    # Use the actual application API/security/save paths with demo sessions only.
    with patch.dict(os.environ, {'SSU_DATABASE_PATH': str(DEMO_DATABASE), 'SSU_ENABLE_USAINT': '0',
                                'SSU_SYNTHETIC_REVIEW_DEMO': '1', 'SSU_FRONTEND_VARIANT': 'desktop'}):
        from fastapi.testclient import TestClient
        from backend.app.main import app, database, JourneyRequest
        from backend.app.academic import LoginGate
        database.cache_clear()
        answers = []
        with patch('backend.app.main.journey_gate', LoginGate(limit=100)), TestClient(app) as client:
            require(client.post('/api/auth/demo', json={}).status_code == 200, 'demo login failed')
            me = client.get('/api/auth/me').json()
            headers = {'X-SSU-CSRF': me['csrf']}
            bootstrap = client.get('/api/journey/bootstrap').json()
            require(bootstrap['analyzer'] == 'sbert-hybrid', 'web did not select stored analysis')
            require(client.post('/api/journey/recommend', json={**scenarios()[0]['request'], 'analyzer': 'rules'}).status_code == 422,
                    'wrong analyzer silently accepted')
            for case in scenarios():
                response = client.post('/api/journey/recommend', json=case['request'])
                require(response.status_code == 200, 'recommendation API failed: ' + case['name'])
                answer = response.json()
                require(answer['meta']['sample'] and not answer['meta']['academicConnected'], 'fake school success')
                require(answer['meta']['analysisId'] == meta['analysisId'], 'wrong saved analysis')
                require(answer['plans'], 'missing plan: ' + case['name'])
                first = answer['plans'][0]
                if case['expectedSection']:
                    require(case['expectedSection'] in [s['id'] for s in first['sections']], 'wrong winner: ' + case['name'])
                required = set(case['request']['courseIds'])
                for plan in answer['plans']:
                    require(required.issubset(s['courseId'] for s in plan['sections']), 'selected course lost')
                    require(plan['credits'] <= case['request']['goalCredits'], 'credits exceeded')
                    meetings = [m for s in plan['sections'] for m in s['meetings']]
                    require(not any(a['day'] == b['day'] and a['start'] < b['end'] and b['start'] < a['end']
                                    for i, a in enumerate(meetings) for b in meetings[i+1:]), 'time collision')
                require(all(r['text'] not in response.text for r in reviews['reviews']), 'raw review leaked in recommendation')
                if case['name'] in ('항목 근거 없음', '상반된 평가 보류'):
                    require(first['metrics']['observedFit'] is None, 'missing evidence became fit')
                    require(answer['meta']['priorityApplied'] == 'balanced', 'unsupported taste success')
                if case['name'] == '교양 추가':
                    require(first['credits'] == 8 and first['addedCourseIds'] == ['synthetic-art'], 'general not added')
                if case['name'] == '공강 우선 절충':
                    require(any('과제' in text for text in first['summary']['compromises']), 'tradeoff not explained')
                answers.append({'scenario': case['name'], 'passed': True, 'firstPlan': first['id'],
                                'summary': first['summary'], 'request': case['request'], 'result': answer})
            # Cache-backed save, idempotent replay and conditions restore through public APIs.
            first = answers[0]
            payload = {'requestId': 'a'*32, 'request': first['request'], 'planId': first['firstPlan'],
                       'name': '가상 강의평 통합 검증', 'dataVersion': bootstrap['dataVersion'],
                       'analysisId': meta['analysisId'], 'policyVersion': None}
            saved = client.post('/api/journey/plans', headers=headers, json=payload)
            require(saved.status_code == 200, 'plan persistence failed')
            again = client.post('/api/journey/plans', headers=headers, json=payload)
            require(again.status_code == 200 and saved.json()['id'] == again.json()['id'], 'idempotent save failed')
            conditions = {'request': JourneyRequest.model_validate(first['request']).model_dump(), 'dataVersion': bootstrap['dataVersion']}
            require(client.put('/api/journey/preferences', headers=headers, json=conditions).status_code == 200, 'conditions save failed')
            require(client.get('/api/journey/preferences').json()['value'] == conditions, 'conditions restore failed')
            require(client.get('/api/journey/plans').json()['items'], 'saved plan missing')
            require(all(r['text'] not in client.get('/api/journey/plans').text for r in reviews['reviews']), 'raw review in plan API')
            client.cookies.clear()
            client.post('/api/auth/demo', json={})
            require(client.get('/api/journey/plans').json()['items'] == [], 'cross-user saved plan leak')
            require(client.get('/api/journey/preferences').json()['value'] is None, 'cross-user conditions leak')
        database.cache_clear()
    report = {'ok': True, 'source': 'synthetic', 'realReviewAccuracyMeasured': False,
              'model': meta['model'], 'vectorDimension': meta['vectorDimension'],
              'reviewCount': meta['reviewCount'], 'embeddingEvidenceCount': meta['embeddingEvidenceCount'],
              'databaseRestartCacheVerified': True, 'database': str(DEMO_DATABASE),
              'checks': len(answers), 'scenarios': answers, 'elapsedSeconds': round(perf_counter()-started, 3)}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true', help='Start isolated existing desktop screens on port 8768')
    args = parser.parse_args()
    try:
        report = check()
        report_path = ROOT / 'artifacts/synthetic-review-report.json'
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        summary = {k: v for k, v in report.items() if k != 'scenarios'}
        summary['report'] = str(report_path)
        summary['scenarios'] = [{k: item[k] for k in ('scenario', 'passed', 'firstPlan')} for item in report['scenarios']]
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        if args.serve:
            os.environ.update(SSU_DATABASE_PATH=str(DEMO_DATABASE), SSU_ENABLE_USAINT='0',
                              SSU_SYNTHETIC_REVIEW_DEMO='1', SSU_FRONTEND_VARIANT='desktop')
            import uvicorn
            print('가상 강의평 예제: http://127.0.0.1:8768/login.html → 예제로 살펴보기', flush=True)
            uvicorn.run('backend.app.main:app', host='127.0.0.1', port=8768)
        return 0
    except Exception:
        print(json.dumps({'ok': False, 'message': '가상 강의평 통합 검증 실패. 실제 모델·별도 DB·시나리오 검사를 확인하세요.'}, ensure_ascii=False))
        raise


if __name__ == '__main__':
    raise SystemExit(main())
