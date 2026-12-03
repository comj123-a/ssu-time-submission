"""Provisional assistant-authored examples; not real review accuracy tests."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.app.synthetic_review_demo import documents, ROOT
from backend.app.reviews import rule_votes, review_contexts, analyze_reviews
from backend.app.sample_data import CATALOG, FEATURES
from scripts.evaluate_review_stress import dataset, evaluate
from scripts.check_realistic_reviews import check, scenarios
from tests.test_review_vectors import FakeEmbedder

HAS_VEC = importlib.util.find_spec('sqlite_vec') is not None


class RealisticFixtureTests(unittest.TestCase):
    def test_realistic_fixture_is_authored_and_contains_no_injected_scores(self):
        catalog, envelope = documents('realistic')
        self.assertEqual(len(catalog.courses), 8)
        self.assertEqual(sum(len(c.sections) for c in catalog.courses), 16)
        self.assertEqual(len(envelope['reviews']), 80)
        self.assertEqual(envelope['provenance']['kind'], 'synthetic')
        self.assertEqual(len({r['id'] for r in envelope['reviews']}), 80)
        self.assertTrue(all('features' not in s.model_dump() for c in catalog.courses for s in c.sections))
        for row in envelope['reviews']:
            self.assertNotIn('score', row)
            self.assertNotIn('expected', row)
            self.assertTrue(row['professors'][0].startswith('가상 '))

    def test_original_fixture_and_scenarios_remain_available(self):
        self.assertEqual(len(documents()[1]['reviews']), 15)
        self.assertEqual(len(scenarios()), 13)
        with self.assertRaises(ValueError): documents('../private')

    def test_dev_and_validation_are_disjoint_not_independently_labeled(self):
        dev, validation = dataset('dev'), dataset('validation')
        self.assertEqual((len(dev['cases']), len(validation['cases'])), (36, 24))
        normalize = lambda text: ' '.join(text.split()).casefold()
        self.assertFalse({normalize(c['text']) for c in dev['cases']} & {normalize(c['text']) for c in validation['cases']})
        self.assertFalse({c['group'] for c in dev['cases']} & {c['group'] for c in validation['cases']})
        self.assertEqual(validation['labelOrigin'], 'assistant-authored-provisional')
        self.assertTrue(any('unknown' not in c['expected'].values() and 'unclear' in c['expected'].values() for c in validation['cases']))
        _, demo = documents('realistic')
        for case in validation['cases']:
            self.assertTrue(all(case['text'] not in r['text'] for r in demo['reviews']))

    def test_development_rules_match_predeclared_labels_and_report_active_cells(self):
        report = evaluate('dev')
        self.assertEqual(report['failures'], [])
        self.assertEqual(report['focusedFeatures']['cells'], 38)
        self.assertFalse(report['realReviewAccuracyMeasured'])
        self.assertFalse(report['independentlyVerified'])
        self.assertEqual(len(report['datasetFingerprint']), 64)

    def test_reported_expectation_does_not_override_observed_clause(self):
        first = rule_votes('과제 적다길래 들었는데 매주 제출함.', 'assignment')[0]
        second = rule_votes('과제는 많다고 알려졌지만 수강해보니 적었습니다.', 'assignment')[0]
        self.assertEqual([v['value'] for v in first], [.9])
        self.assertEqual([v['value'] for v in second], [.1])
        self.assertEqual(rule_votes('과제 많다길래 들었는데 시험은 쉬웠어요.', 'assignment')[0], [])

    def test_source_quotes_remain_exact_even_with_inherited_topic(self):
        text = '과제 적다길래 들었는데 매주 제출함.'
        for quote, _ in review_contexts(text, 'assignment'):
            self.assertIn(quote, text)

    def test_unsafe_contexts_are_shared_with_model_and_do_not_become_fact(self):
        texts = ['과제 많나요?', '과제가 적다는 건 아닙니다.', '발표 자료가 포털에 올라와 있어요.',
                 '다른 분반은 과제가 적다고 해요.', '과제 정말 없네요 ㅋㅋ 매주 제출하느라 밤샜는데요.']
        for text in texts:
            relevant = [(feature, list(review_contexts(text, feature))) for feature in FEATURES]
            self.assertTrue(any(contexts for _, contexts in relevant))
            for feature, contexts in relevant:
                if contexts:
                    self.assertTrue(all(blocked for _, blocked in contexts), text)
                    self.assertEqual(rule_votes(text, feature)[0], [])

    def test_combined_teamwork_presentation_is_not_misrepresented_as_no_activity(self):
        profile = analyze_reviews([{'id':'authored-only', 'sectionId':'ds-A',
            'text':'팀플은 없고 개인 발표는 한 번 있습니다.'}], CATALOG)['profiles']['ds-A']
        self.assertEqual(profile['featureProfiles']['teamwork']['status'], 'mixed')
        self.assertIsNone(profile['features']['teamwork'])

    def test_quantity_helpers_do_not_override_negated_counts(self):
        for text, feature in [('과제는 0개는 아니에요.', 'assignment'),
                              ('과제는 한 학기에 두 번만 있는 건 아닙니다.', 'assignment'),
                              ('발표 한 번인 건 아니에요.', 'teamwork')]:
            self.assertEqual(rule_votes(text, feature)[0], [], text)

    @unittest.skipUnless(HAS_VEC, 'optional sqlite-vec not installed')
    def test_complete_realistic_api_flow_with_explicit_fake_model(self):
        (ROOT / 'artifacts').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'artifacts') as folder:
            with patch('backend.app.main.fetch_academic', side_effect=AssertionError('no school calls')):
                report = check(Path(folder)/'synthetic-review-realistic-test.sqlite3', embedder=FakeEmbedder())
        self.assertEqual(len(report['scenarios']), 13)
        self.assertFalse(report['realCpuModelUsed'])
        self.assertTrue(report['databaseRestartCacheVerified'])


@unittest.skipUnless(HAS_VEC and os.environ.get('SSU_RUN_MODEL_TESTS') == '1', 'actual CPU model + vector opt-in')
class RealisticReviewCpuTests(unittest.TestCase):
    def test_actual_cpu_analysis_storage_evidence_and_13_scenarios(self):
        (ROOT / 'artifacts').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / 'artifacts') as folder:
            report = check(Path(folder)/'synthetic-review-realistic-cpu.sqlite3')
        self.assertTrue(report['realCpuModelUsed'])
        self.assertEqual((report['reviewCount'], report['dimension']), (80, 384))
        self.assertGreater(report['sentenceCount'], 80)


if __name__ == '__main__': unittest.main()
