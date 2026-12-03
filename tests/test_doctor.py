"""Read-only setup and corrupt local metadata regression; fake model bytes only."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.app.review_embeddings import (EmbeddingUnavailable, embedding_status, get_embedder,
                                            model_identity, model_revision)
from scripts.doctor import database_status, diagnose, model_digest, port_in_use


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.model=self.root/'model';self.model.mkdir()
        self.db=self.root/'new-folder'/'test.sqlite3'
        self.env=patch.dict(os.environ,{'SSU_EMBEDDING_MODEL_PATH':str(self.model),'SSU_DATABASE_PATH':str(self.db)})
        self.env.start()

    def tearDown(self):
        self.env.stop();self.tmp.cleanup()

    def fake_model(self):
        (self.model/'model.safetensors').write_bytes(b'FAKE TEST FILE, NOT MODEL WEIGHTS')
        (self.model/'config.json').write_text('{}',encoding='utf-8')
        manifest={'model':'local/test-fixture','sha256':model_digest(self.model),'upstreamRevision':'a'*40}
        (self.model/'model-fingerprint.json').write_text(json.dumps(manifest),encoding='utf-8')
        return manifest

    def test_missing_database_is_not_created(self):
        result=diagnose(check_port=False)
        self.assertFalse(result['database']['exists'])
        self.assertFalse(self.db.exists());self.assertFalse(self.db.parent.exists())
        self.assertFalse(result['embedding']['ready'])

    def test_read_only_database_check_preserves_bytes_and_rows(self):
        path=self.root/'existing.sqlite3'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE sample(value TEXT)');db.execute('INSERT INTO sample VALUES (?)',('private fake fixture',))
        db.close()
        before=sha256(path.read_bytes()).hexdigest()
        self.assertTrue(database_status(path)['ok'])
        self.assertEqual(sha256(path.read_bytes()).hexdigest(),before)
        corrupt=self.root/'corrupt.sqlite3';corrupt.write_bytes(b'not a database')
        self.assertFalse(database_status(corrupt)['ok']);self.assertEqual(corrupt.read_bytes(),b'not a database')

    def test_corrupt_metadata_does_not_break_rule_mode_status(self):
        for value in ['{broken', '[]', '{"model":"fake","sha256":1}', '{"model":"fake","sha256":"bad"}', 'x'*8193, '['*1500+'0'+']'*1500]:
            with self.subTest(value=value[:30]):
                (self.model/'model-fingerprint.json').write_text(value,encoding='utf-8')
                status=embedding_status()
                self.assertFalse(status['ready']);self.assertEqual(status['manifestStatus'],'invalid')
                self.assertEqual(model_identity(),'local-invalid-metadata');self.assertEqual(model_revision(),'invalid-manifest')
                result=diagnose(check_port=False);self.assertTrue(result['database']['ok'])

    def test_recorded_metadata_is_not_claimed_as_verified_integrity(self):
        self.fake_model()
        status=embedding_status();self.assertEqual(status['manifestStatus'],'recorded')
        self.assertFalse(status['integrityVerified'])
        self.assertTrue(diagnose(verify_model=True,check_port=False)['embedding']['integrityVerified'])
        (self.model/'model.safetensors').write_bytes(b'MODIFIED FAKE TEST FILE')
        self.assertFalse(diagnose(verify_model=True,check_port=False)['embedding']['integrityVerified'])

    def test_missing_mandatory_dependency_is_reported(self):
        with patch('scripts.doctor.dependencies',return_value={'fastapi':None,'uvicorn':'test','httpx':'test'}):
            self.assertFalse(diagnose(check_port=False)['ok'])

    def test_port_access_denied_is_unknown_not_available(self):
        for code,expected in [(0,True),(10061,False),(10013,None),(10060,None)]:
            with patch('scripts.doctor.socket.socket') as socket:
                socket.return_value.__enter__.return_value.connect_ex.return_value=code
                self.assertIs(port_in_use(),expected)

    def test_cached_model_from_another_directory_is_never_reused(self):
        manifest=self.fake_model()
        stale=SimpleNamespace(directory=str(self.root/'other-model'),model_revision=manifest['sha256'])
        with patch('backend.app.review_embeddings._instance',stale):
            self.assertFalse(embedding_status()['loaded'])
            with self.assertRaises(EmbeddingUnavailable):get_embedder()
        stale.directory=str(self.model.resolve());stale.model_revision='old-revision'
        with patch('backend.app.review_embeddings._instance',stale),self.assertRaises(EmbeddingUnavailable):get_embedder()


if __name__=='__main__':unittest.main()
