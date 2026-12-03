"""Explicit required general vs automatic electives: authored data, no school calls."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.engine import RecommendationError
from backend.app.journey import recommend_journey
from backend.app.main import app, JourneyRequest
from backend.app.school_catalog import SchoolStore
from backend.app.storage import Store, COOKIE
from tests.test_journey_candidates import course, request
from tests.test_school_catalog import fixture, SNAPSHOT


class GeneralSeparationTests(unittest.TestCase):
    def catalog(self):
        major = course('required')
        required = course('sw', day=1)
        required.update(category='교양필수', requiredGroup='SW와AI')
        optional = course('optional', day=2)
        unknown = course('unknown', day=3)
        unknown['category'] = '교양'
        return [major, required, optional, unknown]

    def test_both_solvers_exclude_required_and_unclassified_even_with_legacy_priority(self):
        catalog = self.catalog()
        before = deepcopy(catalog)
        for solver in ('legacy', 'ortools'):
            for priority in ('any', '교양필수', '교양선택'):
                req = request(9)
                req['general'].update(priorityCategory=priority, keywords='sw')
                answer = recommend_journey(req, catalog, 18, solver=solver,
                    graduation_areas=[{'name':'교양필수','remainingCredits':3,'courseIds':['sw']}])
                self.assertEqual(answer['meta']['autoGeneralCategory'], '교양선택')
                self.assertTrue(all(p['addedCourseIds'] == ['optional'] and p['credits'] == 6 for p in answer['plans']))
                self.assertFalse(answer['meta']['goalMatched'])
        self.assertEqual(catalog, before)

    def test_explicit_required_is_preserved_and_saved_witness_cannot_inject_it(self):
        catalog = self.catalog()
        req = request(9)
        old_auto_id = '|'.join(sorted([catalog[0]['sections'][0]['id'], catalog[1]['sections'][0]['id']]))
        with self.assertRaises(RecommendationError):
            recommend_journey(req, catalog, 18, validated_plan_id=old_auto_id)
        req['courseIds'].append('sw')
        result = recommend_journey(req, catalog, 18)
        plan = result['plans'][0]
        self.assertEqual(plan['credits'], 9)
        self.assertEqual(plan['addedCourseIds'], ['optional'])
        self.assertIn('sw', [s['courseId'] for s in plan['sections']])
        saved = recommend_journey(req, catalog, 18, validated_plan_id=plan['id'])['plans'][0]
        self.assertEqual(saved['id'], plan['id'])

    def test_evidence_auto_access_does_not_include_unselected_required(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'evidence.sqlite3')
            req = JourneyRequest.model_validate(request(6)).model_dump()
            ctx = {'catalog':self.catalog(), 'creditLimit':18,
                   'meta':{'dataVersion':'test', 'syntheticReviewDemo':True}}
            with (patch('backend.app.main.store', return_value=store),
                  patch('backend.app.main.journey_context', return_value=ctx),
                  patch('backend.app.main.evidence_gate', LoginGate(100)),
                  patch('backend.app.main.get_embedder', side_effect=AssertionError('not needed')),
                  TestClient(app) as client):
                client.post('/api/auth/demo', json={})
                headers = {'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
                body = {'request':req,'sectionId':'sw-A','dataVersion':'test','reviewVersion':None}
                self.assertEqual(client.post('/api/journey/evidence', json=body, headers=headers).status_code, 404)
                body['request']['courseIds'].append('sw')
                response = client.post('/api/journey/evidence', json=body, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['status'], 'unavailable')


class RequiredSchoolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name)/'school.sqlite3')
        self.token, _ = self.store.create_session('usaint', SNAPSHOT)
        self.current = self.store.session(self.token)
        self.school = SchoolStore(self.store)
        self.options = {'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],
            'optional':['문화 예술'], 'required':['[SW와AI]가상 교필'], 'year':2026,'semester':'2'}
        with patch('backend.app.school_catalog.fetch_options', return_value=self.options), patch(
                'backend.app.school_catalog.fetch_scope', return_value=fixture()):
            self.school.load(self.current, 2026, '2', 'major', None)

    def required_scope(self):
        value = fixture()
        value['items'] = value['items'][2:]
        value['items'][0].update(id='fictional-sw-01', code='7777000101', name='가상 SW 교필', category='교필')
        value['meta'].update(scope='required', option=self.options['required'][0])
        return value

    def test_explicit_native_group_is_cached_and_survives_optional_refresh(self):
        with patch.object(self.school, 'options', return_value=self.options), patch(
                'backend.app.school_catalog.fetch_scope', return_value=self.required_scope()) as fetch:
            self.school.prepare_required(self.current, self.options['required'][0])
            self.school.prepare_required(self.current, self.options['required'][0])
            fetch.assert_called_once()
        ctx = self.school.planning_context(self.current)
        required = next(c for c in ctx['catalog'] if c['category'] == '교양필수')
        major = next(c for c in ctx['catalog'] if c['category'].startswith('전공'))
        self.assertTrue(required['eligible'])
        self.assertEqual(required['requiredGroup'], 'SW와AI')
        elective = fixture()
        elective['items'] = elective['items'][2:]
        elective['meta'].update(scope='optional', option='문화 예술')
        with patch.object(self.school, 'options', return_value=self.options), patch(
                'backend.app.school_catalog.fetch_scope', return_value=elective) as fetch:
            self.school.prepare_general(self.current, '영화', course_ids=[major['id'], required['id']], goal_credits=8)
            self.assertEqual(fetch.call_args.args[1], 'optional')
        after = next(c for c in self.school.planning_context(self.current)['catalog'] if c['id'] == required['id'])
        self.assertEqual(after, required)

    def test_unknown_or_failed_required_group_leaves_previous_catalog_untouched(self):
        before = self.school.candidates(self.current)
        with patch.object(self.school, 'options', return_value=self.options), patch(
                'backend.app.school_catalog.fetch_scope') as fetch:
            with self.assertRaises(ValueError): self.school.prepare_required(self.current, 'not a category')
            fetch.assert_not_called()
        with patch.object(self.school, 'options', return_value=self.options), patch(
                'backend.app.school_catalog.fetch_scope', side_effect=ValueError('private native details')):
            with self.assertRaises(ValueError): self.school.prepare_required(self.current, self.options['required'][0])
        self.assertEqual(before, self.school.candidates(self.current))

    def test_required_api_auth_csrf_and_errors_are_sanitized(self):
        with (patch('backend.app.main.store', return_value=self.store),
              patch('backend.app.main.school_gate', LoginGate(100)),
              patch('backend.app.school_catalog.fetch_scope', return_value=self.required_scope()),
              TestClient(app) as client):
            body = {'option':self.options['required'][0]}
            self.assertEqual(client.post('/api/journey/prepare-required', json=body).status_code, 401)
            client.cookies.set(COOKIE, self.token)
            self.assertEqual(client.post('/api/journey/prepare-required', json=body).status_code, 403)
            headers = {'X-SSU-CSRF':client.get('/api/auth/me').json()['csrf']}
            self.assertEqual(client.post('/api/journey/prepare-required', json=body, headers=headers).status_code, 200)
            with patch('backend.app.school_catalog.SchoolStore.prepare_required', side_effect=ValueError('private native details')):
                response = client.post('/api/journey/prepare-required', json=body, headers=headers)
                self.assertEqual(response.status_code, 503)
                self.assertNotIn('private native details', response.text)
            response = client.post('/api/journey/prepare-required', json=body, headers={**headers,'Origin':'https://evil.invalid'})
            self.assertEqual(response.status_code, 403)
