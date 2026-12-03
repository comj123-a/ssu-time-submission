"""Synthetic fixtures and mock school snapshots only, never real school access or real accuracy."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from fastapi.testclient import TestClient

from backend.app.academic import LoginGate
from backend.app.data_contracts import parse_catalog, fingerprint
from backend.app.main import app, database
from backend.app.prepared_data import PersonalPolicy, PreparedStore, engine_catalog, parse_schedule, catalog_from_lookup
from backend.app.course_lookup import normalize_lectures
from backend.app.storage import Store, save_hash, COOKIE
from backend.app.journey import recommend_journey

ROOT = Path(__file__).resolve().parents[1]


def catalog_data(*, non_synthetic=False):
    data = json.loads((ROOT/'data/examples/catalog-contract.json').read_text(encoding='utf-8'))
    data['courses'][1]['sections'][0]['meetings'] = [{'day':2,'start':720,'end':810}]
    if non_synthetic:
        # Contract exercise, NOT an actual provided school dataset.
        data['provenance'].update(kind='authorized-provided', rightsConfirmed=True, label='MOCK CONTRACT ONLY')
    return data


def reviews_data(catalog):
    return {'schemaVersion':'ssu-reviews-v1', 'catalogFingerprint':fingerprint(parse_catalog(json.dumps(catalog))),
        'provenance':{'kind':catalog['provenance']['kind'],'rightsConfirmed':True,
            'capturedAt':'2026-10-12T12:00:00+09:00','label':'MOCK REVIEW CONTRACT ONLY'},'storageConsent':True,
        'reviews':[{'id':'r1','courseCode':'FAKE001','courseName':'가상 데이터 설계','professors':['가상 A 교수'],
            'term':catalog['term'],'sectionId':'fake-course-001-A','text':'과제가 적고 팀플은 없습니다.'}]}


SNAPSHOT = {'mode':'usaint','name':'가짜 응답 학생','department':'가상 학과','grade':2,'maxCredits':None,
    'academicConnected':True,'completedCourses':[]}


def policy_data(catalog, snapshot=SNAPSHOT):
    return {'schemaVersion':'ssu-personal-policy-v1','catalogFingerprint':fingerprint(parse_catalog(json.dumps(catalog))),
        'snapshotFingerprint':save_hash(snapshot),'reviewed':True,'department':'가상 학과','grade':2,
        'admissionYear':2025,'term':catalog['term'],'maxCredits':18,
        'creditLimitSource':'MOCK PERSONAL RULE ONLY','eligibilitySource':'MOCK RULE REVIEW ONLY',
        'eligibleSectionIds':['fake-course-001-A','fake-course-002-A'],
        'graduationAreas':[{'name':'가상 교양 영역','courseCodes':['FAKE002'],'remainingCredits':2,'source':'MOCK CREDIT MAPPING ONLY'}]}


class FakeEmbedder:
    model_name='mock-model';model_revision='mock-revision-v1'
    def vote(self,*_): return []
    def encode(self,texts): return [[.1,.2,.3] for _ in texts]


class PreparedTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.temp.name)/'prepared.sqlite3')
        self.prepared=PreparedStore(self.store)
        self.catalog=catalog_data()
    def tearDown(self): self.temp.cleanup()
    def import_catalog(self): return self.prepared.import_catalog(json.dumps(self.catalog))

    def test_catalog_import_is_idempotent_and_does_not_change_sample_records(self):
        before=self.store.catalog();first=self.import_catalog();second=self.import_catalog()
        self.assertFalse(first['cached']);self.assertTrue(second['cached'])
        self.assertEqual(before,self.store.catalog())
        self.assertFalse(first['sourceVerified']);self.assertFalse(first['activatedForStudents'])

    def test_review_storage_requires_rights_consent_and_exact_mapping(self):
        self.import_catalog()
        base=reviews_data(self.catalog)
        for change in ('consent','rights','ambiguous','historical','professor','name','fingerprint','author'):
            data=deepcopy(base)
            if change=='consent': data['storageConsent']=False
            elif change=='rights': data['provenance']['rightsConfirmed']=False
            elif change=='ambiguous': data['reviews'][0].pop('sectionId')
            elif change=='historical': data['reviews'][0]['term']['year']=2025
            elif change=='professor': data['reviews'][0]['professors']=['다른 교수']
            elif change=='name': data['reviews'][0]['courseName']='다른 과목'
            elif change=='fingerprint': data['catalogFingerprint']='0'*64
            else: data['reviews'][0]['author']='PRIVATE AUTHOR'
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.prepared.import_reviews(json.dumps(data),analyzer='rules')
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM prepared_analyses').fetchone()[0],0)

    def test_vectors_are_model_versioned_and_cache_does_not_encode_again(self):
        self.import_catalog();raw=json.dumps(reviews_data(self.catalog));embedder=FakeEmbedder()
        first=self.prepared.import_reviews(raw,embedder=embedder)
        with patch.object(embedder,'encode',side_effect=AssertionError('cached call')):
            second=self.prepared.import_reviews(raw,embedder=embedder)
        self.assertEqual(first['analysisId'],second['analysisId']);self.assertTrue(second['cached'])
        embedder.model_revision='mock-revision-v2'
        third=self.prepared.import_reviews(raw,embedder=embedder)
        self.assertNotEqual(first['analysisId'],third['analysisId'])
        self.assertEqual(first['vectorDimension'],3)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM prepared_reviews').fetchone()[0],2)
        analysis=self.prepared.analysis(first['analysisId'],first['catalogFingerprint'])
        self.assertEqual(analysis['profiles']['fake-course-001-A']['features']['assignment'],.1)
        self.assertIsNone(analysis['profiles']['fake-course-001-B']['features']['assignment'])

    def test_duplicate_text_deduplicated_without_changing_reference_requirements(self):
        self.import_catalog();data=reviews_data(self.catalog)
        data['reviews'].append({**data['reviews'][0],'id':'r2'})
        meta=self.prepared.import_reviews(json.dumps(data),analyzer='rules')
        self.assertEqual(meta['reviewCount'],1);self.assertEqual(meta['duplicatesRemoved'],1)

    def test_model_failure_and_invalid_vectors_never_leave_partial_analysis(self):
        self.import_catalog();embedder=FakeEmbedder()
        for rows in ([[float('nan')]],[[True]],[],[[.1],[.1,.2]]):
            with patch.object(embedder,'encode',return_value=rows),self.assertRaises(ValueError):
                self.prepared.import_reviews(json.dumps(reviews_data(self.catalog)),embedder=embedder)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM prepared_analyses').fetchone()[0],0)

    def test_no_synthetic_school_or_cross_source_mixing(self):
        self.import_catalog();token,owner=self.store.create_session('usaint',SNAPSHOT)
        with self.assertRaises(ValueError):self.prepared.bind_policy(owner,json.dumps(policy_data(self.catalog)))
        reviews=reviews_data(self.catalog);reviews['provenance']['kind']='authorized-provided'
        with self.assertRaises(ValueError):self.prepared.import_reviews(json.dumps(reviews),analyzer='rules')

    def test_policy_filters_exact_sections_and_completions_and_preserves_unknowns(self):
        self.catalog=catalog_data(non_synthetic=True);self.import_catalog()
        token,owner=self.store.create_session('usaint',SNAPSHOT)
        policy=policy_data(self.catalog)
        policy['completedCourseCodes']=['FAKE001']
        self.prepared.bind_policy(owner,json.dumps(policy))
        context=self.prepared.context(self.store.session(token))
        self.assertFalse(context['catalog'][0]['eligible'])
        self.assertEqual([s['id'] for s in context['catalog'][0]['sections']],['fake-course-001-A'])
        self.assertFalse(context['meta']['embeddingsConnected'])
        self.assertFalse(context['meta']['eligibilityVerifiedBySchool'])
        policy['retakeAllowedCodes']=['FAKE001'];self.prepared.bind_policy(owner,json.dumps(policy))
        self.assertTrue(self.prepared.context(self.store.session(token))['catalog'][0]['eligible'])

    def test_policy_snapshot_identity_and_graduation_units_must_be_reviewed(self):
        self.catalog=catalog_data(non_synthetic=True);self.import_catalog()
        _,owner=self.store.create_session('usaint',SNAPSHOT)
        for change in ('reviewed','snapshot','department','grade','term','section','overlap','unit','retake'):
            policy=policy_data(self.catalog)
            if change=='reviewed':policy['reviewed']=False
            elif change=='snapshot':policy['snapshotFingerprint']='0'*64
            elif change=='department':policy['department']='다른 학과'
            elif change=='grade':policy['grade']=3
            elif change=='term':policy['term']['year']=2025
            elif change=='section':policy['eligibleSectionIds']=['nonexistent']
            elif change=='overlap':policy['graduationAreas'].append({**policy['graduationAreas'][0],'name':'다른 영역'})
            elif change=='unit':policy['graduationAreas'][0]['unit']='unknown'
            else:policy['retakeAllowedCodes']=['FAKE001']
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.prepared.bind_policy(owner,json.dumps(policy))

    def test_unsupported_sections_never_silently_become_eligible(self):
        self.catalog=catalog_data(non_synthetic=True)
        self.catalog['courses'][0]['sections'][0]['meetings'][0]['day']=5
        self.import_catalog();token,owner=self.store.create_session('usaint',SNAPSHOT)
        self.prepared.bind_policy(owner,json.dumps(policy_data(self.catalog)))
        context=self.prepared.context(self.store.session(token))
        self.assertFalse(context['catalog'][0]['eligible'])
        self.assertEqual(context['catalog'][0]['sections'],[])

    def test_delete_account_removes_policy_not_prepared_source_dataset(self):
        self.catalog=catalog_data(non_synthetic=True);item=self.import_catalog()
        _,owner=self.store.create_session('usaint',SNAPSHOT)
        self.prepared.bind_policy(owner,json.dumps(policy_data(self.catalog)))
        self.prepared.save_preferences(owner,{'test':'owner-scoped'})
        self.store.delete_user(owner)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM personal_policies').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM journey_preferences').fetchone()[0],0)
        self.assertEqual(fingerprint(self.prepared.catalog(item['catalogFingerprint'])),item['catalogFingerprint'])

    def test_duplicate_json_unicode_and_deep_nesting_rejected(self):
        for raw in ('{"x":1,"x":2}', '{"text":"\\ud800"}', '['*40+'0'+']'*40):
            with self.assertRaises(ValueError):self.prepared.import_reviews(raw,analyzer='rules')

    def test_clock_parser_accepts_only_explicit_formats(self):
        self.assertEqual(parse_schedule('월 09:00~10:30 (가상 강의실); 수요일 13:00–14:15'),[
            {'day':0,'start':540,'end':630},{'day':2,'start':780,'end':855}])
        self.assertEqual(parse_schedule('토 18:00-20:00')[0]['day'],5)
        for raw in ('월 1,2교시','온라인','월 09:00-10:30, 수 13:00-14:00','월 10:00-09:00',
                    '월 24:00-25:00','월 09:00-10:00; 월 09:30-10:30','월 09:00-10:00 junk'):
            with self.subTest(raw=raw),self.assertRaises(ValueError):parse_schedule(raw)

    def lookup_fixture(self):
        rows=[SimpleNamespace(code='FAKE003',name='가상 조회 과목',division='01',professor='가상 교수',
            department='가상 학과',category='전공선택',time_points='3/3',schedule_room='월 09:00~10:30 (가상 강의실)',target='미확인'),
            SimpleNamespace(code='FAKE003',name='가상 조회 과목',division='02',professor='가상 교수',
            department='가상 학과',category='전공선택',time_points='3/3',schedule_room='화 1,2교시',target='미확인')]
        return normalize_lectures(rows,2026,'2')

    def test_offline_public_lookup_converter_keeps_unknown_and_unsupported_schedule(self):
        catalog=catalog_from_lookup(json.dumps(self.lookup_fixture()),rights_confirmed=True)
        self.assertEqual(len(catalog.courses),1)
        a,b=catalog.courses[0].sections
        self.assertEqual(a.meetings[0].start,540);self.assertEqual(a.eligibility.status,'unknown')
        self.assertEqual(b.delivery,'unknown');self.assertEqual(b.meetings,[])
        self.assertIn('부분 목록',catalog.provenance.label)
        self.assertEqual(len(engine_catalog(catalog)[0]['sections']),1)

    def test_lookup_converter_rejects_unconfirmed_truncated_ambiguous_and_inconsistent_rows(self):
        fixture=self.lookup_fixture()
        with self.assertRaises(ValueError):catalog_from_lookup(json.dumps(fixture))
        for change in ('truncated','count','identity','duplicate','credits','extra','missing-professor','optional-bool','display-bool'):
            data=deepcopy(fixture)
            if change=='truncated':data['meta']['limited']=True
            elif change=='count':data['meta']['totalMatched']=3
            elif change=='identity':data['items'][0]['id']='forged'
            elif change=='duplicate':data['items'][0]['duplicateIdentity']=True
            elif change=='credits':data['items'][1]['credits']=2
            elif change=='extra':data['items'][0]['password']='PRIVATE MOCK'
            elif change=='optional-bool':data['items'][0]['department']=False
            elif change=='display-bool':data['meta']['displayed']=True
            else:data['items'][0]['professor']=None
            with self.subTest(change=change),self.assertRaises(ValueError):
                catalog_from_lookup(json.dumps(data),rights_confirmed=True)


class PreparedApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{'SSU_DATABASE_PATH':str(Path(self.temp.name)/'api.sqlite3'),'SSU_ENABLE_USAINT':'0'})
        self.env.start();database.cache_clear();self.client=TestClient(app)
        self.gate=patch('backend.app.main.journey_gate',LoginGate(limit=100));self.gate.start()
        self.login=patch('backend.app.main.login_gate',LoginGate(limit=100));self.login.start()
        self.store=database(os.environ['SSU_DATABASE_PATH']);self.prepared=PreparedStore(self.store)
    def tearDown(self):
        self.client.close();database.cache_clear();self.gate.stop();self.login.stop();self.env.stop();self.temp.cleanup()
    def demo(self):
        self.client.post('/api/auth/demo',json={});me=self.client.get('/api/auth/me').json()
        return {'X-SSU-CSRF':me['csrf']}
    def school(self, student_id='20260001'):
        with patch('backend.app.main.fetch_academic',return_value=SNAPSHOT):
            self.client.post('/api/auth/usaint',json={'studentId':student_id,'password':'FAKE_TEST_ONLY'})
        me=self.client.get('/api/auth/me').json()
        return me['user'],{'X-SSU-CSRF':me['csrf']}
    def sample_payload(self):
        return {'courseIds':['data-structures'],'goalCredits':6,'general':{'autoAdd':True},'preferences':{}}

    def test_new_plan_save_is_computed_idempotent_owner_scoped_and_csrf_protected(self):
        headers=self.demo();request=self.sample_payload()
        answer=self.client.post('/api/journey/recommend',json=request).json()
        payload={'requestId':'a'*32,'request':request,'planId':answer['plans'][0]['id'],
            'name':'새 화면 저장','dataVersion':answer['meta']['dataVersion']}
        self.assertEqual(self.client.post('/api/journey/plans',json=payload).status_code,403)
        first=self.client.post('/api/journey/plans',json=payload,headers=headers)
        self.assertEqual(first.status_code,200,first.text)
        second=self.client.post('/api/journey/plans',json=payload,headers=headers)
        self.assertEqual(first.json()['id'],second.json()['id'])
        self.assertEqual(len(self.client.get('/api/journey/plans').json()['items']),1)
        changed=self.client.post('/api/journey/plans',json={**payload,'name':'different'},headers=headers)
        self.assertEqual(changed.status_code,409)
        self.client.cookies.clear();self.demo()
        self.assertEqual(self.client.get('/api/journey/plans').json()['items'],[])

    def test_forged_plan_and_stale_version_not_saved(self):
        headers=self.demo();request=self.sample_payload()
        answer=self.client.post('/api/journey/recommend',json=request).json()
        for change in ({'planId':'forged'},{'dataVersion':'old-version'},{'policyVersion':'0'*64}):
            payload={'requestId':'b'*32,'request':request,'planId':answer['plans'][0]['id'],
                'name':'test','dataVersion':answer['meta']['dataVersion'],**change}
            self.assertEqual(self.client.post('/api/journey/plans',json=payload,headers=headers).status_code,409)
        self.assertEqual(self.client.get('/api/journey/plans').json()['items'],[])

    def test_conditions_persist_and_invalid_conditions_do_not_overwrite(self):
        headers=self.demo();body={'request':self.sample_payload(),'dataVersion':'synthetic-catalog-v1'}
        self.assertEqual(self.client.put('/api/journey/preferences',json=body,headers=headers).status_code,200)
        self.assertEqual(self.client.get('/api/journey/preferences').json()['value']['request']['goalCredits'],6)
        bad={**body,'request':{**body['request'],'goalCredits':2}}
        self.assertEqual(self.client.put('/api/journey/preferences',json=bad,headers=headers).status_code,422)
        self.assertEqual(self.client.get('/api/journey/preferences').json()['value']['request']['goalCredits'],6)

    def test_mock_complete_school_path_requires_explicit_personal_binding_and_no_sample_mix(self):
        current,headers=self.school();data=catalog_data(non_synthetic=True)
        item=self.prepared.import_catalog(json.dumps(data))
        self.assertFalse(self.client.get('/api/journey/bootstrap').json()['ready'])
        reviews=self.prepared.import_reviews(json.dumps(reviews_data(data)),embedder=FakeEmbedder())
        self.prepared.bind_policy(current['id'],json.dumps(policy_data(data)),analysis_id=reviews['analysisId'])
        bootstrap=self.client.get('/api/journey/bootstrap').json()
        self.assertTrue(bootstrap['ready']);self.assertFalse(bootstrap['sourceVerified'])
        self.assertEqual(bootstrap['analyzer'],'sbert-hybrid')
        request={'courseIds':['fake-course-001'],'goalCredits':5,'analyzer':'sbert-hybrid','general':{'autoAdd':True}}
        response=self.client.post('/api/journey/recommend',json=request)
        self.assertEqual(response.status_code,200,response.text);answer=response.json()
        self.assertFalse(answer['meta']['sample']);self.assertTrue(answer['meta']['academicConnected'])
        self.assertEqual(answer['meta']['dataVersion'],item['catalogFingerprint'])
        self.assertTrue(answer['meta']['graduationMappingApplied'])
        self.assertEqual(answer['plans'][0]['credits'],5)
        self.assertEqual(answer['plans'][0]['graduationProgress'][0]['coveredCredits'],2)
        self.assertEqual(answer['plans'][0]['sections'][0]['reviewProfile']['featureProfiles']['assignment']['evidence'],[])
        payload={'requestId':'c'*32,'request':request,'planId':answer['plans'][0]['id'],
            'name':'MOCK DATA PATH','dataVersion':answer['meta']['dataVersion'],
            'analysisId':answer['meta']['analysisId'],'policyVersion':answer['meta']['policyVersion']}
        self.assertEqual(self.client.post('/api/journey/plans',json=payload,headers=headers).status_code,200)
        self.assertNotIn('과제가 적고 팀플은 없습니다.',self.client.get('/api/journey/plans').text)
        # Another mock account, even with the same display profile, cannot inherit the binding.
        self.school('20260002')
        self.assertFalse(self.client.get('/api/journey/bootstrap').json()['ready'])
        self.assertEqual(self.client.post('/api/journey/recommend',json=request).status_code,409)

    def test_same_mock_school_account_restores_records_without_raw_identifier_and_deletion_forgets_identity(self):
        current,headers=self.school()
        data=catalog_data(non_synthetic=True);self.prepared.import_catalog(json.dumps(data))
        self.prepared.bind_policy(current['id'],json.dumps(policy_data(data)))
        self.assertTrue(self.client.get('/api/journey/bootstrap').json()['ready'])
        self.client.post('/api/auth/logout',json={},headers=headers)
        self.assertFalse(self.client.get('/api/auth/me').json()['authenticated'])
        second,headers=self.school()
        self.assertEqual(second['id'],current['id']);self.assertTrue(second['recoverable'])
        self.assertTrue(self.client.get('/api/journey/bootstrap').json()['ready'])
        with self.store.connection() as db:
            dump='\n'.join(db.iterdump())
        self.assertNotIn('20260001',dump);self.assertNotIn('FAKE_TEST_ONLY',dump)
        self.client.request('DELETE','/api/account',json={},headers=headers)
        third,_=self.school()
        self.assertNotEqual(third['id'],current['id'])
        self.assertFalse(self.client.get('/api/journey/bootstrap').json()['ready'])

    def test_missing_review_profiles_stay_unknown_and_can_save_without_fake_embeddings(self):
        current,headers=self.school();data=catalog_data(non_synthetic=True)
        self.prepared.import_catalog(json.dumps(data))
        self.prepared.bind_policy(current['id'],json.dumps(policy_data(data)))
        request={'courseIds':['fake-course-001'],'goalCredits':3,'preferences':{'targets':{'assignment':{'value':.1,'weight':3}}}}
        answer=self.client.post('/api/journey/recommend',json=request).json()
        self.assertFalse(answer['meta']['embeddingsConnected'])
        self.assertIsNone(answer['plans'][0]['sections'][0]['matches'][0]['actual'])
        payload={'requestId':'d'*32,'request':request,'planId':answer['plans'][0]['id'],
            'name':'MISSING REVIEWS','dataVersion':answer['meta']['dataVersion'],'policyVersion':answer['meta']['policyVersion']}
        self.assertEqual(self.client.post('/api/journey/plans',json=payload,headers=headers).status_code,200)


@unittest.skipUnless(os.environ.get('SSU_RUN_MODEL_TESTS')=='1','real CPU model opt-in')
class PreparedRealModelTests(unittest.TestCase):
    def test_real_cpu_vectors_saved_for_mapped_synthetic_reviews_only(self):
        with tempfile.TemporaryDirectory() as folder:
            prepared=PreparedStore(Store(Path(folder)/'cpu.sqlite3'));data=catalog_data()
            prepared.import_catalog(json.dumps(data))
            result=prepared.import_reviews(json.dumps(reviews_data(data)))
            self.assertEqual(result['vectorDimension'],384)
            self.assertEqual(result['vectorCount'],1)
            self.assertEqual(result['model'],'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')
            self.assertTrue(prepared.import_reviews(json.dumps(reviews_data(data)))['cached'])


if __name__=='__main__':unittest.main()
