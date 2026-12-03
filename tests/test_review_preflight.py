"""Private-input diagnostics and read-only CLI regressions, synthetic data only."""
from copy import deepcopy
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from backend.app.data_contracts import fingerprint, parse_catalog
from backend.app.review_preflight import check_reviews

ROOT = Path(__file__).resolve().parents[1]


class ReviewPreflightTests(unittest.TestCase):
    def setUp(self):
        self.catalog_raw = (ROOT/'data/examples/catalog-contract.json').read_bytes()
        self.catalog = parse_catalog(self.catalog_raw)
        self.data = {'schemaVersion':'ssu-reviews-v1', 'catalogFingerprint':fingerprint(self.catalog),
            'provenance':{'kind':'synthetic','rightsConfirmed':True,
                'capturedAt':'2026-11-03T12:00:00+09:00','label':'가상 테스트 자료'},
            'storageConsent':True, 'reviews':[{'id':'r1','courseCode':'FAKE001',
                'courseName':'가상 데이터 설계','professors':['가상 A 교수'],
                'term':{'year':2026,'semester':'2'},'sectionId':'fake-course-001-A',
                'text':'PRIVATE_FIXTURE_TEXT 과제가 적어요.'}]}

    def check(self, data=None):
        return check_reviews(json.dumps(self.data if data is None else data,ensure_ascii=False), self.catalog)

    def test_valid_input_is_not_persisted_or_analyzed_and_output_has_no_raw_text(self):
        with patch('backend.app.prepared_data.get_embedder', side_effect=AssertionError('model loaded')):
            result = self.check()
        self.assertTrue(result['ok']); self.assertEqual(result['uniqueReviewCount'],1)
        for key in ('persisted','analyzed','sourceVerified'): self.assertFalse(result[key])
        self.assertNotIn('PRIVATE_FIXTURE_TEXT',json.dumps(result))

    def test_field_errors_report_row_without_echoing_input_or_unknown_field_name(self):
        self.data['reviews'][0]['text'] = 123
        self.data['reviews'][0]['PRIVATE_FIELD_NAME'] = 'PRIVATE_VALUE'
        result = self.check()
        self.assertFalse(result['ok'])
        self.assertTrue(all(i['row']==1 for i in result['issues']))
        self.assertNotIn('PRIVATE',json.dumps(result))

    def test_rights_consent_blank_and_duplicate_id_are_specific(self):
        for code in ('rights','consent','blank-text','duplicate-id','timezone','review-source'):
            data = deepcopy(self.data)
            if code == 'rights': data['provenance']['rightsConfirmed'] = False
            elif code == 'consent': data['storageConsent'] = False
            elif code == 'blank-text': data['reviews'][0]['text'] = '   '
            elif code == 'duplicate-id': data['reviews'].append(deepcopy(data['reviews'][0]))
            elif code == 'timezone': data['provenance']['capturedAt'] = '2026-11-03T12:00:00'
            else: data['provenance']['kind'] = 'usaint-adapter'
            with self.subTest(code=code):
                result = self.check(data)
                self.assertFalse(result['ok'])
                self.assertIn(code,[i['code'] for i in result['issues']])

    def test_all_identity_problems_are_rejected_without_silent_skip(self):
        for code in ('needs-term','historical-term','identifier-conflict','ambiguous','unmatched','catalog-version','source-mismatch'):
            data = deepcopy(self.data); row = data['reviews'][0]
            if code == 'needs-term': row.pop('term')
            elif code == 'historical-term': row['term']['year'] = 2025
            elif code == 'identifier-conflict': row['courseName'] = 'PRIVATE_OTHER_COURSE'
            elif code == 'ambiguous': row.pop('sectionId')
            elif code == 'unmatched': row['professors'] = ['PRIVATE_OTHER_PROFESSOR']
            elif code == 'catalog-version': data['catalogFingerprint'] = '0'*64
            else: data['provenance']['kind'] = 'authorized-provided'
            with self.subTest(code=code):
                result = self.check(data)
                self.assertFalse(result['ok']); self.assertIn(code,[i['code'] for i in result['issues']])
                self.assertNotIn('PRIVATE',json.dumps(result))

    def test_duplicate_text_warning_matches_import_and_does_not_cross_sections(self):
        self.data['reviews'].append({**self.data['reviews'][0],'id':'r2','text':'PRIVATE_FIXTURE_TEXT  과제가 적어요.'})
        self.data['reviews'].append({**self.data['reviews'][0],'id':'r3','sectionId':'fake-course-001-B'})
        result = self.check()
        self.assertTrue(result['ok']); self.assertEqual(result['duplicatesRemovedOnImport'],1)
        self.assertEqual(result['uniqueReviewCount'],2)
        self.assertEqual(result['warnings'][0]['code'],'duplicate-text')

    def test_invalid_json_and_bounded_output(self):
        for raw in ('{"a":1,"a":2}', 'null', '{"text":"\\ud800"}', '['*40+'0'+']'*40):
            self.assertFalse(check_reviews(raw,self.catalog)['ok'])
        self.data['reviews'] = [{**self.data['reviews'][0],'id':f'r{i}','professors':['PRIVATE']} for i in range(55)]
        result = self.check()
        self.assertEqual(result['issueCount'],55); self.assertEqual(len(result['issues']),50)
        self.assertTrue(result['issuesTruncated'])

    def test_cli_never_opens_database_even_when_nonexistent_path_is_supplied(self):
        from scripts.prepare_data import main
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); review_file = root/'reviews.json'; catalog_file = root/'catalog.json'
            review_file.write_text(json.dumps(self.data),encoding='utf-8')
            catalog_file.write_bytes(self.catalog_raw)
            database = root/'must-not-exist.sqlite3'
            argv = ['prepare_data.py','--database',str(database),'reviews-check',str(review_file),'--catalog-file',str(catalog_file)]
            out = io.StringIO()
            with patch.object(sys,'argv',argv),patch('scripts.prepare_data.Store',side_effect=AssertionError('DB opened')),redirect_stdout(out):
                self.assertEqual(main(),0)
            self.assertTrue(json.loads(out.getvalue())['ok']); self.assertFalse(database.exists())
            self.data['storageConsent'] = False
            review_file.write_text(json.dumps(self.data),encoding='utf-8')
            with patch.object(sys,'argv',argv),redirect_stdout(io.StringIO()): self.assertEqual(main(),1)


if __name__ == '__main__': unittest.main()
