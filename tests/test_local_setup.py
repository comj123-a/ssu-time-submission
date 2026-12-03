"""Installer planning/contracts only. No package download, school session or private DB."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts.setup_local import install_steps,local_environment,prepared_model,MODELS
from scripts.check_local_runtime import local_package,reranker_digest

ROOT=Path(__file__).resolve().parents[1]


class LocalSetupTests(unittest.TestCase):
    def test_basic_plan_has_no_model_or_school_download(self):
        with tempfile.TemporaryDirectory() as folder:
            steps=install_steps('basic',Path(folder))
        self.assertEqual(steps[0],['-m','pip','install','--no-compile','-r','requirements.txt'])
        self.assertIn(['scripts/check_team_setup.py'],steps)
        self.assertFalse(any('--download' in s or '--full' in s for s in steps))

    def test_full_plan_prepares_all_public_models_and_offline_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            steps=install_steps('full',Path(folder))
        self.assertEqual(steps[0][-1],'requirements-full.txt')
        self.assertIn(['scripts/download_model.py','--download'],steps)
        self.assertIn(['scripts/download_reranker.py','--download'],steps)
        self.assertIn(['scripts/download_grounding.py','--download'],steps)
        self.assertEqual(steps[-1],['scripts/check_local_runtime.py','--full'])

    def test_existing_complete_model_not_overwritten_in_setup_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in MODELS:
                directory=root/'models'/name;directory.mkdir(parents=True)
                for part in ('config.json','model.safetensors','model-fingerprint.json'):
                    (directory/part).touch()
                self.assertTrue(prepared_model(root,name))
            self.assertFalse(any('--download' in s for s in install_steps('full',root)))
            (root/'models'/MODELS[0]/'model.safetensors').unlink()
            self.assertIn(['scripts/download_model.py','--download'],install_steps('full',root))

    def test_old_interpreter_database_and_model_shell_overrides_do_not_enter_installer(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict('os.environ',{
            'PYTHONPATH':'external','PYTHONHOME':'external','SSU_DATABASE_PATH':'external',
            'SSU_EMBEDDING_MODEL_PATH':'external','SSU_RERANKER_MODEL_PATH':'external','SSU_GROUNDING_MODEL_PATH':'external',
            'SSU_ENABLE_USAINT':'1'}):
            root=Path(folder);env=local_environment(root)
            for key in ('PYTHONPATH','PYTHONHOME','SSU_DATABASE_PATH'):self.assertNotIn(key,env)
            self.assertEqual(env['SSU_ENABLE_USAINT'],'0')
            self.assertTrue(Path(env['SSU_EMBEDDING_MODEL_PATH']).is_relative_to(root/'models'))
            self.assertTrue(Path(env['SSU_RERANKER_MODEL_PATH']).is_relative_to(root/'models'))
            self.assertTrue(Path(env['SSU_GROUNDING_MODEL_PATH']).is_relative_to(root/'models'))

    def test_all_launchers_use_only_checkout_local_runtime(self):
        for path in ROOT.glob('*.cmd'):
            text=path.read_text(encoding='utf-8')
            self.assertNotIn('ssu-time-web',text,path.name)
            self.assertNotIn('..\\',text,path.name)
        full=(ROOT/'requirements-full.txt').read_text()
        for name in ('requirements.txt','requirements-usaint.txt','requirements-ml.txt','requirements-vector.txt'):
            self.assertIn('-r '+name,full)

    def test_package_origin_must_be_inside_this_checkout_venv(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            local=importlib.util.spec_from_file_location('fake',root/'.venv/Lib/site-packages/fake.py')
            outside=importlib.util.spec_from_file_location('fake',root/'elsewhere/fake.py')
            with patch('importlib.util.find_spec',return_value=local):self.assertTrue(local_package('fake',root))
            with patch('importlib.util.find_spec',return_value=outside):self.assertFalse(local_package('fake',root))
            with patch('importlib.util.find_spec',return_value=None):self.assertFalse(local_package('fake',root))

    def test_reranker_digest_ignores_cache_and_manifest_but_detects_weight_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'config.json').write_bytes(b'{}');(root/'model.safetensors').write_bytes(b'fake')
            original=reranker_digest(root)
            (root/'model-fingerprint.json').write_bytes(b'ignored')
            (root/'.cache').mkdir();(root/'.cache/metadata').write_bytes(b'ignored')
            self.assertEqual(reranker_digest(root),original)
            (root/'model.safetensors').write_bytes(b'changed')
            self.assertNotEqual(reranker_digest(root),original)


if __name__=='__main__':unittest.main()
