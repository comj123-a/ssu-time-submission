from copy import deepcopy
import json
from pathlib import Path
import unittest
from scripts.check_review_split import check_split


class ReviewSplitTests(unittest.TestCase):
    def setUp(self):
        self.dev=json.loads((Path(__file__).resolve().parents[1]/'data/examples/review-labels.json').read_text(encoding='utf-8'))
        self.test=deepcopy(self.dev);self.test['split']='test'
        self.test['cases']=self.test['cases'][:1]
        self.test['cases'][0].update(id='different',group='another-anonymous-group',text='출석은 엄격하고 수업 분위기는 차분합니다.')
    def test_disjoint_file_counts_do_not_emit_text_ids_or_groups(self):
        report=check_split(self.dev,self.test);self.assertTrue(report['ok'])
        self.assertNotIn(self.test['cases'][0]['text'],json.dumps(report,ensure_ascii=False))
        self.assertNotIn('another-anonymous-group',json.dumps(report))
    def test_same_group_blocks_even_different_text(self):
        self.test['cases'][0]['group']=self.dev['cases'][0]['group']
        report=check_split(self.dev,self.test);self.assertFalse(report['ok']);self.assertEqual(report['overlappingGroups'],1)
    def test_normalized_duplicate_blocks_even_other_group(self):
        self.test['cases'][0]['text']='과제가 적어요! 시험은 보통입니다...'
        report=check_split(self.dev,self.test);self.assertFalse(report['ok']);self.assertEqual(report['normalizedExactTexts'],1)
    def test_near_copy_candidate_flagged_but_not_claimed_semantic_detection(self):
        self.dev['cases']=self.dev['cases'][:1]
        self.dev['cases'][0]['text']='과제는 매주 제출하지만 분량이 적고 팀플 발표는 학기 중 한 번만 진행하는 수업입니다'
        self.test['cases'][0]['text']=self.dev['cases'][0]['text']+'요'
        report=check_split(self.dev,self.test);self.assertFalse(report['ok']);self.assertEqual(report['nearDuplicatePairs'],1)
    def test_wrong_splits_kind_and_nan_threshold_rejected(self):
        for change in ('split','kind','threshold'):
            test=deepcopy(self.test)
            if change=='split':test['split']='dev'
            elif change=='kind':test.update(datasetKind='independent-labeled',annotators=2,adjudicated=True)
            with self.subTest(change=change),self.assertRaises(ValueError):
                check_split(self.dev,test,threshold=float('nan') if change=='threshold' else .85)


if __name__=='__main__':unittest.main()
