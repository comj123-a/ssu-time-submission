"""Run with python -m unittest discover -s tests -v; no web dependencies needed."""
from copy import deepcopy
import unittest

from backend.app.engine import (RecommendationError, conflicts, dominates, overlap,
                        pareto_front, pick_representatives, recommend, section_fit)
from backend.app.sample_data import CATALOG, DEFAULT_COURSES


def request(ids=None, **preferences):
    return {"courseIds": ids or DEFAULT_COURSES, "pins": {}, "preferences": {
        "targets": {"assignment": {"value": .1, "weight": 2},
                    "teamwork": {"value": .1, "weight": 2},
                    "exam": {"value": .1, "weight": 1}},
        "preferredFreeDays": [4], "timeMode": "early", "priority": "balanced",
        **preferences,
    }}


class EngineTests(unittest.TestCase):
    def test_half_open_time_conflict(self):
        a = {"day": 0, "start": 540, "end": 630}
        self.assertFalse(overlap(a, {"day": 0, "start": 630, "end": 720}))
        self.assertTrue(overlap(a, {"day": 0, "start": 600, "end": 690}))
        self.assertFalse(overlap(a, {"day": 1, "start": 540, "end": 630}))

    def test_all_selected_courses_and_no_collisions(self):
        result = recommend(request(), CATALOG)
        self.assertEqual(result["meta"]["status"], "complete")
        self.assertGreater(result["meta"]["candidateCount"], 0)
        self.assertGreaterEqual(len(result["plans"]), 2)
        for plan in result["plans"]:
            self.assertEqual({s["courseId"] for s in plan["sections"]}, set(DEFAULT_COURSES))
            self.assertEqual(len(plan["sections"]), len(DEFAULT_COURSES))
            for i, section in enumerate(plan["sections"]):
                self.assertFalse(conflicts(section, plan["sections"][:i]))
        self.assertEqual(result["meta"]["credits"], 12)

    def test_preferences_change_actual_result(self):
        low = recommend(request(), CATALOG)
        high_req = request()
        for item in high_req["preferences"]["targets"].values():
            item["value"] = .9
        high = recommend(high_req, CATALOG)
        self.assertNotEqual(low["plans"][0]["id"], high["plans"][0]["id"])

    def test_advanced_features_distinguish_sections(self):
        preferences = {"targets": {"grading": {"value": .9, "weight": 3}}}
        low = recommend(request(["data-structures"], **preferences), CATALOG)
        preferences["targets"]["grading"]["value"] = .1
        high = recommend(request(["data-structures"], **preferences), CATALOG)
        self.assertNotEqual(low["plans"][0]["id"], high["plans"][0]["id"])

    def test_pins_never_relaxed(self):
        data = request(); data["pins"] = {"data-structures": "ds-B"}
        result = recommend(data, CATALOG)
        self.assertTrue(result["plans"])
        for p in result["plans"]:
            self.assertIn("ds-B", [s["id"] for s in p["sections"]])

    def test_conflicting_pins_not_silently_dropped(self):
        data = request(["data-structures", "project"])
        data["pins"] = {"data-structures": "ds-A", "project": "project-A"}
        result = recommend(data, CATALOG)
        self.assertEqual(result["plans"], [])
        self.assertEqual(result["meta"]["status"], "infeasible")

    def test_conflict_diagnosis_has_proven_pair_and_witness(self):
        data = request(["data-structures", "project"])
        data["pins"] = {"data-structures": "ds-A", "project": "project-A"}
        original = deepcopy(data)
        result = recommend(data, CATALOG)
        finding = result["meta"]["diagnostics"][0]
        self.assertEqual(finding["kind"], "pair-time-conflict")
        self.assertEqual(set(finding["courseIds"]), set(data["courseIds"]))
        self.assertEqual(set(finding["pinnedCourseIds"]), set(data["pins"]))
        self.assertGreater(finding["witness"]["end"], finding["witness"]["start"])
        self.assertEqual(data, original)

    def test_limited_does_not_claim_pair_blocker(self):
        result = recommend(request(), CATALOG, max_nodes=1)
        self.assertEqual(result["meta"]["diagnostics"], [])
        self.assertIsNone(result["meta"]["pairDiagnosticComplete"])

    def test_three_way_failure_is_not_falsely_explained_as_pair(self):
        catalog = []
        for n in range(3):
            catalog.append({"id": str(n), "name": str(n), "eligible": True, "category": "전공", "credits": 3,
                "sections": [{"id": f"{n}-{day}", "features": {}, "meetings": [{"day": day, "start": 540, "end": 600}]} for day in range(2)]})
        result = recommend(request(["0", "1", "2"]), catalog)
        self.assertEqual(result["meta"]["status"], "infeasible")
        self.assertEqual(result["meta"]["diagnostics"], [])
        self.assertTrue(result["meta"]["pairDiagnosticComplete"])

    def test_hard_free_day(self):
        result = recommend(request(hardFreeDays=[4]), CATALOG)
        self.assertTrue(result["plans"])
        for p in result["plans"]:
            self.assertNotIn(4, p["metrics"]["dayList"])

    def test_impossible_free_days(self):
        result = recommend(request(hardFreeDays=[0, 1, 2, 3, 4]), CATALOG)
        self.assertEqual(result["plans"], [])
        self.assertEqual(result["meta"]["status"], "infeasible")
        self.assertFalse(result["meta"]["academicConnected"])

    def test_limit_not_reported_as_impossible(self):
        result = recommend(request(), CATALOG, max_nodes=1)
        self.assertEqual(result["meta"]["status"], "limited")
        self.assertIn("확정", result["meta"]["reason"])

    def test_unknown_features_not_medium_facts(self):
        section = CATALOG[4]["sections"][0]
        fit, matches = section_fit(section, {"assignment": {"value": .1, "weight": 3}})
        self.assertEqual(fit, .5)
        self.assertIsNone(matches[0]["actual"])
        result = recommend(request(["humanities"]), CATALOG)
        self.assertEqual(result["plans"][0]["metrics"]["missingEvidence"], ["인간과 사회"])

    def test_dont_care_is_not_medium(self):
        section = CATALOG[0]["sections"][0]
        neutral, notes = section_fit(section, {"assignment": {"value": None, "weight": 3}})
        medium, _ = section_fit(section, {"assignment": {"value": .5, "weight": 3}})
        self.assertEqual(notes, [])
        self.assertNotEqual(neutral, medium)

    def test_dominance_and_front(self):
        self.assertTrue(dominates([.8, .8], [.8, .7]))
        self.assertFalse(dominates([.8, .8], [.8, .8]))
        front = pareto_front([{"id": "x", "objectives": [.8, .8]},
                              {"id": "y", "objectives": [.8, .7]},
                              {"id": "z", "objectives": [.6, .9]}])
        self.assertEqual({p["id"] for p in front}, {"x", "z"})

    def test_duplicate_winners_not_fake_taste_winner(self):
        front = []
        for id, objectives, score in [("a", [.9,.5,.5,.5],80),("b", [.6,.9,.9,.9],70)]:
            front.append({"id":id,"score":score,"objectives":objectives,
                          "sections":[{"features":{"assignment": .5}, "matches":[]}],
                          "metrics":{"days":2,"fit":round(objectives[0]*100),"gapMinutes":0,"missingEvidence":[]}})
        plans = pick_representatives(front, request()["preferences"])
        self.assertFalse(any(p["kind"] == "taste" and p["id"] == "b" for p in plans))
        self.assertEqual(len({p["id"] for p in plans}), len(plans))

    def test_one_feasible_combo_no_fake_three_plans(self):
        data=request(["data-structures"]);data["pins"]={"data-structures":"ds-A"}
        self.assertEqual(len(recommend(data,CATALOG)["plans"]),1)

    def test_reject_bad_inputs(self):
        bad = [[], ["missing"], ["data-structures", "data-structures"], ["linear-algebra"]]
        for ids in bad:
            with self.subTest(ids=ids), self.assertRaises(RecommendationError):
                recommend({"courseIds":ids},CATALOG)
        for prefs in [{"targets":{"assignment":{"value":True}}},
                      {"targets":{"assignment":{"value":float('nan')}}},
                      {"targets":{"assignment":{"value":.5,"weight":4}}},
                      {"targets":{"unknown":{"value":.5}}},
                      {"password":"PRIVATE_TEST_ONLY"},
                      {"targets":{"assignment":{"value":.5,"weight":1,"password":"PRIVATE_TEST_ONLY"}}},
                      {"timeMode":[]},{"priority":{}},{"hardFreeDays":[True]}]:
            with self.subTest(prefs=prefs), self.assertRaises(RecommendationError):
                recommend(request(**prefs),CATALOG)

    def test_invalid_pins(self):
        for pins in [{"data-structures":"ca-A"},{"missing":"ds-A"},{"data-structures":[]}]:
            data=request();data["pins"]=pins
            with self.subTest(pins=pins),self.assertRaises(RecommendationError):
                recommend(data,CATALOG)

    def test_credit_limit_rejects_no_automatic_drop(self):
        with self.assertRaises(RecommendationError) as caught:
            recommend(request(),CATALOG,credit_limit=9)
        self.assertEqual(caught.exception.code,'credit_limit')

    def test_repeatable_without_input_mutation(self):
        data=request(); before=deepcopy(data); catalog_before=deepcopy(CATALOG)
        a=recommend(data,CATALOG); b=recommend(data,CATALOG)
        self.assertEqual(a['plans'],b['plans'])
        self.assertEqual(data,before);self.assertEqual(CATALOG,catalog_before)


if __name__ == '__main__':
    unittest.main()
