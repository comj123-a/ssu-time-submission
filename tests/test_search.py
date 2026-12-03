"""Exhaustive search oracle and bounded-resource regression; no school data."""
from copy import deepcopy
from itertools import product
import random
from time import monotonic
import unittest

from backend.app.engine import evaluate, pareto_front, pick_representatives, recommend


def catalog(seed, courses=4, sections=4, equivalent=False):
    rng = random.Random(seed)
    return [{"id": f"c{i}", "name": f"가상 과목 {i}", "category": "전공선택",
             "credits": 1, "eligible": True, "sections": [
                 {"id": f"c{i}-s{j:02}", "professor": f"가상 교수 {j}", "division": str(j),
                  "meetings": [{"day": 0 if equivalent else rng.randrange(5),
                                "start": 540+i*60 if equivalent else rng.choice([540,600,660,720]),
                                "end": 585+i*60 if equivalent else 0}],
                  "features": {"assignment": .5 if equivalent else rng.choice([.1,.5,.9,None])}}
                 for j in range(sections)]} for i in range(courses)]


def finish_catalog(data):
    for c in data:
        for s in c["sections"]:
            for m in s["meetings"]:
                if m["end"] == 0:
                    m["end"] = m["start"]+60
    return data


def payload(data, seed=0):
    return {"courseIds": [c["id"] for c in data], "pins": {}, "preferences": {
        "targets": {"assignment": {"value": [.1,.5,.9][seed%3], "weight": 2}},
        "preferredFreeDays": [4], "hardFreeDays": [3] if seed%2 else [],
        "timeMode": ["any","early","late"][seed%3],
        "priority": ["balanced","taste","lifestyle"][seed%3]}}


def exhaustive(data, req):
    """Enumerate independently, without production conflicts/DFS/pruning helpers."""
    lookup = {s["id"]: c for c in data for s in c["sections"]}
    hard = req["preferences"]["hardFreeDays"]
    plans = []
    for selected in product(*(c["sections"] for c in data)):
        if any(req["pins"].get(c["id"],s["id"]) != s["id"] for c,s in zip(data,selected)):
            continue
        meetings = [m for s in selected for m in s["meetings"]]
        if any(m["day"] in hard for m in meetings):
            continue
        if any(a["day"] == b["day"] and max(a["start"],b["start"]) < min(a["end"],b["end"])
               for i,a in enumerate(meetings) for b in meetings[i+1:]):
            continue
        plans.append(evaluate(selected,lookup,req["preferences"]))
    return plans


class SearchTests(unittest.TestCase):
    def test_small_catalogs_match_independent_exhaustive_search(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                data = finish_catalog(catalog(seed)); req = payload(data,seed)
                if seed%4 == 0:
                    req["pins"] = {"c0": "c0-s01"}
                result = recommend(req,data)
                expected = exhaustive(data,req)
                front = pareto_front(expected)
                self.assertEqual(result["meta"]["candidateCount"],len(expected))
                self.assertEqual(result["meta"]["status"],"complete" if expected else "infeasible")
                self.assertEqual(result["meta"]["paretoCount"],len({tuple(p["objectives"]) for p in front}))
                oracle = pick_representatives(front,req["preferences"])
                actual = result["plans"]
                self.assertEqual([p["objectives"] for p in actual],[p["objectives"] for p in oracle])
                for p in actual:
                    self.assertTrue(any(p["id"] == x["id"] for x in front))

    def test_equivalent_utilities_collapse_without_copying_evidence(self):
        data = catalog(0,courses=6,sections=24,equivalent=True)
        for c in data:
            for s in c["sections"]:
                s["reviewProfile"] = {"featureProfiles": {"assignment": {"evidence": ["가상 근거"]*100}}}
        before = deepcopy(data)
        result = recommend(payload(data),data,max_nodes=8_000,max_seconds=2)
        self.assertEqual(result["meta"]["status"],"limited")
        self.assertEqual(result["meta"]["paretoCount"],1)
        self.assertEqual(len(result["plans"]),1)
        self.assertGreater(result["meta"]["candidateCount"],1)
        self.assertNotIn("sectionIds",result["plans"][0])
        self.assertEqual(data,before)

    def test_total_search_budget_includes_frontier_work(self):
        data = finish_catalog(catalog(0,courses=6,sections=24,equivalent=True))
        started = monotonic()
        result = recommend(payload(data),data,max_nodes=1_000_000,max_seconds=.05)
        self.assertLess(monotonic()-started,1.0)  # generous scheduling tolerance
        self.assertEqual(result["meta"]["limitReason"],"time")
        self.assertEqual(result["meta"]["status"],"limited")

    def test_frontier_cap_is_explicit_not_silent_top_k(self):
        found = False
        for seed in range(20):
            data = finish_catalog(catalog(seed)); req = payload(data,seed)
            result = recommend(req,data,max_frontier=1)
            if result["meta"].get("limitReason") == "frontier":
                found = True
                self.assertEqual(result["meta"]["status"],"limited")
                self.assertLessEqual(result["meta"]["paretoCount"],1)
                break
        self.assertTrue(found)


if __name__ == "__main__":
    unittest.main()
