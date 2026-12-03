"""Fresh-checkout API lifecycle: temporary fictional DB, rules + CP-SAT, no school/model."""
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check():
    from fastapi.testclient import TestClient
    from backend.app.main import app, database, JourneyRequest
    from backend.app.app_meta import BUILD_ID, PROJECT_ID
    from backend.app.journey_solver import load_cp_model
    load_cp_model()  # This smoke check must not silently exercise the fallback.
    with tempfile.TemporaryDirectory(prefix='ssutime-team-smoke-') as folder, patch.dict(os.environ, {
        'SSU_DATABASE_PATH':str(Path(folder)/'fictional.sqlite3'), 'SSU_ENABLE_USAINT':'0',
        'SSU_SYNTHETIC_REVIEW_DEMO':'0', 'SSU_FRONTEND_VARIANT':'desktop', 'SSU_JOURNEY_SOLVER':'ortools'}):
        database.cache_clear()
        try:
            with TestClient(app) as client:
                health=client.get('/api/health').json()
                assert health['project']==PROJECT_ID and health['build']==BUILD_ID
                for name in ('index','login','courses','basics','needs','general','results'):
                    response=client.get('/' if name=='index' else f'/{name}.html')
                    assert response.status_code==200 and 'journey.js' in response.text, name
                assert client.get('/').content==client.get('/login.html').content
                assert 'data-page="login"' in client.get('/').text
                assert client.get('/school-mascot.png').status_code==200
                assert client.post('/api/auth/demo',json={}).status_code==200
                me=client.get('/api/auth/me').json()
                headers={'X-SSU-CSRF':me['csrf'],'Content-Type':'application/json'}
                req={'courseIds':['data-structures','architecture','web-programming','writing'], 'goalCredits':15,
                     'preferences':{'targets':{'assignment':{'value':.15,'weight':3}}},
                     'general':{'autoAdd':True}}
                response=client.post('/api/journey/recommend',json=req)
                assert response.status_code==200, response.text
                answer=response.json()
                assert answer['meta']['solver']['engine']=='ortools-cp-sat'
                assert answer['meta']['goalMatched'] and answer['plans']
                body={'requestId':'6'*32, 'request':req, 'planId':answer['plans'][0]['id'],
                      'name':'설치 검수용 가상 시간표', 'dataVersion':answer['meta']['dataVersion']}
                response=client.post('/api/journey/plans',json=body,headers=headers)
                assert response.status_code==200, response.text
                records=client.get('/api/journey/plans').json()['items']
                assert len(records)==1 and records[0]['plan']['id']==body['planId']
                saved = records[0]
                # Retrying after a lost response must not create duplicate records.
                replay = client.post('/api/journey/plans',json=body,headers=headers)
                assert replay.status_code==200 and replay.json()['id']==saved['id']
                assert len(client.get('/api/journey/plans').json()['items'])==1
                # Stored records include safety metadata, not only API request fields.
                restored_request = {key:value for key,value in saved['payload'].items() if key in JourneyRequest.model_fields}
                restored = client.post('/api/journey/recommend',json=restored_request)
                assert restored.status_code==200, restored.text
                restored_plan = next(p for p in restored.json()['plans'] if p['id']==body['planId'])
                assert restored_plan['score']==saved['plan']['score']
                prefs = {'request':req,'dataVersion':answer['meta']['dataVersion']}
                assert client.put('/api/journey/preferences',json=prefs).status_code==403
                response=client.put('/api/journey/preferences',json=prefs,headers=headers)
                assert response.status_code==200, response.text
                assert client.get('/api/journey/preferences').json()['value']['request']['courseIds']==req['courseIds']
                with TestClient(app) as other:
                    assert other.post('/api/auth/demo',json={}).status_code==200
                    other_headers={'X-SSU-CSRF':other.get('/api/auth/me').json()['csrf'],'Content-Type':'application/json'}
                    assert other.get('/api/journey/plans').json()['items']==[]
                    assert other.get('/api/journey/preferences').json()['value'] is None
                    assert other.delete('/api/plans/'+saved['id'],headers=other_headers).status_code==404
                assert client.delete('/api/plans/'+saved['id'],headers=headers).status_code==200
                assert client.get('/api/journey/plans').json()['items']==[]
                assert client.post('/api/auth/usaint',json={'studentId':'FAKE_TEST_ONLY','password':'FAKE_TEST_ONLY'}).status_code!=200
                return {'ok':True, 'build':BUILD_ID, 'source':'temporary-synthetic-only',
                        'pages':6,'routes':7,'entry':'login','solver':'ortools-cp-sat','credits':answer['plans'][0]['credits'],
                        'saveRestoreVerified':True,'saveRetryVerified':True,'preferencesVerified':True,
                        'ownerIsolationVerified':True,'deleteVerified':True,
                        'schoolNetworkUsed':False,'modelRequired':False}
        finally:
            database.cache_clear()


if __name__=='__main__':
    print(json.dumps(check(),ensure_ascii=False,indent=2))
