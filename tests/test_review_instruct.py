"""Meaning is decided by the model. These test contracts, isolation and scoring."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from backend.app.review_instruct import (InstructExtractor, InstructUnavailable,
    validate_claims, source_spans, fingerprint, MODEL)
from backend.app.review_embeddings import SbertEmbedder
from backend.app.reviews import analyze_reviews, review_votes
from backend.app.sample_data import CATALOG


def claim(feature='assignment', level='low', evidence=None, **changes):
    return dict(attribute=feature, evidence=evidence or [1], scope='overall',
                certainty='asserted', level=level, **changes)


def response(data, finish='stop'):
    return {'model':MODEL,'system_fingerprint':'b12125-fictional',
            'choices':[{'finish_reason':finish,'message':{'content':json.dumps(data)}}]}


def verdict(supported):
    return response({'assessment':'검증용 원문 근거 설명','supported':supported})


class InstructContractTests(unittest.TestCase):
    def test_source_offsets_preserve_all_sentences_and_full_context(self):
        text='처음 생각.\n실제 경험은 반대였다! 마지막 조건?'
        spans=source_spans(text)
        self.assertEqual([text[a:b].strip() for a,b in spans],
                         ['처음 생각.','실제 경험은 반대였다!','마지막 조건?'])
        claims=validate_claims({'claims':[claim(evidence=[1,3])]},text)
        self.assertEqual(claims[0]['quote'],text)

    def test_out_of_source_ids_and_schema_failure_rejected(self):
        for bad in [[], {'claims':[claim(evidence=[2])]}, {'claims':[claim(evidence=[True])]},
                    {'claims':[claim(evidence=[1,1])]}, {'claims':[], 'extra':True}]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                validate_claims(bad,'임의의 원문')

    def test_local_request_never_uses_configurable_external_url(self):
        from backend.app.review_instruct import endpoint
        with patch.dict('os.environ',{'SSU_REVIEW_LLM_PORT':'8772','HTTP_PROXY':'http://example.invalid'}):
            self.assertEqual(endpoint(),'http://127.0.0.1:8772')
        with patch.dict('os.environ',{'SSU_REVIEW_LLM_PORT':'http://example.invalid'}):
            with self.assertRaises((ValueError,InstructUnavailable)):endpoint()

    def test_model_rejection_is_not_replaced_by_a_rule_or_relabel(self):
        with tempfile.TemporaryDirectory() as folder:
            model=InstructExtractor(Path(folder)/'cache.sqlite3')
            with patch('backend.app.review_instruct.request',side_effect=[
                    response({'claims':[claim(level='high')]}),verdict(False)]) as call:
                self.assertEqual(model.vote('과제가 적어요.','assignment'),[])
                self.assertTrue(model.mentioned('과제가 적어요.','assignment'))
                self.assertEqual(call.call_count,2)

    def test_partial_uncertain_unknown_are_not_scored(self):
        rows=[{**claim(),'scope':'partial'}, {**claim('exam'),'certainty':'uncertain'},
              claim('difficulty','unknown')]
        with tempfile.TemporaryDirectory() as folder:
            model=InstructExtractor(Path(folder)/'cache.sqlite3')
            with patch('backend.app.review_instruct.request',return_value=response({'claims':rows})) as call:
                for f in ('assignment','exam','difficulty'):
                    self.assertEqual(model.vote('원문 전체','%s'%f),[])
                self.assertEqual(call.call_count,1)

    def test_source_ids_generate_verbatim_quotes_without_model_copying(self):
        text='다른 문장. 제출물이 적다!'
        with tempfile.TemporaryDirectory() as folder:
            model=InstructExtractor(Path(folder)/'cache.sqlite3')
            with patch('backend.app.review_instruct.request',side_effect=[
                    response({'claims':[claim(evidence=[2])]}),verdict(True)]):
                vote=model.vote(text,'assignment')[0]
                self.assertEqual(vote['quote'],'제출물이 적다!')
                self.assertEqual(vote['method'],'llm')

    def test_persisted_model_and_prompt_keyed_cache_avoids_repeat_inference(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'cache.sqlite3'
            with patch('backend.app.review_instruct.request',side_effect=[
                    response({'claims':[claim()]}),verdict(True)]):
                first=InstructExtractor(path).extract('원문 전체')
            with patch('backend.app.review_instruct.request',side_effect=AssertionError('no repeat')):
                self.assertEqual(InstructExtractor(path).extract('원문 전체'),first)
            with patch('backend.app.review_instruct.SYSTEM','different task'):
                with patch('backend.app.review_instruct.request',return_value=response({'claims':[]})) as call:
                    self.assertEqual(InstructExtractor(path).extract('원문 전체'),[])
                    call.assert_called_once()

    def test_incomplete_and_invalid_verifications_fail_without_cache_success(self):
        for bad in [response({'assessment':'설명','supported':True},'length'),response({}),
                    response({'assessment':'설명','supported':'true'})]:
            with self.subTest(bad=bad),tempfile.TemporaryDirectory() as folder:
                model=InstructExtractor(Path(folder)/'cache.sqlite3')
                with patch('backend.app.review_instruct.request',side_effect=[response({'claims':[claim()]}),bad]):
                    with self.assertRaises(InstructUnavailable):model.extract('원문')

    def test_full_review_branch_never_calls_regex_rules_or_legacy_nli(self):
        with tempfile.TemporaryDirectory() as folder:
            model=object.__new__(SbertEmbedder)
            model.whole_review_required=True
            model.extractor=InstructExtractor(Path(folder)/'cache.sqlite3')
            with patch('backend.app.review_instruct.request',side_effect=[
                    response({'claims':[claim()]}),verdict(True)]), \
                 patch('backend.app.reviews.rule_votes',side_effect=AssertionError('rules prohibited')), \
                 patch.object(model,'grounding',side_effect=AssertionError('NLI prohibited')):
                votes,mentioned=review_votes('어떤 새 표현도 모델에 전달','assignment',analyzer='sbert-hybrid',embedder=model)
                self.assertTrue(mentioned)
                self.assertEqual(votes[0]['method'],'llm')

    def test_conflicting_verified_claims_stay_mixed_in_recommendation_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            model=object.__new__(SbertEmbedder)
            model.whole_review_required=True
            model.grounding_required=False
            model.extractor=InstructExtractor(Path(folder)/'cache.sqlite3')
            model.model_revision='test-embedding'
            with patch('backend.app.review_instruct.request',side_effect=[
                    response({'claims':[claim(level='low'),claim(level='high')]}),verdict(True),verdict(True)]), \
                 patch.object(SbertEmbedder,'analysis_revision',property(lambda _:fingerprint())):
                analysis=analyze_reviews([{'id':'r','sectionId':'ds-A','text':'원문 전체'}],
                    CATALOG,analyzer='sbert-hybrid',embedder=model)
            p=analysis['profiles']['ds-A']['featureProfiles']['assignment']
            self.assertEqual(p['status'],'mixed')
            self.assertIsNone(p['value'])
            self.assertEqual(analysis['meta']['ruleEvidenceCount'],0)


if __name__=='__main__':unittest.main()
