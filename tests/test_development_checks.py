"""Development command plans and test environment isolation, no subprocesses."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts.verify_development import steps,environment


class DevelopmentCheckTests(unittest.TestCase):
    def test_full_does_not_repeat_the_quick_suite_and_never_downloads_models(self):
        planned=steps(full=True,frontend=True)
        self.assertIn('python-regressions',[n for n,_ in planned])
        self.assertNotIn('team-setup',[n for n,_ in planned])
        self.assertEqual([n for n,_ in planned][-1],'diff-whitespace')
        self.assertFalse(any('download' in str(c) or 'install' in c for _,c in planned))

    def test_child_checks_cannot_inherit_personal_db_external_api_or_school_login(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict('os.environ',{
            'SSU_DATABASE_PATH':'PRIVATE_DATABASE','SSU_ENABLE_USAINT':'1',
            'GEMINI_API_KEY':'FAKE_KEY','SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS':'1',
            'SSU_RUN_MODEL_TESTS':'1'}):
            env=environment(Path(folder))
        self.assertNotIn('GEMINI_API_KEY',env)
        self.assertEqual(env['SSU_ENABLE_USAINT'],'0')
        self.assertEqual(env['SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS'],'0')
        self.assertEqual(env['SSU_RUN_MODEL_TESTS'],'0')
        self.assertNotEqual(env['SSU_DATABASE_PATH'],'PRIVATE_DATABASE')


if __name__=='__main__':unittest.main()
