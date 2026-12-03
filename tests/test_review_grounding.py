"""Grounded inference contracts. Authored cases; no captured reviews or school data."""
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from backend.app.review_grounding import choose_level,GroundingUnavailable,grounding_status,LocalGrounding
from backend.app.review_embeddings import analysis_revision
from backend.app.reviews import claim_contexts,review_votes,analyze_reviews
from backend.app.sample_data import CATALOG


class GroundingPolicyTests(unittest.TestCase):
    def test_all_neutral_is_unknown_not_the_best_of_three(self):
        self.assertIsNone(choose_level([[.1,.85,.05],[.2,.75,.05],[.15,.8,.05]]))

    def test_two_high_entailments_are_not_arbitrarily_resolved(self):
        self.assertIsNone(choose_level([[.92,.05,.03],[.05,.9,.05],[.96,.02,.02]]))

    def test_only_a_distinct_supported_claim_gets_a_level(self):
        self.assertEqual(choose_level([[.01,.04,.95],[.1,.8,.1],[.96,.03,.01]]),2)
        for p in [[],[[math.nan,0,0]]*3,[[1.1,0,0]]*3]:
            with self.assertRaises(GroundingUnavailable):choose_level(p)

    def test_source_clauses_keep_their_parent_and_compound_attribute(self):
        text='설명은 차분하고, 시험 난이도는 높았습니다.'
        spans=list(claim_contexts(text))
        self.assertIn(('시험 난이도는 높았습니다.',text),spans)
        self.assertTrue(all(c in text and parent in text for c,parent in spans))
        self.assertFalse(any(c.endswith('시험') for c,_ in spans))

    def test_model_abstention_cannot_be_overridden_by_a_rule_match(self):
        class Model:
            grounding_required=True
            def vote(self,*_):return []
        votes,mentioned=review_votes('과제가 많아요.','assignment',analyzer='sbert-hybrid',embedder=Model())
        self.assertTrue(mentioned)
        self.assertEqual(votes,[])

    def test_classifier_revision_changes_analysis_not_raw_embedding_identity(self):
        with patch('backend.app.review_embeddings.grounding_status',return_value={'revision':'a','policy':'fixed'}):
            a=analysis_revision('same-embedding')
        with patch('backend.app.review_embeddings.grounding_status',return_value={'revision':'b','policy':'fixed'}):
            b=analysis_revision('same-embedding')
        self.assertNotEqual(a,b)

    def test_missing_classifier_refuses_to_load_without_downloading(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,{'SSU_GROUNDING_MODEL_PATH':temp}):
            self.assertFalse(grounding_status()['ready'])
            with self.assertRaises(GroundingUnavailable):LocalGrounding()

    def test_cache_keys_do_not_contain_source_text(self):
        model=object.__new__(LocalGrounding);model.revision='fictional'
        a=model.key('PRIVATE_TEST_ONLY','hypothesis')
        self.assertEqual(len(a),64)
        self.assertNotIn('PRIVATE_TEST_ONLY',a)
        self.assertNotEqual(a,model.key('different source','hypothesis'))


@unittest.skipUnless(os.environ.get('SSU_RUN_MODEL_TESTS')=='1','actual CPU model opt-in')
class GroundingCpuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend.app.review_embeddings import get_embedder
        cls.model=get_embedder()

    def profile(self,text):
        return analyze_reviews([{'id':'authored','sectionId':'ds-A','text':text}],CATALOG,
            analyzer='sbert-hybrid',embedder=self.model)['profiles']['ds-A']['features']

    def test_difficult_exam_is_not_easy_or_a_team_project(self):
        p=self.profile('시험 난이도는 어려웠어요.')
        self.assertEqual(p['exam'],.9)
        self.assertIsNone(p['assignment'])
        self.assertIsNone(p['teamwork'])
        self.assertIsNone(p['atmosphere'])

    def test_study_advice_uncertainty_and_satisfaction_do_not_create_attributes(self):
        for text,feature in [
            ('중간고사를 준비할 때 교재의 연습 문제를 풀었습니다.','exam'),
            ('영어로 적힌 선택지가 헷갈릴 수도 있습니다.','exam'),
            ('강의가 마음에 들었고 만족했습니다.','atmosphere'),
            ('학점은 안 후한 편입니다.','grading'),
            ('과제는 한 학기에 손에 꼽을 정도예요.','assignment'),
            ('중간고사에는 계산 문제, 기말고사에는 서술 문제가 나왔어요.','exam'),
            ('강의평가 내용을 반영하시는 것 같아 좋습니다.','difficulty'),
        ]:
            with self.subTest(feature=feature):
                self.assertIsNone(self.profile(text)[feature])

    def test_authors_assessments_keep_their_attribution_and_disagreement(self):
        reviews=[{'id':'a','sectionId':'ds-A','text':'제 기준으로 과제가 적어요.'},
                 {'id':'b','sectionId':'ds-A','text':'저는 과제가 많다고 느꼈어요.'}]
        result=analyze_reviews(reviews,CATALOG,analyzer='sbert-hybrid',embedder=self.model)
        feature=result['profiles']['ds-A']['featureProfiles']['assignment']
        self.assertEqual(feature['status'],'mixed')
        self.assertIsNone(feature['value'])
        self.assertEqual(feature['support'],2)
        for text in ['다른 사람은 과제가 많다고 느꼈다.','과제가 많은지는 모르겠어요.']:
            self.assertIsNone(self.profile(text)['assignment'])

    def test_direct_level_controls_do_not_confuse_easy_with_medium(self):
        for feature,text,value in [
            ('exam','시험이 쉬워요.',.1),('exam','시험 부담은 보통이에요.',.5),
            ('exam','시험이 어려워요.',.9),('teamwork','팀플이 없어요.',.1),
            ('teamwork','팀플은 한 번 했어요.',.5),('teamwork','팀플이 많아요.',.9),
        ]:
            with self.subTest(feature=feature,text=text):
                self.assertEqual(self.profile(text)[feature],value)


if __name__=='__main__':unittest.main()
