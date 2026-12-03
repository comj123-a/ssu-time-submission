"""Authored integration fixture. Only explicitly isolated demo databases may use it."""
from copy import deepcopy
import json
import os
from pathlib import Path

from .data_contracts import parse_catalog, fingerprint
from .prepared_data import PreparedStore, engine_catalog
from .reviews import apply_profiles

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'data/examples/synthetic-review-demo.json'
RECORDING_FIXTURE = 'recording'
RECORDING_VECTOR_FIXTURE = 'recording-vector'
FIXTURES = {
    'baseline': FIXTURE,
    'realistic': ROOT / 'data/examples/realistic-review-demo.json',
    RECORDING_FIXTURE: ROOT / 'data/examples/recording-review-demo.json',
    RECORDING_VECTOR_FIXTURE: ROOT / 'data/examples/recording-review-demo.json',
}
DEMO_DATABASE = ROOT / 'artifacts/synthetic-review-demo.sqlite3'


def validate_database(path):
    """Refuse the personal database (including symlink aliases) before any fixture writes."""
    resolved = Path(path).resolve()
    if (not resolved.is_relative_to((ROOT / 'artifacts').resolve())
            or not resolved.name.startswith('synthetic-review-')
            or resolved.suffix != '.sqlite3'):
        raise ValueError('synthetic demo requires an isolated artifacts database')
    return resolved


def documents(fixture_name='baseline'):
    if fixture_name not in FIXTURES:
        raise ValueError('unsupported synthetic fixture')
    fixture = json.loads(FIXTURES[fixture_name].read_text(encoding='utf-8'))
    if fixture['schemaVersion'] != 'ssu-synthetic-review-demo-v1':
        raise ValueError('unsupported synthetic fixture')
    provenance = {'kind': 'synthetic', 'rightsConfirmed': True,
                  'capturedAt': '2026-10-13T09:00:00+09:00', 'label': fixture['notice']}
    courses = []
    for row in fixture['courses']:
        course = {k: deepcopy(v) for k, v in row.items() if k != 'sections'}
        course['sections'] = [
            {'id': s['id'], 'division': s['id'].rsplit('-', 1)[-1], 'professors': [s['professor']],
             'delivery': 'scheduled', 'meetings': [{k: s[k] for k in ('day', 'start', 'end')}],
             'eligibility': {'status': 'eligible', 'reason': '가상 시나리오 설정', 'source': 'synthetic-fixture'}}
            for s in row['sections']]
        courses.append(course)
    catalog = parse_catalog(json.dumps({'schemaVersion': 'ssu-catalog-v1', 'term': fixture['term'],
                                       'provenance': provenance, 'courses': courses}))
    identities = {s.id: c for c in catalog.courses for s in c.sections}
    professors = {s.id: list(s.professors) for c in catalog.courses for s in c.sections}
    reviews = {'schemaVersion': 'ssu-reviews-v1', 'catalogFingerprint': fingerprint(catalog),
               'provenance': provenance, 'storageConsent': True,
               'reviews': [{**r, 'courseCode': identities[r['sectionId']].code,
                            'courseName': identities[r['sectionId']].name,
                            'professors': professors[r['sectionId']], 'term': fixture['term']}
                           for r in fixture['reviews']]}
    return catalog, reviews


def context(store, *, embedder=None, fixture_name=None):
    validate_database(store.path)
    with store.connection() as db:
        if db.execute("SELECT 1 FROM users WHERE mode='usaint' LIMIT 1").fetchone():
            raise ValueError('never use school identities in a synthetic demo database')
    prepared = PreparedStore(store)
    with store.connection() as db:
        if db.execute("SELECT 1 FROM prepared_catalogs WHERE source!='synthetic' LIMIT 1").fetchone():
            raise ValueError('never mix real and synthetic preparation databases')
    fixture_name = fixture_name or os.environ.get('SSU_SYNTHETIC_REVIEW_FIXTURE', 'baseline')
    recording = fixture_name in (RECORDING_FIXTURE, RECORDING_VECTOR_FIXTURE)
    analyzer = 'rules' if fixture_name == RECORDING_FIXTURE else 'sbert-hybrid'
    catalog, reviews = documents(fixture_name)
    imported = prepared.import_catalog(catalog.model_dump_json())
    meta = prepared.import_reviews(json.dumps(reviews), analyzer=analyzer, embedder=embedder)
    analysis = prepared.analysis(meta['analysisId'], imported['catalogFingerprint'])
    return {'catalog': apply_profiles(engine_catalog(catalog), analysis), 'creditLimit': 20 if recording else 18,
            'analyzer': analyzer, 'graduationAreas': [],
            'meta': {'dataVersion': imported['catalogFingerprint'], 'sample': True,
                     'syntheticReviewDemo': True, 'academicConnected': False, 'catalogConnected': False,
                     'syntheticFixture': fixture_name,
                     'sourceVerified': False, 'eligibilityVerifiedBySchool': False,
                     'analysisId': meta['analysisId'], 'policyVersion': None,
                     'featureSource': f'review-{analyzer}', 'embeddingsConnected': meta['embeddingsConnected'],
                     'reviewAnalysis': meta,
                     'warning': '직접 작성한 가상 과목·강의평입니다. 실제 학교 추천·정확도 검증이 아닙니다.'}}


def scenarios():
    """Expected behaviors are independent assertions, never injected feature scores."""
    base = {'courseIds': ['synthetic-fixed', 'synthetic-web'], 'goalCredits': 6,
            'analyzer': 'sbert-hybrid', 'general': {'autoAdd': False},
            'preferences': {'priority': 'taste', 'timeMode': 'any',
                            'targets': {'assignment': {'value': .1, 'weight': 3}}}}
    outputs = []
    def add(name, expected=None, **prefs):
        request = deepcopy(base)
        request['preferences'].update(prefs)
        outputs.append({'name': name, 'request': request, 'expectedSection': expected})
        return request
    add('과제 적음', 'synthetic-web-A')
    add('과제 많음', 'synthetic-web-B', targets={'assignment': {'value': .9, 'weight': 3}})
    add('시험 부담 적음', 'synthetic-web-B', targets={'exam': {'value': .1, 'weight': 3}})
    add('팀플 없음', 'synthetic-web-A', targets={'teamwork': {'value': .1, 'weight': 3}})
    add('팀플 많음', 'synthetic-web-B', targets={'teamwork': {'value': .9, 'weight': 3}})
    compact = add('공강 우선 절충', 'synthetic-web-B', priority='lifestyle')
    compact['distribution'] = 'compact'
    add('필수 공강', 'synthetic-web-B', hardFreeDays=[1, 2, 3])
    request = add('시간 충돌 회피')
    request['courseIds'] = ['synthetic-collision', 'synthetic-web']
    request = add('교양 추가', 'synthetic-web-A')
    request.update(goalCredits=8, general={'autoAdd': True, 'keywords': '예술 디자인'})
    request = add('상반된 평가 보류', 'synthetic-web-C')
    request.update(courseIds=['synthetic-web'], goalCredits=3, pins={'synthetic-web': 'synthetic-web-C'})
    request = add('항목 근거 없음', 'synthetic-web-D')
    request.update(courseIds=['synthetic-web'], goalCredits=3, pins={'synthetic-web': 'synthetic-web-D'})
    add('상관없음', targets={'assignment': {'value': None, 'weight': 3}})
    request = add('의미 분석 문장으로 과제 많음', 'synthetic-semantic-E',
                  targets={'assignment': {'value': .9, 'weight': 3}})
    request.update(courseIds=['synthetic-semantic'], goalCredits=3)
    request = add('의미 분석 문장과 과제 적음 비교', 'synthetic-semantic-L')
    request.update(courseIds=['synthetic-semantic'], goalCredits=3)
    return outputs
