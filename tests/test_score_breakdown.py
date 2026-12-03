"""Check the score shown to users against the actual selected-plan calculation."""
import unittest
from scripts.check_recommendation_preferences import catalog,request
from backend.app.journey import recommend_journey


class ScoreBreakdownTests(unittest.TestCase):
    def test_displayed_contributions_sum_to_actual_score_for_each_priority(self):
        for priority,expected in [('balanced',[45,25,15,10,5]),('taste',[70,10,10,5,5]),('lifestyle',[20,45,20,10,5])]:
            req=request({'assignment':{'value':.15,'weight':3}})
            req['preferences']['priority']=priority
            plans=recommend_journey(req,catalog(),19,solver='legacy')['plans']
            self.assertTrue(plans)
            for p in plans:
                b=p['scoreBreakdown']
                self.assertEqual([c['weight'] for c in b['components']],expected)
                self.assertEqual(b['total'],p['score'])
                self.assertAlmostEqual(sum(c['weight'] for c in b['components']),100)
                self.assertLessEqual(abs(sum(c['contribution'] for c in b['components'])-p['score']),.50001)
                self.assertFalse(b['isProbability'])

    def test_no_review_evidence_displays_actual_balanced_fallback_not_requested_taste_weights(self):
        courses=catalog()
        for s in courses[0]['sections']:s['features']=None
        req=request({'assignment':{'value':.15,'weight':3}});req['preferences']['priority']='taste'
        p=recommend_journey(req,courses,19,solver='legacy')['plans'][0]
        b=p['scoreBreakdown']
        self.assertEqual(b['requestedPriority'],'taste');self.assertEqual(b['appliedPriority'],'balanced')
        self.assertEqual(b['components'][0]['weight'],45)
        self.assertEqual(b['evidenceCoverage'],0)

    def test_saved_plan_validation_reproduces_breakdown(self):
        req=request({'assignment':{'value':.85,'weight':1}})
        p=recommend_journey(req,catalog(),19,solver='legacy')['plans'][0]
        restored=recommend_journey(req,catalog(),19,validated_plan_id=p['id'])['plans'][0]
        self.assertEqual(restored['scoreBreakdown'],p['scoreBreakdown'])


if __name__=='__main__':unittest.main()
