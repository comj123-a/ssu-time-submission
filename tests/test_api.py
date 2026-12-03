"""Real SQLite/FastAPI integration tests; school and model calls are explicit mocks."""
from copy import deepcopy
import json
import os
import sqlite3
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app, database
from backend.app.storage import Store, COOKIE
from backend.app.sample_data import SNAPSHOT
from backend.app.academic import AcademicUnavailable, LoginGate
from backend.app.review_embeddings import VectorCache


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / "test.sqlite3")
        self.env = patch.dict(os.environ, {"SSU_DATABASE_PATH": self.db, "SSU_ENABLE_USAINT": "0"})
        self.env.start()
        self.client = TestClient(app)
        self.other = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.other.close()
        database.cache_clear()
        self.env.stop()
        self.temp.cleanup()

    def login(self, client=None):
        client = client or self.client
        self.assertEqual(client.post("/api/auth/demo", json={}).status_code, 200)
        data = client.get("/api/auth/me").json()
        self.assertTrue(data["authenticated"])
        return {"X-SSU-CSRF": data["csrf"]}

    def request(self):
        return {"courseIds": ["data-structures"], "preferences": {"targets": {"assignment": {"value": .1, "weight": 3}}}, "dataSource": "sample-reviews"}

    def test_pages_and_database_catalog(self):
        pages = ("/", "/login.html", "/academic.html", "/saved.html", "/system.html", "/reviews.html") if os.environ.get("SSU_FRONTEND_VARIANT") == "legacy" else ("/", "/login.html", "/courses.html", "/basics.html", "/needs.html", "/general.html", "/results.html")
        for path in pages:
            self.assertEqual(self.client.get(path).status_code, 200)
        health = self.client.get("/api/health").json()
        self.assertEqual(health["storage"]["engine"], "sqlite")
        self.assertEqual(health["storage"]["courses"], 7)
        self.assertFalse(health["academicConnected"])

    def test_storage_failure_is_redacted_not_a_fake_save(self):
        headers = self.login()
        result = self.client.post('/api/recommend', json=self.request()).json()
        error = sqlite3.OperationalError('PRIVATE_DATABASE_ERROR sql input PRIVATE_USER_TEXT')
        with patch('backend.app.main.Store.save_plan', side_effect=error):
            response = self.client.post('/api/plans', json={'request': self.request(),
                'planId': result['plans'][0]['id'], 'name': '가상 시간표'}, headers=headers)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['detail']['code'], 'storage_unavailable')
        self.assertNotIn('PRIVATE_DATABASE_ERROR', response.text)
        self.assertNotIn('PRIVATE_USER_TEXT', response.text)
        self.assertEqual(self.client.get('/api/plans').json()['items'], [])

    def test_storage_busy_has_explicit_retry_without_disclosing_sql(self):
        self.login()
        error = sqlite3.OperationalError('PRIVATE_BUSY_SQL')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch('backend.app.main.Store.plans', side_effect=error):
            response = self.client.get('/api/plans')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['Retry-After'], '1')
        self.assertEqual(response.json()['detail']['code'], 'storage_busy')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertNotIn('PRIVATE_BUSY_SQL', response.text)
        self.assertEqual(self.client.get('/api/plans').status_code, 200)

    def test_invalid_model_manifest_does_not_break_rule_api(self):
        model=Path(self.temp.name)/'fake-model';model.mkdir()
        (model/'model-fingerprint.json').write_text('{broken',encoding='utf-8')
        with patch.dict(os.environ,{'SSU_EMBEDDING_MODEL_PATH':str(model)}):
            health=self.client.get('/api/health');self.assertEqual(health.status_code,200)
            self.assertFalse(health.json()['embeddingSetup']['ready'])
            self.assertEqual(health.json()['embeddingSetup']['manifestStatus'],'invalid')
            self.assertEqual(self.client.get('/api/bootstrap').status_code,200)
            body=self.request();body['dataSource']='sample-values'
            self.assertEqual(self.client.post('/api/recommend',json=body).status_code,200)

    def test_school_login_attempt_limit_has_no_fake_session(self):
        with patch('backend.app.main.login_gate',LoginGate(limit=1)),patch('backend.app.main.fetch_academic',side_effect=AcademicUnavailable('조회 실패')) as fetch:
            body={'studentId':'12345678','password':'fake-limiter-password'}
            self.assertEqual(self.client.post('/api/auth/usaint',json=body).status_code,503)
            limited=self.client.post('/api/auth/usaint',json=body)
            self.assertEqual(limited.status_code,429)
            self.assertEqual(limited.headers['retry-after'],'300')
            self.assertNotIn(body['password'],limited.text)
            self.assertFalse(self.client.get('/api/auth/me').json()['authenticated'])
            self.assertEqual(fetch.call_count,1)

    def test_logout_retains_records_but_new_session_cannot_recover_them(self):
        headers=self.login();old_id=self.client.get('/api/auth/me').json()['user']['id']
        self.assertEqual(self.client.put('/api/preferences',json=self.request(),headers=headers).status_code,200)
        self.assertEqual(self.client.post('/api/auth/logout',json={},headers=headers).status_code,200)
        self.assertIsNotNone(Store(self.db).preferences(old_id))
        self.login();new_id=self.client.get('/api/auth/me').json()['user']['id']
        self.assertNotEqual(old_id,new_id)
        self.assertIsNone(self.client.get('/api/preferences').json()['value'])

    def test_cookie_security_reuse_and_db_only_hash(self):
        response = self.client.post("/api/auth/demo", json={})
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("SameSite=strict", response.headers["set-cookie"])
        token = self.client.cookies.get(COOKIE)
        first = self.client.get("/api/auth/me").json()["user"]["id"]
        self.assertTrue(self.client.post("/api/auth/demo", json={}).json()["reused"])
        self.assertEqual(first, self.client.get("/api/auth/me").json()["user"]["id"])
        with Store(self.db).connection() as db:
            self.assertNotEqual(token, db.execute("SELECT token_hash FROM sessions").fetchone()[0])

    def test_csrf_origin_host_and_content_type(self):
        headers = self.login()
        self.assertEqual(self.client.post("/api/auth/logout", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/logout", json={}, headers={**headers, "Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/demo", json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.client.get("/api/health", headers={"Host": "evil.example"}).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/demo", content="{}").status_code, 415)
        self.assertEqual(self.client.post("/api/auth/demo", json={}, headers={"Content-Length": "300001"}).status_code, 413)

    def test_logout_invalidates_session(self):
        headers = self.login()
        token = self.client.cookies.get(COOKIE)
        self.assertEqual(self.client.post("/api/auth/logout", json={}, headers=headers).status_code, 200)
        self.client.cookies.set(COOKIE, token)
        self.assertFalse(self.client.get("/api/auth/me").json()["authenticated"])

    def test_private_deletion_and_logout_clear_transient_vector_cache(self):
        for action in ('logout', 'account', 'batch'):
            headers = self.login()
            cache = VectorCache()
            cache.get('PRIVATE_FAKE_CACHED_TEXT', lambda rows: [[1., 0.]])
            fake = SimpleNamespace(vector_cache=cache)
            with patch('backend.app.review_embeddings._instance', fake):
                if action == 'logout':
                    response = self.client.post('/api/auth/logout', json={}, headers=headers)
                elif action == 'account':
                    response = self.client.request('DELETE', '/api/account', json={}, headers=headers)
                else:
                    body = {'dataSource':'provided-reviews', 'rightsConfirmed':True, 'storageConsent':True,
                        'reviews':[{'id':'fake','sectionId':'ds-A','text':'과제가 적어요.'}]}
                    saved = self.client.post('/api/review-batches', json=body, headers=headers)
                    identifier = saved.json()['meta']['batchId']
                    self.assertEqual(self.client.request('DELETE', '/api/review-batches/'+'f'*32, json={}, headers=headers).status_code, 404)
                    self.assertEqual(len(cache.entries), 1)
                    response = self.client.request('DELETE', f'/api/review-batches/{identifier}', json={}, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(cache.entries), 0)

    def test_expired_session(self):
        self.login()
        with Store(self.db).connection() as db:
            db.execute("UPDATE sessions SET expires=0")
        self.assertEqual(self.client.get("/api/plans").status_code, 401)

    def test_private_endpoints_require_session(self):
        for path in ("/api/academic", "/api/preferences", "/api/plans", "/api/review-batches"):
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_sample_analysis_cache_persists_across_store_restart(self):
        body = {"dataSource": "sample-reviews"}
        first = self.client.post("/api/reviews/analyze", json=body).json()
        self.assertFalse(first["meta"]["cached"])
        database.cache_clear()
        second = self.client.post("/api/reviews/analyze", json=body).json()
        self.assertTrue(second["meta"]["cached"])
        self.assertEqual(first["meta"]["batchId"], second["meta"]["batchId"])
        self.assertEqual(Store(self.db).stats()["reviews"], 30)

    def test_provided_review_is_not_persisted_without_storage_consent(self):
        body = {"dataSource": "provided-reviews", "rightsConfirmed": True,
                "reviews": [{"id": "private", "sectionId": "ds-A", "text": "과제가 적어요. PRIVATE_UNSTORED"}]}
        self.assertEqual(self.client.post("/api/reviews/analyze", json=body).status_code, 200)
        self.assertEqual(Store(self.db).stats()["reviews"], 0)
        headers = self.login()
        self.assertEqual(self.client.post("/api/review-batches", json=body, headers=headers).status_code, 422)
        self.assertEqual(Store(self.db).stats()["reviews"], 0)

    def test_invalid_review_unicode_is_redacted_schema_failure_not_crash(self):
        body = {'dataSource':'provided-reviews', 'rightsConfirmed':True,
            'reviews':[{'id':'bad','sectionId':'ds-A','text':'PRIVATE_UNICODE_MARKER\ud800'}]}
        response = self.client.post('/api/reviews/analyze', content=json.dumps(body, ensure_ascii=True), headers={'Content-Type':'application/json'})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()['detail']['code'], 'invalid_schema')
        self.assertNotIn('PRIVATE_UNICODE_MARKER', response.text)
        self.assertEqual(Store(self.db).stats()["reviews"], 0)

    def test_batch_owner_isolation_application_and_cascade_delete(self):
        headers, other_headers = self.login(), self.login(self.other)
        body = {"dataSource": "provided-reviews", "rightsConfirmed": True, "storageConsent": True,
                "reviews": [{"id": "r1", "sectionId": "ds-A", "text": "과제가 적어요."}]}
        response = self.client.post("/api/review-batches", json=body, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        identifier = response.json()["meta"]["batchId"]
        stored = {"dataSource": "stored-reviews", "batchId": identifier}
        self.assertEqual(self.client.post("/api/reviews/analyze", json=stored).status_code, 200)
        self.assertEqual(self.other.post("/api/reviews/analyze", json=stored).status_code, 404)
        self.assertEqual(self.other.get("/api/review-batches").json()["items"], [])
        self.assertEqual(self.other.request("DELETE", f"/api/review-batches/{identifier}", json={}, headers=other_headers).status_code, 404)
        recommendation = self.client.post("/api/recommend", json={**self.request(), **stored}).json()
        self.assertEqual(recommendation["plans"][0]["id"], "ds-A")
        self.assertEqual(self.client.request("DELETE", f"/api/review-batches/{identifier}", json={}, headers=headers).status_code, 200)
        self.assertEqual(Store(self.db).stats()["reviews"], 0)
        self.assertEqual(self.client.post("/api/reviews/analyze", json=stored).status_code, 404)

    def test_plan_owner_isolation_persistence_and_no_raw_review(self):
        headers, other_headers = self.login(), self.login(self.other)
        request = {**self.request(), "dataSource": "provided-reviews", "rightsConfirmed": True,
                   "reviews": [{"id": "r1", "sectionId": "ds-A", "text": "과제가 적어요. PRIVATE_PLAN_MARKER"}]}
        result = self.client.post("/api/recommend", json=request).json()
        response = self.client.post("/api/plans", json={"request": request, "planId": result["plans"][0]["id"], "name": "시간표"}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        self.assertNotIn("PRIVATE_PLAN_MARKER", json.dumps(saved, ensure_ascii=False))
        self.assertNotIn("과제가 적어요", json.dumps(saved, ensure_ascii=False))
        identifier = saved["id"]
        self.assertEqual(self.other.get("/api/plans").json()["items"], [])
        self.assertEqual(self.other.patch(f"/api/plans/{identifier}", json={"name": "hack"}, headers=other_headers).status_code, 404)
        database.cache_clear()
        self.assertEqual(len(self.client.get("/api/plans").json()["items"]), 1)
        self.assertEqual(self.client.patch(f"/api/plans/{identifier}", json={"name": "새 이름"}, headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/plans").json()["items"][0]["name"], "새 이름")
        self.assertEqual(self.client.request("DELETE", f"/api/plans/{identifier}", json={}, headers=headers).status_code, 200)

    def test_plan_cannot_be_forged_by_client(self):
        headers = self.login()
        self.assertEqual(self.client.post("/api/plans", json={"request": self.request(), "planId": "forged", "name": "fake"}, headers=headers).status_code, 409)

    def test_plan_save_replay_survives_restart_and_rejects_changed_content(self):
        headers = self.login()
        result = self.client.post('/api/recommend', json=self.request()).json()
        body = {'request': self.request(), 'planId': result['plans'][0]['id'], 'name': '가상 시간표', 'requestId': 'a' * 32}
        first = self.client.post('/api/plans', json=body, headers=headers)
        self.assertEqual(first.status_code, 200)
        database.cache_clear()
        with patch('backend.app.main.calculate', side_effect=AssertionError('Replay must not recompute')):
            second = self.client.post('/api/plans', json=body, headers=headers)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()['id'], second.json()['id'])
        self.assertTrue(second.json()['saveReplayed'])
        self.assertEqual(len(self.client.get('/api/plans').json()['items']), 1)
        conflict = self.client.post('/api/plans', json={**body, 'name': '다른 내용'}, headers=headers)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()['detail']['code'], 'save_request_conflict')

    def test_batch_replay_does_not_reanalyze_and_is_user_scoped(self):
        headers, other_headers = self.login(), self.login(self.other)
        body = {'dataSource': 'provided-reviews', 'rightsConfirmed': True, 'storageConsent': True,
                'requestId': 'b' * 32, 'reviews': [{'id': 'r1', 'sectionId': 'ds-A', 'text': '과제가 적어요.'}]}
        first = self.client.post('/api/review-batches', json=body, headers=headers)
        self.assertEqual(first.status_code, 200)
        with patch('backend.app.main.dataset', side_effect=AssertionError('Replay must not analyze')):
            second = self.client.post('/api/review-batches', json=body, headers=headers)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()['meta']['batchId'], second.json()['meta']['batchId'])
        other = self.other.post('/api/review-batches', json=body, headers=other_headers)
        self.assertEqual(other.status_code, 200)
        self.assertNotEqual(first.json()['meta']['batchId'], other.json()['meta']['batchId'])
        changed = deepcopy(body); changed['reviews'][0]['text'] = '과제가 많아요.'
        self.assertEqual(self.client.post('/api/review-batches', json=changed, headers=headers).status_code, 409)
        self.assertEqual(len(self.client.get('/api/review-batches').json()['items']), 1)

    def test_save_request_id_is_strict_and_cannot_bypass_csrf(self):
        headers = self.login()
        for identifier in ('short', 'A' * 32, 123, ['a' * 32]):
            body = {'request': self.request(), 'planId': 'ds-A', 'name': '가상', 'requestId': identifier}
            self.assertEqual(self.client.post('/api/plans', json=body, headers=headers).status_code, 422)
        self.assertEqual(self.client.post('/api/plans', json={'request': self.request(), 'planId': 'ds-A', 'name': '가상', 'requestId': 'a' * 32}).status_code, 403)
        self.assertEqual(self.client.get('/api/plans').json()['items'], [])

    def test_preferences_persistence_no_text(self):
        headers = self.login()
        self.assertEqual(self.client.put("/api/preferences", json=self.request(), headers=headers).status_code, 200)
        database.cache_clear()
        value = self.client.get("/api/preferences").json()["value"]
        self.assertEqual(value["courseIds"], ["data-structures"])
        self.assertNotIn("reviews", value)

    def test_unknown_nested_preference_fields_are_not_persisted(self):
        headers = self.login()
        for preferences in ({'password':'PRIVATE_NESTED_FIELD'},
            {'targets':{'assignment':{'value':.1, 'weight':1, 'secret':'PRIVATE_NESTED_FIELD'}}}):
            body = {**self.request(), 'dataSource':'sample-values', 'preferences':preferences}
            response = self.client.put('/api/preferences', json=body, headers=headers)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn('PRIVATE_NESTED_FIELD', response.text)
            self.assertEqual(self.client.post('/api/recommend', json=body).status_code, 422)
        self.assertIsNone(self.client.get('/api/preferences').json()['value'])
        with Store(self.db).connection() as db:
            self.assertNotIn('PRIVATE_NESTED_FIELD', '\n'.join(db.iterdump()))

    def test_strict_json_rejections_keep_security_headers_and_no_cookie(self):
        for body, status in ((b'{"x":1,"x":2}', 422), (b'['*33+b'0'+b']'*33, 422),
            (b'{"PRIVATE_JSON_MARKER":NaN}', 422), (b'{}', 200)):
            response = self.client.post('/api/auth/demo', content=body, headers={'Content-Type':'Application/JSON; charset=utf-8'})
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
            self.assertNotIn('PRIVATE_JSON_MARKER', response.text)
            if status != 200: self.assertNotIn('set-cookie', response.headers)

    def test_password_not_echoed_or_stored_and_no_fake_school_login(self):
        for body in ({"studentId": "20260001", "password": "PRIVATE_PASSWORD"},
                     {"studentId": "wrong", "password": "PRIVATE_PASSWORD"},
                     {"studentId": "20260001", "password": "PRIVATE_PASSWORD" * 30}):
            response = self.client.post("/api/auth/usaint", json=body)
            self.assertIn(response.status_code, (422, 503))
            self.assertNotIn("PRIVATE_PASSWORD", response.text)
        self.assertFalse(self.client.get("/api/auth/me").json()["authenticated"])
        with Store(self.db).connection() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn("PRIVATE_PASSWORD", dump)

    def test_real_academic_session_not_mixed_with_sample_catalog(self):
        snapshot = deepcopy(SNAPSHOT)
        snapshot.update(mode="usaint", academicConnected=True)
        with patch("backend.app.main.fetch_academic", return_value=snapshot):
            response = self.client.post("/api/auth/usaint", json={"studentId": "20260001", "password": "test-only"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.client.get("/api/academic").json()["academicConnected"])
        self.assertEqual(self.client.post("/api/recommend", json=self.request()).status_code, 409)

    def test_delete_account_cascades_private_records(self):
        headers = self.login()
        self.client.put("/api/preferences", json=self.request(), headers=headers)
        self.assertEqual(self.client.request("DELETE", "/api/account", json={}, headers=headers).status_code, 200)
        self.assertFalse(self.client.get("/api/auth/me").json()["authenticated"])
        with Store(self.db).connection() as db:
            for table in ("users", "sessions", "preferences"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
