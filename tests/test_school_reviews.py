"""Fictional school/review records in temporary databases. No school calls or real reviews."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.course_lookup import normalize_lectures
from backend.app.main import app, JourneyRequest
from backend.app.school_catalog import SchoolStore
from backend.app.school_reviews import SchoolReviewStore, catalog_document
from backend.app.prepared_data import PreparedStore
from backend.app.storage import Store, COOKIE
from backend.app.journey import recommend_journey

SNAPSHOT = {'mode':'usaint', 'name':'MOCK STUDENT', 'department':'가상 학과',
    'grade':2, 'maxCredits':None, 'academicConnected':True, 'completedCourses':[]}


def scope():
    rows = [NS(code=f'12345678{i:02}', name='가상 전공', division=None,
        professor=f'가상 교수 {i}', department='가상 학과', category='전선',
        time_points='3/3', schedule_room='월 09:00-10:15 (가상 강의실)',
        target='전체') for i in (1,2)]
    value = normalize_lectures(rows, 2026, '2')
    value['meta'].update(scope='major', option='가상 전공')
    return value


class FakeEmbedder:
    model_name = 'mock-model'
    model_revision = 'mock-revision'
    def vote(self, *_): return []
    def encode(self, texts): return [[.1,.2,.3] for _ in texts]


class SchoolReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name)/'test.sqlite3')
        self.token, self.owner = self.store.create_session('usaint', SNAPSHOT)
        self.current = self.store.session(self.token)
        self.school = SchoolStore(self.store)
        self.bridge = SchoolReviewStore(self.store)
        self.options = {'college':'가상 대학', 'department':'가상 학과',
            'majors':['가상 전공'], 'optional':['가상 교양'], 'required':[],
            'year':2026, 'semester':'2'}
        self.options_patch = patch('backend.app.school_catalog.fetch_options', return_value=self.options)
        self.scope_patch = patch('backend.app.school_catalog.fetch_scope', return_value=scope())
        self.options_patch.start()
        self.fetch = self.scope_patch.start()
        self.data = self.school.load(self.current, 2026, '2', 'major', None)
        self.export = self.bridge.export_catalog(self.current, rights_confirmed=True)
        self.catalog = self.export['catalog']
    def tearDown(self):
        self.scope_patch.stop(); self.options_patch.stop(); self.temp.cleanup()
    def envelope(self, *, both=True):
        course = self.catalog['courses'][0]
        return {'schemaVersion':'ssu-reviews-v1', 'catalogFingerprint':self.export['catalogFingerprint'],
            'provenance':{'kind':'authorized-provided', 'rightsConfirmed':True,
                'capturedAt':'2026-10-13T00:00:00+09:00',
                'label':'MOCK CONTRACT ONLY · NOT ACTUAL REVIEWS'},
            'storageConsent':True, 'reviews':[
                {'id':f'mock-r{i}', 'courseCode':course['code'], 'courseName':course['name'],
                    'professors':section['professors'], 'term':self.catalog['term'],
                    'sectionId':section['id'], 'text':text}
                for i, (section,text) in enumerate(zip(course['sections'],
                    ['과제가 적고 팀플은 없습니다.', '과제가 많고 팀플이 많습니다.']))
                if both or i == 0]}
    def analyze(self, **kwargs):
        return self.bridge.prepared.import_reviews(json.dumps(self.envelope(**kwargs)), embedder=FakeEmbedder())
    def connected(self, **kwargs):
        meta = self.analyze(**kwargs)
        self.bridge.bind(self.current, meta['analysisId'])
        return self.bridge.apply(self.current, self.school.planning_context(self.current)), meta
    def request(self, context, value):
        return JourneyRequest.model_validate({'courseIds':[context['catalog'][0]['id']], 'goalCredits':3,
            'general':{'autoAdd':False}, 'preferences':{'targets':{
                'assignment':{'value':value,'weight':3}}}}).model_dump()

    def test_export_preserves_ids_and_does_not_export_student_snapshot(self):
        self.assertEqual(self.catalog['courses'][0]['id'], self.data['courses'][0]['id'])
        self.assertEqual(self.catalog['courses'][0]['sections'][0]['id'],
            self.data['courses'][0]['sections'][0]['id'])
        self.assertNotIn('MOCK STUDENT', json.dumps(self.export))
        self.assertFalse(self.export['activatedForStudents'])
        again = self.bridge.export_catalog(self.current, rights_confirmed=True)
        self.assertEqual(again['catalogFingerprint'],self.export['catalogFingerprint'])
        self.assertTrue(again['cached'])
        with self.assertRaises(ValueError): self.bridge.export_catalog(self.current)
        with self.assertRaises(ValueError): catalog_document(self.data)

    def test_import_alone_does_not_activate_and_bind_keeps_school_flags_false(self):
        analysis = self.analyze()
        before = self.school.planning_context(self.current)
        self.assertIs(self.bridge.apply(self.current,before),before)
        self.bridge.bind(self.current,analysis['analysisId'])
        after = self.bridge.apply(self.current,before)
        self.assertEqual(after['meta']['analysisId'],analysis['analysisId'])
        self.assertTrue(after['meta']['planningOnly'])
        self.assertFalse(after['meta']['studentConfirmed'])
        self.assertFalse(after['meta']['sourceVerified'])
        self.assertFalse(after['meta']['eligibilityVerifiedBySchool'])
        self.assertIsNone(before['catalog'][0]['sections'][0]['features'])

    def test_preferences_change_professor_while_preserving_subject(self):
        context, _ = self.connected()
        winners = []
        for value in (.1,.9):
            result = recommend_journey(self.request(context,value),context['catalog'],context['creditLimit'])
            winners.append(result['plans'][0]['sections'][0]['professor'])
            self.assertEqual(result['plans'][0]['sections'][0]['courseId'],context['catalog'][0]['id'])
        self.assertEqual(winners,['가상 교수 1','가상 교수 2'])
        self.assertEqual(context['meta']['reviewConnection']['knownSectionCount'],2)

    def test_partial_reviews_leave_unreviewed_section_missing(self):
        context, _ = self.connected(both=False)
        first, second = context['catalog'][0]['sections']
        self.assertIsNotNone(first['features'])
        self.assertIsNone(second['features'])
        self.assertEqual(second['featureSource'],'missing')
        self.assertEqual(second['evidenceCount'],0)
        self.assertIsNone(first['features']['exam'])

    def test_same_professor_multiple_sections_require_explicit_section(self):
        value=scope()
        for r in value['items']: r['professor']='동일 가상 교수'
        self.fetch.return_value=value
        self.school.load(self.current,2026,'2','major',None)
        self.export=self.bridge.export_catalog(self.current,rights_confirmed=True)
        self.catalog=self.export['catalog']
        envelope=self.envelope()
        for r in envelope['reviews']: r.pop('sectionId')
        with self.assertRaises(ValueError):
            self.bridge.prepared.import_reviews(json.dumps(envelope),embedder=FakeEmbedder())

    def test_catalog_term_change_disables_binding_without_fuzzy_reuse(self):
        self.connected()
        with self.store.connection(write=True) as db:
            changed=deepcopy(self.data)
            changed['term']['year']=2027
            db.execute('UPDATE school_candidates SET data=? WHERE user_id=?',
                (json.dumps(changed),self.current['id']))
        context=self.bridge.apply(self.current,self.school.planning_context(self.current))
        self.assertIsNone(context['meta']['analysisId'])

    def test_rights_storage_term_professor_and_section_conflicts_rejected(self):
        for kind in ('rights','consent','term','professor','section','synthetic'):
            envelope = self.envelope()
            if kind=='rights': envelope['provenance']['rightsConfirmed']=False
            elif kind=='consent': envelope['storageConsent']=False
            elif kind=='term': envelope['reviews'][0]['term']['year']=2025
            elif kind=='professor': envelope['reviews'][0]['professors']=['다른 교수']
            elif kind=='section': envelope['reviews'][0]['sectionId']='wrong'
            else: envelope['provenance']['kind']='synthetic'
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.bridge.prepared.import_reviews(json.dumps(envelope),embedder=FakeEmbedder())

    def test_mismatched_catalog_cannot_bind(self):
        meta = self.analyze()
        changed = scope(); changed['items'][0]['credits']=2
        changed['items'][1]['credits']=2
        self.fetch.return_value = changed
        self.school.load(self.current,2026,'2','major',None)
        with self.assertRaises(ValueError): self.bridge.bind(self.current,meta['analysisId'])

    def test_changed_professor_time_or_credit_disables_previous_binding(self):
        self.connected()
        for field,value in (('professor','다른 교수'),('scheduleText','화 09:00-10:15 (가상)'),('credits',2)):
            changed = scope()
            for row in changed['items']: row[field] = value
            self.fetch.return_value=changed
            self.school.load(self.current,2026,'2','major',None)
            context=self.bridge.apply(self.current,self.school.planning_context(self.current))
            self.assertIsNone(context['meta']['analysisId'])
            self.assertTrue(all(s['features'] is None for c in context['catalog'] for s in c['sections']))

    def test_additive_electives_preserve_exact_major_profiles_but_new_ones_missing(self):
        _, meta = self.connected()
        value=scope()
        value['items']=[{**value['items'][0], 'id':'new-elective', 'name':'가상 교양',
            'code':'2234567801', 'category':'교선'}]
        value['meta'].update(scope='optional',option='가상 교양')
        self.fetch.return_value=value
        self.school.load(self.current,2026,'2','optional','가상 교양')
        context=self.bridge.apply(self.current,self.school.planning_context(self.current))
        self.assertEqual(context['meta']['analysisId'],meta['analysisId'])
        self.assertEqual(context['catalog'][0]['sections'][0]['features']['assignment'],.1)
        self.assertIsNone(context['catalog'][1]['sections'][0]['features'])

    def test_account_isolation_snapshot_change_and_delete_cascade(self):
        self.connected()
        other_token,_=self.store.create_session('usaint',SNAPSHOT)
        other=self.store.session(other_token)
        self.school.load(other,2026,'2','major',None)
        base=self.school.planning_context(other)
        self.assertIs(self.bridge.apply(other,base),base)
        changed=deepcopy(self.current); changed['snapshot']['grade']=3
        base=self.school.planning_context(self.current)
        self.assertIs(self.bridge.apply(changed,base),base)
        self.store.delete_user(self.owner)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM school_review_bindings').fetchone()[0],0)

    def test_unbind_preserves_raw_analysis_and_other_records(self):
        _, meta=self.connected()
        self.bridge.unbind(self.current)
        base=self.school.planning_context(self.current)
        self.assertIs(self.bridge.apply(self.current,base),base)
        self.assertEqual(self.bridge.prepared.analysis(meta['analysisId'],
            meta['catalogFingerprint'])['meta']['reviewCount'],2)

    def test_zero_usable_evidence_does_not_claim_taste_features(self):
        envelope=self.envelope()
        for r in envelope['reviews']: r['text']='교재 표지가 파란색입니다.'
        meta=self.bridge.prepared.import_reviews(json.dumps(envelope),embedder=FakeEmbedder())
        self.bridge.bind(self.current,meta['analysisId'])
        context=self.bridge.apply(self.current,self.school.planning_context(self.current))
        self.assertEqual(context['meta']['featureSource'],'missing')
        self.assertEqual(context['meta']['reviewConnection']['knownFeatureCount'],0)
        self.assertTrue(context['meta']['embeddingsConnected'])

    def test_api_recommend_and_save_use_analysis_versions_without_review_text(self):
        context, meta=self.connected()
        store_patch=patch('backend.app.main.store',return_value=self.store)
        store_patch.start()
        try:
            with patch('backend.app.main.journey_gate',LoginGate(limit=100,window=60)):
                with TestClient(app) as client:
                    client.cookies.set(COOKIE,self.token)
                    boot=client.get('/api/journey/bootstrap').json()
                    self.assertEqual(boot['analyzer'],'sbert-hybrid')
                    payload={**self.request(context,.1),'analyzer':'sbert-hybrid'}
                    response=client.post('/api/journey/recommend',json=payload)
                    self.assertEqual(response.status_code,200,response.text)
                    answer=response.json()
                    self.assertEqual(answer['meta']['analysisId'],meta['analysisId'])
                    self.assertNotIn('과제가 적고 팀플은 없습니다.',response.text)
                    profile=answer['plans'][0]['sections'][0]['reviewProfile']
                    self.assertEqual(profile['featureProfiles']['assignment']['evidence'],[])
                    csrf=client.get('/api/auth/me').json()['csrf']
                    save={'requestId':'a'*32,'request':payload,'planId':answer['plans'][0]['id'],
                        'name':'MOCK ONLY','dataVersion':answer['meta']['dataVersion'],
                        'analysisId':answer['meta']['analysisId'],'policyVersion':answer['meta']['policyVersion']}
                    headers={'X-SSU-CSRF':csrf}
                    self.assertEqual(client.post('/api/journey/plans',json=save,headers=headers).status_code,200)
                    self.bridge.unbind(self.current)
                    save['requestId']='b'*32
                    save['request']['analyzer']='rules'
                    self.assertEqual(client.post('/api/journey/plans',json=save,headers=headers).status_code,409)
        finally: store_patch.stop()

    @unittest.skipUnless(os.environ.get('SSU_RUN_MODEL_TESTS')=='1','explicit local CPU model test')
    def test_actual_cpu_embeddings_storage_cache_and_professor_recommendation(self):
        meta=self.bridge.prepared.import_reviews(json.dumps(self.envelope()))
        self.assertEqual(meta['vectorDimension'],384)
        self.assertEqual(meta['vectorCount'],2)
        self.assertIn('paraphrase-multilingual-MiniLM-L12-v2',meta['model'])
        with patch('backend.app.prepared_data.analyze_reviews',side_effect=AssertionError('cache should bypass analysis')):
            second=self.bridge.prepared.import_reviews(json.dumps(self.envelope()))
        self.assertTrue(second['cached'])
        self.assertEqual(meta['analysisId'],second['analysisId'])
        self.bridge.bind(self.current,meta['analysisId'])
        context=self.bridge.apply(self.current,self.school.planning_context(self.current))
        result=recommend_journey(self.request(context,.1),context['catalog'],context['creditLimit'])
        self.assertEqual(result['plans'][0]['sections'][0]['professor'],'가상 교수 1')
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM prepared_reviews WHERE vector IS NOT NULL').fetchone()[0],2)


if __name__=='__main__': unittest.main()
