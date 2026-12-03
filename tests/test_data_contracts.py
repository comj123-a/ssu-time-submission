from copy import deepcopy
import json
from pathlib import Path
import unittest
from pydantic import ValidationError
from backend.app.data_contracts import map_review, parse_catalog, preview

FIXTURE=Path(__file__).resolve().parents[1]/'data/examples/catalog-contract.json'


class DataContractTests(unittest.TestCase):
    def setUp(self):self.data=json.loads(FIXTURE.read_text(encoding='utf-8'))
    def parse(self,data=None):return parse_catalog(json.dumps(data or self.data,ensure_ascii=False))
    def reference(self,**overrides):
        return {'id':'r1','courseCode':'FAKE001','professors':['가상 A 교수'],'term':{'year':2026,'semester':'2'},**overrides}

    def test_preview_is_not_import_or_real_verification(self):
        result=preview(self.parse())
        self.assertEqual(result['courseCount'],2);self.assertEqual(result['sectionCount'],3)
        self.assertFalse(result['catalogConnected']);self.assertFalse(result['academicConnected']);self.assertFalse(result['sourceVerified'])
        self.assertEqual(result['blockers'][0]['reasons'],['eligibility-unknown'])
        self.assertEqual(result['blockers'][1]['reasons'],['outside-current-grid'])
        self.assertEqual(result['fingerprint'],preview(self.parse())['fingerprint'])

    def test_preview_uses_same_evening_window_as_recommendation(self):
        section = self.data['courses'][1]['sections'][0]
        section['meetings'] = [{'day':4,'start':1380,'end':1440}]
        self.assertFalse(any(item['sectionId'] == section['id'] for item in preview(self.parse())['blockers']))
        section['meetings'][0]['day'] = 5
        self.assertIn('outside-current-grid', preview(self.parse())['blockers'][-1]['reasons'])

    def test_duplicate_ids_codes_and_overlapping_meetings_rejected(self):
        bad=[]
        for key in ['id','code']:
            d=deepcopy(self.data);d['courses'][1][key]=d['courses'][0][key];bad.append(d)
        d=deepcopy(self.data);d['courses'][1]['sections'][0]['id']=d['courses'][0]['sections'][0]['id'];bad.append(d)
        d=deepcopy(self.data);d['courses'][0]['sections'][0]['meetings']*=2;bad.append(d)
        for data in bad:
            with self.subTest(data=data),self.assertRaises(ValidationError):self.parse(data)

    def test_invalid_times_and_coercion_are_rejected(self):
        for key,value in [('day',True),('day',7),('start',630),('start','540'),('end',540),('end',1441)]:
            d=deepcopy(self.data);d['courses'][0]['sections'][0]['meetings'][0][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValidationError):self.parse(d)
        for value in [True,'3',0,7]:
            d=deepcopy(self.data);d['courses'][0]['credits']=value
            with self.subTest(value=value),self.assertRaises(ValidationError):self.parse(d)

    def test_authorization_and_timezone_are_explicit(self):
        d=deepcopy(self.data);d['provenance']['kind']='authorized-provided'
        with self.assertRaises(ValidationError):self.parse(d)
        d['provenance']['rightsConfirmed']=True
        self.assertFalse(preview(self.parse(d))['sourceVerified'])
        d['provenance']['capturedAt']='2026-10-12T05:45:00'
        with self.assertRaises(ValidationError):self.parse(d)

    def test_credentials_and_raw_review_text_do_not_belong_in_contract(self):
        for key in ['password','studentId','cookie','rawHtml']:
            d=deepcopy(self.data);d[key]='FAKE PRIVATE INPUT'
            with self.subTest(key=key),self.assertRaises(ValidationError):self.parse(d)
        with self.assertRaises(ValidationError):map_review(self.parse(),self.reference(text='raw review'))

    def test_delivery_and_adjacent_meetings(self):
        d=deepcopy(self.data);s=d['courses'][0]['sections'][0]
        s['meetings'].append({'day':0,'start':630,'end':720});self.parse(d)
        s['delivery']='asynchronous'
        with self.assertRaises(ValidationError):self.parse(d)
        s['meetings']=[]
        self.assertIn('unsupported-delivery-asynchronous',preview(self.parse(d))['blockers'][0]['reasons'])

    def test_professor_course_term_match_requires_disambiguation(self):
        catalog=self.parse()
        self.assertEqual(map_review(catalog,self.reference())['status'],'ambiguous')
        matched=map_review(catalog,self.reference(sectionId='fake-course-001-A'))
        self.assertEqual(matched['status'],'matched');self.assertEqual(matched['sectionIds'],['fake-course-001-A'])
        self.assertFalse(matched['sourceVerified'])
        self.assertEqual(map_review(catalog,self.reference(term=None))['status'],'needs-term')
        self.assertEqual(map_review(catalog,self.reference(term={'year':2025,'semester':'2'}))['status'],'historical-term')
        self.assertEqual(map_review(catalog,self.reference(courseName='다른 과목'))['status'],'identifier-conflict')
        self.assertEqual(map_review(catalog,self.reference(professors=['다른 교수']))['status'],'unmatched')
        self.assertEqual(map_review(catalog,self.reference(courseCode=None,courseName='가상 데이터 설계'))['status'],'ambiguous')

    def test_team_taught_course_does_not_match_single_professor(self):
        d=deepcopy(self.data);d['courses'][0]['sections'][0]['professors']=['가상 A 교수','가상 B 교수']
        result=map_review(self.parse(d),self.reference(sectionId='fake-course-001-A'))
        self.assertEqual(result['status'],'unmatched')
        result=map_review(self.parse(d),self.reference(sectionId='fake-course-001-A',professors=['가상 B 교수','가상 A 교수']))
        self.assertEqual(result['status'],'matched')

    def test_size_limit_and_missing_schedule(self):
        with self.assertRaises(ValueError):parse_catalog(b' '*2_000_001)
        d=deepcopy(self.data);d['courses'][0]['sections'][0]['meetings']=[]
        with self.assertRaises(ValidationError):self.parse(d)

    def test_blank_names_and_duplicate_json_fields_are_not_silently_accepted(self):
        d=deepcopy(self.data);d['courses'][0]['name']='  '
        with self.assertRaises(ValidationError):self.parse(d)
        d=deepcopy(self.data);d['courses'][0]['sections'][0]['professors']=['  ']
        with self.assertRaises(ValidationError):self.parse(d)
        with self.assertRaises(ValueError):parse_catalog('{"schemaVersion":"one","schemaVersion":"two"}')
        with self.assertRaises(ValueError):parse_catalog('['*2000+']'*2000)
        d=deepcopy(self.data);d['courses'][0]['sections'][0]['division']='  '
        with self.assertRaises(ValidationError):self.parse(d)


if __name__=='__main__':unittest.main()
