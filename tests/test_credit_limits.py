"""Fabricated summaries/registrations only; no school access or real grades."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from backend.app.academic import normalize_snapshot, LoginGate
from backend.app.academic_planning import AcademicPlanningStore
from backend.app.credit_limits import calculated_limit, registration_totals, SUPPORTED_TERM
from backend.app.main import app
from backend.app.school_catalog import SchoolStore
from backend.app.storage import Store, COOKIE
from backend.app.usaint_python import fetch_snapshot
from tests.test_usaint_python import fake_api
from tests.test_school_catalog import SNAPSHOT, fixture

TERM = deepcopy(SUPPORTED_TERM)
NOW = datetime(2026, 10, 15, 4, tzinfo=timezone.utc)


def profile(gpa=4.0, registered=16.0, *, captured=None):
    return {**deepcopy(SNAPSHOT), 'grade': 2, 'term': 4,
        'sourceStatus': {'profile': 'fresh'}, 'maxCredits': None,
        'creditHistory': {'status': 'fresh', 'targetTerm': TERM,
            'capturedAt': (captured or NOW).isoformat(), 'isTransferStudent': False,
            'semesters': [{'year': 2026, 'semester': '1', 'gpa': gpa,
                'registeredCredits': registered, 'excludedCredits': .5,
                'academicProbation': False, 'flunked': False}]}}


def lecture(code='fake-a', name='가상 과목', credits='3/3', category='전선'):
    return NS(code=code, name=name, category=category, time_points=credits,
        professor='DO_NOT_PERSIST', schedule_room='DO_NOT_PERSIST', remark='DO_NOT_PERSIST')


class CreditRuleTests(unittest.TestCase):
    def cap(self, p):
        return calculated_limit(p, TERM, clock=NOW)

    def test_honors_and_carry_add_to_25_without_earned_credit_guessing(self):
        cases = [(4., 16., 25, 3), (3.99, 16., 22, 3), (4., 19., 22, 0),
            (3., 19., 19, 0), (4.5, 10., 25, 3), (3., 18., 20, 1), (4., 22., 22, 0)]
        for gpa, registered, cap, carry in cases:
            with self.subTest(gpa=gpa, registered=registered):
                result = self.cap(profile(gpa, registered))
                self.assertEqual(result['cap'], cap)
                self.assertEqual(result['carryCredits'], carry)
                self.assertFalse(result['confirmed'])
                self.assertIsNone(result['schoolLimit'])
                self.assertNotIn('gpa', json.dumps(result))

    def test_first_year_annual_budget_no_honors_or_carry(self):
        for registered, expected in ((22., 16), (19., 19), (18., 20), (16., 22)):
            p=profile(4.5,registered);p.update(grade=1,term=2)
            result=self.cap(p)
            self.assertEqual(result['cap'],expected)
            self.assertEqual(result['honorsCredits'],0);self.assertEqual(result['carryCredits'],0)

    def test_fractional_cap_is_conservative_with_explicit_reason(self):
        result=self.cap(profile(3.,17.5))
        self.assertEqual(result['calculatedLimit'],20.5);self.assertEqual(result['cap'],20)
        self.assertTrue(any('내림' in r for r in result['reasons']))

    def test_missing_ambiguous_stale_exception_history_never_grants_bonus(self):
        for mutation in ('missing','stale','future','naive','profile','term','transfer','transfer-unknown',
                'grade','bool-grade','odd-semester','excess','gap','duplicate','probation','flunked','low',
                'nan','bad-credits','missing-exclusion'):
            p=profile();h=p['creditHistory'];s=h['semesters'][0]
            if mutation=='missing':p.pop('creditHistory')
            if mutation=='stale':h['capturedAt']=(NOW-timedelta(days=1)).isoformat()
            if mutation=='future':h['capturedAt']=(NOW+timedelta(minutes=6)).isoformat()
            if mutation=='naive':h['capturedAt']='2026-10-15T04:00:00'
            if mutation=='profile':p['sourceStatus']['profile']='unknown'
            if mutation=='term':h['targetTerm']={'year':2027,'semester':'1'}
            if mutation=='transfer':h['isTransferStudent']=True
            if mutation=='transfer-unknown':h.pop('isTransferStudent')
            if mutation=='grade':p['grade']=5
            if mutation=='bool-grade':p['grade']=True
            if mutation=='odd-semester':p['term']=3
            if mutation=='excess':p['term']=10
            if mutation=='gap':s['year']=2025
            if mutation=='duplicate':h['semesters'].append(deepcopy(s))
            if mutation=='probation':s['academicProbation']=True
            if mutation=='flunked':s['flunked']=True
            if mutation=='low':s['gpa']=1.49
            if mutation=='nan':s['gpa']=float('nan')
            if mutation=='bad-credits':s['registeredCredits']=True
            if mutation=='missing-exclusion':s.pop('excludedCredits')
            with self.subTest(mutation=mutation):self.assertIsNone(self.cap(p))
        self.assertIsNone(calculated_limit(profile(),{'year':2027,'semester':'1'},clock=NOW))

    def test_registration_aggregates_final_not_earned_and_excludes_exact_labels(self):
        rows=[lecture(),lecture('b','채플(1)','1/0.5','채플'),
            lecture('c','사회봉사실천','1/1'),lecture('d','[K-MOOC]가상','1/1'),
            lecture('e','봉사와 사회','2/2')]
        self.assertEqual(registration_totals(rows),{'registeredCredits':5.,'excludedCredits':2.5})
        self.assertNotIn('DO_NOT_PERSIST',json.dumps(registration_totals(rows)))

    def test_partial_empty_bad_duplicate_or_ambiguous_registration_rejected(self):
        for rows in ([], [lecture(),lecture()], [lecture(credits='3학점')],
                [lecture(name='사회봉사실천(별도)')], [lecture(),lecture('b',credits='??')],
                [lecture(credits='3/99')], [lecture(credits='1/0')], [lecture(name=' ')],
                [lecture(),lecture(' fake-a ')], [lecture(name='bad\x00name')]):
            with self.subTest(rows=len(rows)),self.assertRaises(ValueError):registration_totals(rows)

    def test_new_history_uses_strict_allowlist_and_old_snapshots_are_compatible(self):
        p=profile();p['creditHistory']['password']='DO_NOT_PERSIST'
        p['creditHistory']['semesters'][0]['rank']='DO_NOT_PERSIST'
        safe=normalize_snapshot({'source':'usaint','profile':p})
        self.assertNotIn('DO_NOT_PERSIST',json.dumps(safe))
        self.assertEqual(safe['creditHistory']['semesters'][0]['registeredCredits'],16.)
        old=deepcopy(SNAPSHOT);old.pop('creditHistory',None)
        self.assertEqual(normalize_snapshot({'source':'usaint','profile':old})['creditHistory']['status'],'unknown')


class CreditAdapterTests(unittest.TestCase):
    def setUp(self):
        self.api,self.builder,self.general,self.grades,self.audit,self.session=fake_api()
        self.general.is_transfer_student=False
        self.api.SemesterType=NS(ONE='one',TWO='two',SUMMER='summer')
        self.summary=NS(year=2026,semester='one',grade_points_average=4.,
            academic_probation=False,flunked=False,earned_credits=7.,semester_rank='DO_NOT_PERSIST')
        self.grades.semesters=AsyncMock(return_value=[self.summary,NS(year=2026,semester='summer')])
        self.registration=NS(lectures=AsyncMock(return_value=[lecture(credits='16/16'),lecture('b','채플','1/0.5','채플')]))
        self.api.CourseRegistrationStatusApplicationBuilder=Mock(return_value=NS(build=AsyncMock(return_value=self.registration)))

    def fetch(self):
        with patch('backend.app.usaint_python.load_api',return_value=self.api),patch(
                'backend.app.usaint_python.login_term',return_value=TERM):
            return normalize_snapshot({'source':'usaint','profile':fetch_snapshot('FAKE_STUDENT','FAKE_PASSWORD')})

    def test_reads_previous_regular_term_and_stores_aggregates_only(self):
        p=self.fetch();h=p['creditHistory']
        self.assertEqual(h['status'],'fresh');self.assertEqual(h['semesters'][0]['registeredCredits'],16.)
        self.assertEqual(h['semesters'][0]['excludedCredits'],.5)
        self.registration.lectures.assert_awaited_once_with(2026,'one')
        self.grades.semesters.assert_awaited_once_with(self.api.CourseType.BACHELOR)
        self.api.CourseGradesApplicationBuilder.assert_called_once()
        self.session.to_json.assert_not_called()
        for text in ('FAKE_PASSWORD','DO_NOT_PERSIST','PRIVATE_NATIVE_RECORD','earned_credits'):
            self.assertNotIn(text,json.dumps(p))

    def test_optional_history_failure_or_timeout_preserves_other_authenticated_data(self):
        for failure in (ValueError('PRIVATE_NATIVE_RECORD'),asyncio.TimeoutError()):
            self.registration.lectures.side_effect=failure
            p=self.fetch()
            self.assertEqual(p['creditHistory']['status'],'unknown')
            self.assertEqual(p['sourceStatus']['profile'],'fresh')
            self.assertEqual(p['sourceStatus']['graduation'],'fresh')
            self.assertNotIn('PRIVATE_NATIVE_RECORD',json.dumps(p))

    def test_missing_previous_regular_semester_does_not_substitute_summer_or_old_term(self):
        self.grades.semesters.return_value=[NS(year=2026,semester='summer'),NS(year=2025,semester='two')]
        self.assertEqual(self.fetch()['creditHistory']['status'],'unknown')
        self.registration.lectures.assert_not_awaited()

    def test_unknown_transfer_status_skips_extra_school_queries(self):
        self.general.is_transfer_student=None
        self.assertEqual(self.fetch()['creditHistory']['status'],'unknown')
        self.grades.semesters.assert_not_awaited()


class CreditStoreTests(unittest.TestCase):
    def test_school_then_manual_then_calculated_precedence_and_reset(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'test.sqlite3');token,_=store.create_session('usaint',profile(captured=datetime.now(timezone.utc)))
            current=store.session(token);settings=AcademicPlanningStore(store)
            self.assertEqual(settings.limit(current,TERM)['cap'],25)
            self.assertEqual(settings.set_limit(current,TERM,19)['kind'],'user-confirmed-school')
            self.assertEqual(settings.set_limit(current,TERM,None)['cap'],25)
            current['snapshot']['maxCredits']=22
            self.assertEqual(settings.limit(current,TERM)['kind'],'school-profile')
            self.assertEqual(settings.limit(current,TERM)['cap'],22)

    def test_api_limit_enforced_and_manual_correction_updates_policy_not_catalog(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'test.sqlite3');token,_=store.create_session('usaint',profile(captured=datetime.now(timezone.utc)))
            current=store.session(token);school=SchoolStore(store)
            options={'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],
                'optional':['문화'],'required':['필수'],'year':2026,'semester':'2'}
            with patch('backend.app.school_catalog.fetch_options',return_value=options),patch(
                    'backend.app.school_catalog.fetch_scope',return_value=fixture()):
                school.load(current,2026,'2','major',None)
            with patch('backend.app.main.store',return_value=store),patch(
                    'backend.app.main.journey_gate',LoginGate(100)),TestClient(app) as client:
                client.cookies.set(COOKIE,token)
                client.headers['X-SSU-CSRF']=client.get('/api/auth/me').json()['csrf']
                boot=client.get('/api/journey/bootstrap').json()
                before_policy=school.planning_context(current)['meta']['policyVersion']
                self.assertEqual(boot['student']['maxCredits'],25)
                self.assertEqual(boot['academicPlanning']['limit']['kind'],'calculated-school-rules')
                self.assertNotIn('creditHistory',boot);self.assertNotIn('gpa',json.dumps(boot))
                cid=boot['catalog'][0]['id']
                response=client.post('/api/journey/recommend',json={'courseIds':[cid],'goalCredits':26,'general':{'autoAdd':False}})
                self.assertEqual(response.status_code,422)
                self.assertEqual(client.post('/api/journey/academic-limit',json={'maxCredits':19,'confirmed':True}).status_code,200)
                after=client.get('/api/journey/bootstrap').json()
                self.assertEqual(after['student']['maxCredits'],19)
                self.assertEqual(boot['catalog'],after['catalog'])
                self.assertNotEqual(before_policy,school.planning_context(current)['meta']['policyVersion'])
                client.post('/api/journey/academic-limit',json={'maxCredits':None})
                self.assertEqual(client.get('/api/journey/bootstrap').json()['student']['maxCredits'],25)


if __name__=='__main__':unittest.main()
