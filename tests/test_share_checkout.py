"""The clean team checkout must not accidentally serve historical dashboard pages."""
import os
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app

class ShareCheckoutTests(unittest.TestCase):
    def test_legacy_flag_does_not_expose_old_dashboards(self):
        with patch.dict(os.environ,{'SSU_FRONTEND_VARIANT':'legacy'}),TestClient(app) as client:
            for page in ['academic','reviews','system','saved','mapping']:
                self.assertEqual(client.get(f'/{page}.html').status_code,404)
            for page in ['courses','basics','needs','general','results']:
                self.assertEqual(client.get(f'/{page}.html').status_code,200)

if __name__=='__main__':unittest.main()
