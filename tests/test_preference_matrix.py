"""All seven UI preference targets and importance regressions, no real review claims."""
import importlib.util
import unittest
from scripts.check_recommendation_preferences import check


class PreferenceMatrixTests(unittest.TestCase):
    def test_all_features_and_importance_in_legacy_solver(self):
        result = check(('legacy',))
        self.assertTrue(result['ok']); self.assertEqual(result['checks'],28)

    @unittest.skipUnless(importlib.util.find_spec('ortools'),'install requirements-solver.txt')
    def test_all_features_and_importance_in_actual_cp_solver(self):
        result = check(('ortools',))
        self.assertTrue(result['ok']); self.assertEqual(result['checks'],28)


if __name__ == '__main__': unittest.main()
