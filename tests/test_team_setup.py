"""Version diagnosis and isolated team smoke fixture; no real localhost login."""
import importlib.util
import unittest
from unittest.mock import patch

from backend.app.app_meta import BUILD_ID, PROJECT_ID
from scripts.doctor import server_identity
from scripts.check_team_setup import check


class VersionDiagnosisTests(unittest.TestCase):
    def test_current_build_not_just_busy_port(self):
        with patch('httpx.get') as get:
            response=get.return_value
            response.status_code=200
            response.content=b'{}'
            response.json.return_value={'project':PROJECT_ID,'build':BUILD_ID}
            self.assertTrue(server_identity(8770)['currentBuild'])
            self.assertFalse(get.call_args.kwargs['trust_env'])
            self.assertFalse(get.call_args.kwargs['follow_redirects'])
            response.json.return_value={'project':PROJECT_ID,'build':'old'}
            self.assertEqual(server_identity()['state'],'other-build')
            response.json.return_value=[]
            self.assertFalse(server_identity()['currentBuild'])

    def test_bad_or_non_json_server_not_reported_current(self):
        with patch('httpx.get') as get:
            response=get.return_value
            response.status_code=404
            self.assertEqual(server_identity()['state'],'unrecognized')
            response.status_code=200
            response.content=b'{}'
            response.json.side_effect=ValueError('fixture')
            self.assertEqual(server_identity()['state'],'unavailable')

    @unittest.skipUnless(importlib.util.find_spec('ortools'), 'install requirements-solver.txt')
    def test_team_smoke_uses_temporary_data_and_actual_solver(self):
        result=check()
        self.assertTrue(result['saveRestoreVerified'])
        for field in ('saveRetryVerified','preferencesVerified','ownerIsolationVerified','deleteVerified'):
            self.assertTrue(result[field])
        self.assertFalse(result['schoolNetworkUsed'])
        self.assertEqual(result['build'],BUILD_ID)
