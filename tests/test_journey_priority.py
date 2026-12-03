"""Small fictional timetable trade-offs only; no real reviews or school requests."""
from copy import deepcopy
import unittest
from backend.app.journey import recommend_journey
from backend.app.main import JourneyRequest


def fixture():
    def section(identifier, day, start, assignment):
        return {'id':identifier,'professor':'가상 교수 '+identifier,'division':identifier,
            'meetings':[{'day':day,'start':start,'end':start+60}],
            'features':{'assignment':assignment},'featureSource':'synthetic-manual-values'}
    return [
        {'id':'fixed','code':'FAKE1','name':'가상 고정 수업','credits':3,'category':'전공필수','eligible':True,
            'sections':[section('fixed-section',0,540,.1)]},
        {'id':'choice','code':'FAKE2','name':'가상 선택 수업','credits':3,'category':'전공선택','eligible':True,
            'sections':[section('low-work',1,540,.1),section('compact-day',0,630,.9)]},
    ]


def payload(priority='balanced', **preferences):
    return JourneyRequest.model_validate({
        'courseIds':['fixed','choice'],'goalCredits':6,'general':{'autoAdd':False},
        'preferences':{'priority':priority,'targets':{'assignment':{'value':.15,'weight':3}},
            'preferredFreeDays':[1], **preferences},
    }).model_dump()


class PriorityTests(unittest.TestCase):
    def test_global_taste_and_lifestyle_priorities_change_first_winner(self):
        # A lifestyle priority may magnify an explicit attendance preference,
        # not silently invent "compact" when distribution is indifferent.
        taste=recommend_journey({**payload('taste',preferredFreeDays=[]),'distribution':'compact'},fixture(),18)
        lifestyle=recommend_journey({**payload('lifestyle',preferredFreeDays=[]),'distribution':'compact'},fixture(),18)
        self.assertIn('low-work',taste['plans'][0]['id'])
        self.assertIn('compact-day',lifestyle['plans'][0]['id'])
        self.assertEqual(taste['meta']['priorityApplied'],'taste')
        self.assertEqual(lifestyle['meta']['priorityApplied'],'lifestyle')
        self.assertEqual(taste['plans'][0]['title'],'수업 취향 중심')
        self.assertEqual(lifestyle['plans'][0]['title'],'공강·시간 중심')

    def test_hard_constraints_and_required_courses_cannot_be_traded_away(self):
        result=recommend_journey(payload('taste',hardFreeDays=[1]),fixture(),18)
        for plan in result['plans']:
            self.assertEqual({s['courseId'] for s in plan['sections']},{'fixed','choice'})
            self.assertEqual(plan['credits'],6)
            self.assertFalse(any(m['day']==1 for s in plan['sections'] for m in s['meetings']))

    def test_missing_evidence_falls_back_without_claiming_taste_winner(self):
        catalog=fixture()
        for c in catalog:
            for s in c['sections']: s['features']=None
        result=recommend_journey(payload('taste'),catalog,18)
        self.assertFalse(result['meta']['tasteEvidenceAvailable'])
        self.assertEqual(result['meta']['priorityRequested'],'taste')
        self.assertEqual(result['meta']['priorityApplied'],'balanced')
        self.assertEqual(result['plans'][0]['title'],'균형형')
        for p in result['plans']:
            self.assertEqual(p['summary']['tasteEvidenceStatus'],'missing')
            self.assertFalse(any('선호 반영' in x for x in p['summary']['highlights']))
            self.assertFalse(any('적합도' in x or '점' in x for x in p['tradeoffs']))

    def test_indifferent_taste_and_zero_weight_are_not_evidence(self):
        for targets in ({'assignment':{'value':None,'weight':3}}, {'assignment':{'value':.15,'weight':0}}):
            result=recommend_journey(payload('taste',targets=targets),fixture(),18)
            self.assertFalse(result['meta']['tasteEvidenceAvailable'])
            self.assertTrue(all(p['summary']['tasteEvidenceStatus']=='indifferent' for p in result['plans']))

    def test_summaries_use_measured_free_days_and_real_mismatches(self):
        result=recommend_journey(payload('taste'),fixture(),18)
        first=result['plans'][0]
        second=next(p for p in result['plans'] if 'compact-day' in p['id'])
        self.assertIn('화요일 공강',second['summary']['highlights'])
        self.assertTrue(any('가상 선택 수업: 과제' in x for x in second['summary']['compromises']))
        self.assertIn('화요일은 수업이 있어요',first['summary']['compromises'])
        self.assertIn('첫 번째 안보다 등교 1일 줄임',second['summary']['comparison'])
        self.assertEqual(len({p['id'] for p in result['plans']}),len(result['plans']))
        self.assertLessEqual(len(result['plans']),3)

    def test_inputs_are_preserved_and_same_winners_not_fabricated(self):
        catalog=fixture(); request=payload()
        before_catalog,before_request=deepcopy(catalog),deepcopy(request)
        result=recommend_journey(request,catalog,18)
        self.assertEqual(catalog,before_catalog);self.assertEqual(request,before_request)
        self.assertTrue(result['meta']['fewerPlansReason'])
        for p in result['plans']:
            self.assertLessEqual(len(p['summary']['highlights']),3)
            self.assertLessEqual(len(p['summary']['compromises']),3)
            self.assertLessEqual(len(p['summary']['comparison']),2)
        self.assertFalse(any(p['kind']=='time' for p in result['plans']))

    def test_infeasible_reviewed_section_cannot_enable_taste_priority(self):
        catalog=fixture()
        for c in catalog:
            for s in c['sections']:s['features']=None
        impossible=deepcopy(catalog[1]['sections'][0])
        impossible.update(id='reviewed-but-conflicting',features={'assignment':.1},
            meetings=deepcopy(catalog[0]['sections'][0]['meetings']))
        catalog[1]['sections'].append(impossible)
        taste=recommend_journey(payload('taste',timeMode='late'),catalog,18)
        balanced=recommend_journey(payload('balanced',timeMode='late'),catalog,18)
        self.assertEqual(taste['meta']['priorityApplied'],'balanced')
        self.assertFalse(taste['meta']['tasteEvidenceAvailable'])
        self.assertEqual([p['id'] for p in taste['plans']],[p['id'] for p in balanced['plans']])
        self.assertEqual([p['score'] for p in taste['plans']],[p['score'] for p in balanced['plans']])
        self.assertTrue(all(p['metrics']['observedFit'] is None for p in taste['plans']))

    def test_partial_evidence_has_separate_observed_fit_and_missing_summary(self):
        catalog=fixture()
        for c in catalog:
            for s in c['sections']:s['features']={'assignment':.1,'teamwork':None}
        request=payload('taste',targets={'assignment':{'value':.15,'weight':3},
            'teamwork':{'value':.15,'weight':3}})
        result=recommend_journey(request,catalog,18)
        for plan in result['plans']:
            self.assertEqual(plan['metrics']['fit'],72)
            self.assertEqual(plan['metrics']['observedFit'],95)
            self.assertEqual(plan['metrics']['evidenceCoverage'],50)
            self.assertEqual(plan['metrics']['knownMatchCount'],2)
            self.assertEqual(plan['metrics']['activeMatchCount'],4)
            self.assertEqual(plan['summary']['tasteEvidenceStatus'],'partial')
            self.assertIn('일부 수업 취향은 강의평 근거 부족',plan['summary']['compromises'])

    def test_no_active_targets_have_no_observed_fit_even_when_features_exist(self):
        result=recommend_journey(payload('taste',targets={}),fixture(),18)
        for plan in result['plans']:
            self.assertIsNone(plan['metrics']['observedFit'])
            self.assertEqual(plan['metrics']['knownMatchCount'],0)
            self.assertEqual(plan['metrics']['activeMatchCount'],0)
            self.assertEqual(plan['metrics']['missingEvidence'],[])

    def test_reviewed_shortfall_plan_cannot_enable_taste_for_full_credit_plans(self):
        catalog=fixture()[:1];catalog[0]['sections'][0]['features']=None
        for cid,credit,value in (('known-small',2,.1),('unknown-full',3,None)):
            c=deepcopy(catalog[0]);c.update(id=cid,name='가상 교양 '+cid,credits=credit,category='교양선택')
            c['sections'][0].update(id=cid,features={'assignment':value},
                meetings=[{'day':1,'start':540,'end':600}])
            catalog.append(c)
        request=payload('taste');request['courseIds']=['fixed'];request['general']['autoAdd']=True
        result=recommend_journey(request,catalog,18)
        self.assertTrue(result['meta']['goalMatched']);self.assertFalse(result['meta']['tasteEvidenceAvailable'])
        self.assertEqual(result['meta']['priorityApplied'],'balanced')
        self.assertTrue(all(p['addedCourseIds']==['unknown-full'] for p in result['plans']))


if __name__=='__main__': unittest.main()
