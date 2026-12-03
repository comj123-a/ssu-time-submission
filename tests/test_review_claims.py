"""Authored argument-binding regressions. No supplied/private review text."""
import os
import unittest
from backend.app.review_claims import eligible_claim
from backend.app.reviews import claim_contexts,review_votes,analyze_reviews
from backend.app.sample_data import CATALOG


class ClaimBindingTests(unittest.TestCase):
    def test_quality_or_feasibility_does_not_establish_assignment_quantity(self):
        for text in ['숙제의 구성이 깔끔하다.','과제는 충분히 해결할 수 있다.','과제를 잘 만드신다.']:
            self.assertFalse(eligible_claim(text,'assignment'))
        for text in ['과제가 산더미처럼 쌓인다.','보고서 마감 때문에 밤을 새웠다.','제출할 작업이 드물다.']:
            self.assertTrue(eligible_claim(text,'assignment'))

    def test_missing_one_task_type_does_not_mean_few_total_assignments(self):
        for text in ['프로그래밍 과제는 없다.','코딩 과제가 많지 않다.','실습 과제는 적다.']:
            self.assertFalse(eligible_claim(text,'assignment'))

    def test_attribute_role_is_required_even_for_a_confident_model(self):
        for text in ['친절한 분이라 좋았다.','처음에는 낯설었지만 나중에는 만족했다.']:
            self.assertFalse(eligible_claim(text,'attendance'))
        self.assertFalse(eligible_claim('출석 번호에 따라 교재를 읽었다.','attendance'))
        self.assertFalse(eligible_claim('시험 대상은 모든 단원이다.','exam'))
        self.assertFalse(eligible_claim('내 성적은 높게 나왔다.','grading'))
        self.assertTrue(eligible_claim('출결 관리가 엄격하다.','attendance'))
        self.assertTrue(eligible_claim('성적을 넉넉하게 준다.','grading'))

    def test_coordinated_predicates_are_exact_spans_with_the_whole_parent(self):
        text='과제 형식은 깔끔하고 배운 지식은 많았다.'
        spans=list(claim_contexts(text))
        self.assertEqual(spans,[('과제 형식은 깔끔하고',text),('배운 지식은 많았다.',text)])
        self.assertTrue(all(c in text and p==text for c,p in spans))

    def test_an_observed_clause_cannot_erase_reported_attribution(self):
        text='과제가 많다고 들었는데 실제 제출물은 적었다.'
        spans=list(claim_contexts(text))
        self.assertTrue(spans)
        self.assertTrue(all('들었' not in c and p==text for c,p in spans))
        self.assertEqual(list(claim_contexts('과제가 적고 시험이 쉽다고 들었어요.')),[])

    def test_only_bounded_negative_grammar_can_bypass_model_abstention(self):
        class Model:
            grounding_required=True
            def vote(self,*_):return []
        yes,_=review_votes('과제도 많지 않게 낸다.','assignment',analyzer='sbert-hybrid',embedder=Model())
        self.assertEqual([(v['value'],v['method']) for v in yes],[(.1,'rules')])
        for text in ['과제가 많다.','코딩 과제는 많지 않다.','과제가 많지 않을 거예요.',
                     '과제가 많지 않기를 바란다.','과제가 많지 않다고 들었다.']:
            self.assertEqual(review_votes(text,'assignment',analyzer='sbert-hybrid',embedder=Model())[0],[],text)


@unittest.skipUnless(os.environ.get('SSU_RUN_MODEL_TESTS')=='1','actual CPU model opt-in')
class ClaimBindingCpuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend.app.review_embeddings import get_embedder
        cls.model=get_embedder()

    def profile(self,text):
        return analyze_reviews([dict(id='authored',sectionId='ds-A',text=text)],CATALOG,
            analyzer='sbert-hybrid',embedder=self.model)['profiles']['ds-A']

    def test_quality_scope_and_unrelated_clauses_do_not_invent_scores(self):
        for text,feature in [('과제 형식은 깔끔하고 배운 지식은 많았다.','assignment'),
            ('과제는 충분히 해결할 수 있지만 강의에 집중하는 건 힘들다.','assignment'),
            ('프로그래밍 과제는 없고 편하게 배웠다.','assignment'),
            ('친절한 분이며 강의력이 뛰어나다.','attendance'),
            ('시험 대상은 모든 단원이다.','exam')]:
            with self.subTest(feature=feature):self.assertIsNone(self.profile(text)['features'][feature])

    def test_explicit_exam_clause_survives_an_unrelated_style_dislike(self):
        p=self.profile('시험은 쉬웠고 수업 방식은 마음에 들지 않았다.')
        self.assertEqual(p['features']['exam'],.1)
        p=self.profile('과제는 많지 않게 내신다.')
        self.assertEqual(p['features']['assignment'],.1)
        self.assertEqual(p['featureProfiles']['assignment']['evidence'][0]['method'],'rules')
        p=self.profile('친절하시지만 설명을 이해하기 어렵다.')
        self.assertEqual(p['features']['difficulty'],.9)

    def test_past_team_activity_remains_evidence_after_clause_split(self):
        reviews=[dict(id='a',sectionId='ds-A',text='팀플이 없었다.'),
                 dict(id='b',sectionId='ds-A',text='과제는 적었고 팀플이 여러 번 있었다.')]
        profile=analyze_reviews(reviews,CATALOG,analyzer='sbert-hybrid',embedder=self.model)['profiles']['ds-A']
        self.assertEqual(profile['featureProfiles']['teamwork']['status'],'mixed')
        self.assertIsNone(profile['features']['teamwork'])

if __name__=='__main__':unittest.main()
