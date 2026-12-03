"""Private, loopback-only user-provided review evaluation. No collection or school login."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def configure(path):
    from backend.app.review_pilot import validate_database
    path = validate_database(path)
    os.environ.update(SSU_DATABASE_PATH=str(path), SSU_ENABLE_USAINT='0',
        SSU_SYNTHETIC_REVIEW_DEMO='0', SSU_PRIVATE_REVIEW_PILOT='1',
        HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    return path


def verify(path):
    """Exercise actual web APIs and persistent vectors, output counts/status only."""
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from backend.app.main import app, database
    from backend.app.storage import Store
    from backend.app.review_pilot import ReviewPilotStore, SOURCE
    from backend.app.review_embeddings import get_embedder
    from backend.app.review_vectors import ReviewVectorStore
    database.cache_clear()
    try:
        with TestClient(app) as client:
            assert client.get('/').status_code == 200
            assert client.post('/api/auth/demo',json={}).status_code == 200
            me = client.get('/api/auth/me').json()
            assert me['privateReviewPilot']
            headers = {'X-SSU-CSRF':me['csrf']}
            bootstrap = client.get('/api/journey/bootstrap').json()
            assert bootstrap['privateReviewPilot'] and len(bootstrap['catalog']) == 1
            req = {'courseIds':[bootstrap['catalog'][0]['id']],'goalCredits':3,
                'analyzer':'sbert-hybrid','general':{'autoAdd':False},
                'preferences':{'targets':{'exam':{'value':.85,'weight':3},
                    'difficulty':{'value':.85,'weight':1}, 'grading':{'value':.15,'weight':1}}}}
            response = client.post('/api/journey/recommend',json=req)
            assert response.status_code == 200, 'recommendation API failed'
            answer = response.json()
            assert answer['plans'] and answer['meta']['privateReviewPilot']
            meta = answer['meta']['reviewAnalysis']
            assert meta['source'] == SOURCE and meta['rightsConfirmed'] is False
            from backend.app.review_embeddings import semantic_engine
            from backend.app.review_instruct import POLICY
            assert meta['analysisStrategy'] == (POLICY if semantic_engine()=='instruct' else 'embedding-retrieval-nli-v2')
            store = Store(path)
            with store.connection() as db:
                originals = db.execute('SELECT text FROM reviews WHERE batch_id=?',(meta['batchId'],)).fetchall()
                vectors = db.execute('SELECT dimension,vector FROM embeddings WHERE batch_id=?',(meta['batchId'],)).fetchall()
            assert len(originals) == len(vectors) == meta['reviewCount']
            assert all(r['dimension'] == 384 and len(json.loads(r['vector'])) == 384 for r in vectors)
            assert all(r['text'] not in response.text for r in originals), 'raw text in recommendation'
            section = answer['plans'][0]['sections'][0]
            response = client.post('/api/journey/evidence',headers=headers,json={
                'request':req,'sectionId':section['id'],'dataVersion':answer['meta']['dataVersion'],
                'reviewVersion':meta['fingerprint']})
            assert response.status_code == 200, 'evidence API failed'
            evidence = response.json()
            items = [item for group in evidence['groups'] for item in group['items']]
            assert evidence['status'] == 'ready' and items and not evidence['meta']['synthetic']
            assert all(item['reviewTerm'] and item['professorAttribution'] == 'user-specified-unverified' for item in items)
            assert all(any(item['quote'] in r['text'] for r in originals) for item in items)
            ctx = ReviewPilotStore(store).context(me['user'])
            analysis = store.batch(meta['batchId'],me['user']['id'])
            vector_store = ReviewVectorStore(store)
            rows = vector_store.source_rows('batch',meta['batchId'],me['user'])
            model = get_embedder()
            with patch.object(model,'encode',side_effect=AssertionError('persisted vectors should be reused')):
                _, cached, count = vector_store.ensure_index('batch',meta['batchId'],rows,analysis,model)
            assert cached
            saved = client.post('/api/journey/plans',headers=headers,json={
                'requestId':'d'*32,'request':req,'planId':answer['plans'][0]['id'],
                'name':'제공 강의평 연결 검수','dataVersion':answer['meta']['dataVersion']})
            assert saved.status_code == 200, 'save API failed'
            listing = client.get('/api/journey/plans')
            assert listing.json()['items']
            assert all(r['text'] not in listing.text for r in originals)
            assert client.post('/api/auth/usaint',json={'studentId':'20260000','password':'FAKE_ONLY'}).status_code == 403
            with TestClient(app) as other:
                other.post('/api/auth/demo',json={})
                other_user = other.get('/api/auth/me').json()['user']
                assert store.batch(meta['batchId'],other_user['id']) is None
            return {'ok':True,'databaseReopened':True,'reviewCount':meta['reviewCount'],
                'reviewVectors':len(vectors),'dimension':384,'sentenceVectors':count,
                'originalTerms':meta['originalTerms'],'features':section['features'],
                'analysisStrategy':meta['analysisStrategy'],
                'embeddingEvidenceCount':meta['embeddingEvidenceCount'],
                'nliEvidenceCount':meta['nliEvidenceCount'],
                'llmEvidenceCount':meta.get('llmEvidenceCount',0),
                'classifierModel':meta.get('classifierModel'),
                'ruleEvidenceCount':meta['ruleEvidenceCount'],
                'ruleCorrectionCount':meta['ruleCorrectionCount'],
                'ruleFallbackCount':meta['ruleFallbackCount'],
                'webRecommendationVerified':True,'webEvidenceVerified':True,
                'storedSentenceCacheReused':True,'saveVerified':True,'ownerIsolationVerified':True,
                'source':SOURCE,'rightsConfirmed':False,'sourceVerified':False,
                'academicConnected':False,'realOfferingVerified':False,
                'transcriptionVerifiedByUser':False,'personalSchoolDatabaseUsed':False}
    finally:
        database.cache_clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',required=True,type=Path)
    parser.add_argument('--database',type=Path,default=ROOT/'data/private/review-pilots/review-pilot-captured.sqlite3')
    parser.add_argument('--port',type=int,default=8771)
    parser.add_argument('--check-only',action='store_true')
    parser.add_argument('--semantic-engine',choices=('instruct','nli-legacy'),default='instruct')
    args = parser.parse_args()
    os.environ['SSU_REVIEW_SEMANTIC_ENGINE']=args.semantic_engine
    if not 1024 <= args.port <= 65535: parser.error('invalid port')
    source = args.input.resolve()
    if not source.is_relative_to((ROOT/'data/private').resolve()):
        parser.error('keep supplied review input in ignored data/private/')
    try:
        if source.stat().st_size > 300_000: raise ValueError('input too large')
        path = configure(args.database)
        from backend.app.storage import Store
        from backend.app.review_pilot import ReviewPilotStore
        result = ReviewPilotStore(Store(path)).prepare(source.read_bytes())
        result['verification'] = verify(path)
        report = path.with_suffix('.report.json')
        report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
        if not args.check_only:
            import uvicorn
            print(f'Private review pilot: http://127.0.0.1:{args.port}/ (school login disabled)',flush=True)
            uvicorn.run('backend.app.main:app',host='127.0.0.1',port=args.port)
        return 0
    except Exception:
        print('Private review pilot failed. Check the local model, explicit input and isolated DB. Raw input and internal errors are not printed.',flush=True)
        return 1


if __name__ == '__main__': raise SystemExit(main())
