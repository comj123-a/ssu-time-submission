"""Semantic-first regression tests. All text is authored, not private review data."""
from copy import deepcopy
import os
import unittest
from unittest.mock import Mock, patch

from backend.app.engine import recommend
from backend.app.reviews import analyze_reviews, apply_profiles, review_votes, rule_votes
from backend.app.review_embeddings import EmbeddingUnavailable, SbertEmbedder
from backend.app.sample_data import CATALOG


class SemanticPrimaryTests(unittest.TestCase):
    def test_topic_name_alone_cannot_establish_quantity(self):
        model = object.__new__(SbertEmbedder)
        with patch.object(model,'vector',side_effect=AssertionError('no substantive claim')):
            for text,feature in [('보고서','assignment'),('과제는','assignment'),('조원','teamwork')]:
                self.assertEqual(model.vote(text,feature),[])

    def model(self, callback):
        model = Mock(spec=['vote','model_name','model_revision'])
        model.model_name = 'fictional-semantic-test'
        model.model_revision = 'fictional-semantic-v1'
        model.vote.side_effect = callback
        return model

    @staticmethod
    def vote(text, value):
        return [{'value':value,'quote':text.rstrip('.'),'method':'sbert','similarity':.8,'margin':.15}]

    def test_model_runs_even_when_rules_already_match(self):
        text = '과제가 많아요.'
        model = self.model(lambda t,f:self.vote(t,.9))
        result = analyze_reviews([{'id':'r','sectionId':'ds-A','text':text}],CATALOG,
                                 analyzer='sbert-hybrid',embedder=model)
        model.vote.assert_called_once_with(text,'assignment')
        profile = result['profiles']['ds-A']['featureProfiles']['assignment']
        self.assertEqual(profile['evidence'][0]['method'],'sbert')
        self.assertEqual(result['meta']['embeddingEvidenceCount'],1)
        self.assertEqual(result['meta']['ruleEvidenceCount'],0)

    def test_implicit_topic_can_change_recommendation_and_saved_score_inputs(self):
        low,high = '제출할 작업이 드물어 여유로웠어요.','보고서 마감 때문에 주말을 다 썼어요.'
        model = self.model(lambda t,f:self.vote(t,.1 if t==low else .9) if f=='assignment' else [])
        catalog = deepcopy(CATALOG[:1])
        catalog[0]['sections'] = catalog[0]['sections'][:2]
        for s in catalog[0]['sections']:
            s['meetings'] = [{'day':0,'start':540,'end':615}]
        def run(texts,wanted):
            rows = [{'id':str(i),'sectionId':s['id'],'text':text}
                    for i,(s,text) in enumerate(zip(catalog[0]['sections'],texts))]
            analysis = analyze_reviews(rows,catalog,analyzer='sbert-hybrid',embedder=model)
            return recommend({'courseIds':[catalog[0]['id']],'preferences':{'priority':'taste',
                'targets':{'assignment':{'value':wanted,'weight':3}}}},apply_profiles(catalog,analysis))['plans'][0]
        self.assertFalse(rule_votes(low,'assignment')[0])
        a,b,c = run([low,high],.15),run([low,high],.85),run([high,low],.15)
        self.assertEqual((a['id'],b['id'],c['id']),('ds-A','ds-B','ds-B'))
        self.assertEqual(a['sections'][0]['fit'],95)
        self.assertEqual(a['sections'][0]['matches'][0]['importance'],3)
        self.assertGreater(a['score'],0)

    def test_explicit_negation_corrects_wrong_model_direction(self):
        text = '과제가 많지는 않아요.'
        model = self.model(lambda t,f:self.vote(t,.9))
        votes,_ = review_votes(text,'assignment',analyzer='sbert-hybrid',embedder=model)
        self.assertEqual(votes[0]['value'],.1)
        self.assertEqual(votes[0]['correction'],'explicit-rule-polarity')
        self.assertEqual(votes[0]['semanticValue'],.9)

    def test_uncertain_claims_do_not_reach_model_and_conflicts_are_preserved(self):
        model = self.model(lambda t,f:self.vote(t,.9))
        for text in ['과제가 많다고 들었어요.','과제 많나요?','다른 분반은 과제가 많다고 해요.']:
            votes,_ = review_votes(text,'assignment',analyzer='sbert-hybrid',embedder=model)
            self.assertEqual(votes,[])
        model.vote.assert_not_called()
        text = '과제가 적어요. 하지만 과제가 많아요.'
        votes,_ = review_votes(text,'assignment',analyzer='sbert-hybrid',embedder=model)
        self.assertEqual({v['value'] for v in votes},{.1,.9})

    def test_model_failure_is_not_silently_replaced_with_rules(self):
        model = self.model(lambda *_: (_ for _ in ()).throw(EmbeddingUnavailable('test failure')))
        with self.assertRaises(EmbeddingUnavailable):
            review_votes('과제가 많아요.','assignment',analyzer='sbert-hybrid',embedder=model)

    def test_evidence_counts_include_all_reviews_not_only_displayed_three(self):
        rows = [{'id':str(i),'sectionId':'ds-A','text':f'과제가 많아요. 회차 {i}'}
                for i in range(5)]
        model = self.model(lambda t,f:self.vote('과제가 많아요.',.9) if f=='assignment' else [])
        a = analyze_reviews(rows,CATALOG,analyzer='sbert-hybrid',embedder=model)
        self.assertEqual(a['meta']['embeddingEvidenceCount'],5)
        self.assertEqual(len(a['profiles']['ds-A']['featureProfiles']['assignment']['evidence']),3)

    def test_model_cannot_invent_a_quote_or_leak_another_topic(self):
        model = self.model(lambda t,f:self.vote('존재하지 않는 원문',.9))
        votes,_ = review_votes('과제가 많아요.','assignment',analyzer='sbert-hybrid',embedder=model)
        self.assertEqual(votes[0]['method'],'rules')
        self.assertEqual(votes[0]['fallback'],'semantic-abstention')


@unittest.skipUnless(os.environ.get('SSU_RUN_MODEL_TESTS')=='1','actual CPU model opt-in')
class SemanticPrimaryCpuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend.app.review_embeddings import get_embedder
        cls.model = get_embedder()

    def test_actual_implicit_meaning_changes_section_ranking(self):
        low = '제출할 작업이 드물어 여유로웠어요.'
        high = '보고서 마감 때문에 주말을 다 썼어요.'
        catalog = deepcopy(CATALOG[:1])
        catalog[0]['sections'] = catalog[0]['sections'][:2]
        for s in catalog[0]['sections']:
            s['meetings'] = [{'day':0,'start':540,'end':615}]
        rows = [{'id':str(i),'sectionId':s['id'],'text':text}
                for i,(s,text) in enumerate(zip(catalog[0]['sections'],[low,high]))]
        a = analyze_reviews(rows,catalog,analyzer='sbert-hybrid',embedder=self.model)
        self.assertGreater(a['meta']['modelEvidenceCount'],0)
        self.assertEqual([s['features']['assignment'] for s in apply_profiles(catalog,a)[0]['sections']],[.1,.9])
        for wanted,section in [(.15,'ds-A'),(.85,'ds-B')]:
            result = recommend({'courseIds':[catalog[0]['id']],'preferences':{'priority':'taste',
                'targets':{'assignment':{'value':wanted,'weight':3}}}},apply_profiles(catalog,a))
            self.assertEqual(result['plans'][0]['id'],section)


if __name__ == '__main__': unittest.main()
