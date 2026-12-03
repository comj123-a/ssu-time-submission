from copy import deepcopy
import json
from pathlib import Path
import unittest

from scripts.evaluate_labeled_reviews import evaluate, summarize, validate_dataset, reject_duplicate_keys


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((Path(__file__).resolve().parents[1] / "data/examples/review-labels.json").read_text(encoding="utf-8"))

    def test_fixture_is_synthetic_not_independent(self):
        result = evaluate(self.data)
        self.assertEqual(result["datasetKind"], "synthetic")
        self.assertEqual(result["overall"]["cells"], 21)
        self.assertFalse(result["sourceVerified"])
        self.assertEqual(result["failures"], [])

    def test_selective_metrics_penalize_wrong_abstention_guesses(self):
        result = summarize([("low", "low"), ("high", "missing"), ("missing", "high"), ("mixed", "mixed")])
        self.assertEqual(result["levelCoverage"], .5)
        self.assertEqual(result["levelPrecision"], .5)
        self.assertEqual(result["supportedLevelRecall"], .5)
        self.assertEqual(result["wrongLevelEstimates"], 1)
        self.assertEqual(result["sixClassMatchRate"], .5)

    def test_no_predictions_has_no_invented_precision(self):
        result = summarize([("missing", "missing")])
        self.assertIsNone(result["levelPrecision"])
        self.assertIsNone(result["supportedLevelRecall"])
        self.assertEqual(result["levelCoverage"], 0)

    def test_invalid_contracts_rejected(self):
        for mutate in [lambda d: d.update(rightsConfirmed=False),
                       lambda d: d.update(datasetKind="independent-labeled"),
                       lambda d: d["cases"][0]["labels"].update(assignment="unknown"),
                       lambda d: d["cases"].append(deepcopy(d["cases"][0])),
                       lambda d: d.update(password="never-read"),
                       lambda d: d.update(annotators=True)]:
            data = deepcopy(self.data)
            mutate(data)
            with self.assertRaises(ValueError):
                validate_dataset(data)

    def test_no_raw_text_or_identifiers_in_report(self):
        self.data["cases"][0]["text"] += " PRIVATE_EVALUATION_MARKER"
        self.data["cases"][0]["labels"]["assignment"] = "high"
        result = json.dumps(evaluate(self.data))
        self.assertNotIn("PRIVATE_EVALUATION_MARKER", result)
        self.assertNotIn("fake-1", result)
        self.assertIn("caseIndex", result)

    def test_duplicate_json_key_rejected(self):
        with self.assertRaises(ValueError):
            json.loads('{"text":"private","text":"private2"}', object_pairs_hook=reject_duplicate_keys)


if __name__ == "__main__":
    unittest.main()
