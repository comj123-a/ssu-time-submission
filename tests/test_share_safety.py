"""Fake markers only; these tests never read a user's credential files."""
import unittest
from scripts.check_share_safety import inspect_file
from scripts.check_repo_safety import forbidden_path


class ShareSafetyTests(unittest.TestCase):
    def test_exact_theme_source_allowed_without_exposing_historical_or_private_paths(self):
        self.assertFalse(forbidden_path('frontend/theme/ssu-minty.scss'))
        self.assertFalse(forbidden_path('frontend/journey/general.html'))
        for name in ('frontend/theme/old-dashboard.html','frontend/legacy/index.html',
                     'frontend/theme/private/me.json','data/private/profile.json','artifacts/check.json',
                     'models/weights.bin','.env','frontend/theme/ssu-minty.scss.sqlite3'):
            with self.subTest(name=name):self.assertTrue(forbidden_path(name))

    def test_private_and_generated_paths_are_blocked(self):
        for name in ('data/private/me.json','data/imports/reviews.json','models/test/config.json',
                     '.venv/pyvenv.cfg','artifacts/report.json','.env.local','notes.sqlite3'):
            with self.subTest(name=name):self.assertTrue(inspect_file(name,b'fixture'))

    def test_examples_and_expected_source_files_allowed(self):
        for name in ('data/examples/reviews.json','frontend/journey/school-mascot.png','backend/app/main.py','.env.example'):
            with self.subTest(name=name):self.assertEqual(inspect_file(name,b'fictional example'),[])

    def test_fake_long_key_is_detected_without_returning_its_content(self):
        value=b'ghp_'+b'X'*40
        issues=inspect_file('fixture.txt',value)
        self.assertEqual(issues,['credential-pattern'])
        self.assertNotIn(value.decode(),' '.join(issues))
