"""Real temporary SQLite transactions and concurrency; never touches the demo DB."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from backend.app.engine import recommend
from backend.app.reviews import analyze_reviews
from backend.app.sample_data import CATALOG
from backend.app.storage import Store, SaveConflict, save_hash, dumps


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "test.sqlite3")
        _, self.owner = self.store.create_session()
        self.rows = [{"id": "r1", "sectionId": "ds-A", "text": "과제가 적어요. PRIVATE_ROLLBACK_MARKER"}]
        self.analysis = analyze_reviews(self.rows, CATALOG, source="user-provided-unverified")
        # Synthetic vector fixtures exercise SQLite only, not a real encoder.
        self.analysis["meta"]["model"] = "fake-test-model"
        self.payload = {"courseIds": ["data-structures"], "preferences": {}}
        self.result = recommend(self.payload, CATALOG)

    def tearDown(self):
        self.temp.cleanup()

    def plan(self):
        return self.store.save_plan(self.owner, "가상 시간표", self.result["plans"][0], self.result["meta"], self.payload)

    def batch(self):
        return self.store.save_batch(self.rows, self.analysis, self.owner, [[1.0, 0.0]], "fake-test-model")

    def test_batch_constraint_failure_rolls_back_all_rows(self):
        rows = [*self.rows, {**self.rows[0], "id": "r2", "sectionId": "missing-section"}]
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_batch(rows, self.analysis, self.owner, [[1., 0.], [0., 1.]])
        self.assertEqual(self.store.stats()["review_batches"], 0)
        self.assertEqual(self.store.stats()["reviews"], 0)
        self.assertEqual(self.store.stats()["embeddings"], 0)
        with self.store.connection() as db:
            self.assertFalse(db.in_transaction)

    def test_invalid_vectors_write_nothing(self):
        cases = [[[True]], [[float("nan")]], [[float("inf")]], [[]], [[0.] * 4097], True, [1], {"vector": [1.]}]
        for vectors in cases:
            with self.subTest(vectorsType=type(vectors)), self.assertRaises(ValueError):
                self.store.save_batch(self.rows, self.analysis, self.owner, vectors)
        with self.assertRaises(ValueError):
            self.store.save_batch([*self.rows, {**self.rows[0], "id": "r2"}], self.analysis, self.owner, [[1.], [1., 0.]])
        self.assertEqual(self.store.stats()["review_batches"], 0)

    def test_vectors_require_model_identity(self):
        self.analysis["meta"]["model"] = None
        with self.assertRaises(ValueError):
            self.batch()
        self.assertEqual(self.store.stats()["review_batches"], 0)

    def test_provided_reviews_cannot_enter_ownerless_shared_cache(self):
        with self.assertRaises(ValueError):
            self.store.save_batch(self.rows, self.analysis)
        self.assertEqual(self.store.stats()["reviews"], 0)

    def test_batch_limit_and_deletion_releases_one_slot(self):
        identifiers = [self.batch()["meta"]["batchId"] for _ in range(20)]
        with self.assertRaises(ValueError):
            self.batch()
        self.assertEqual(len(self.store.list_batches(self.owner)), 20)
        self.assertTrue(self.store.delete_batch(identifiers[0], self.owner))
        self.batch()
        self.assertEqual(len(self.store.list_batches(self.owner)), 20)

    def test_plan_limit_and_deletion_releases_one_slot(self):
        identifiers = [self.plan()["id"] for _ in range(20)]
        with self.assertRaises(ValueError):
            self.plan()
        self.assertEqual(len(self.store.plans(self.owner)), 20)
        self.assertTrue(self.store.delete_plan(identifiers[0], self.owner))
        self.plan()
        self.assertEqual(len(self.store.plans(self.owner)), 20)

    def test_simultaneous_saves_do_not_exceed_quotas(self):
        for table, save in (("plans", self.plan), ("review_batches", self.batch)):
            for _ in range(19):
                save()
            barrier = Barrier(2)
            original = self.store.connection

            class ReadRaceProbe:
                def __init__(self, db):
                    self.db = db

                def execute(self, sql, *args):
                    cursor = self.db.execute(sql, *args)
                    # A deferred SELECT without a writer reservation is the old race.
                    # Coordinate those reads deterministically; correctly locked writers skip this.
                    if sql.startswith(f"SELECT count(*) FROM {table}") and not self.db.in_transaction:
                        count = cursor.fetchone()
                        barrier.wait(timeout=3)

                        class CountResult:
                            def fetchone(self):
                                return count
                        return CountResult()
                    return cursor

                def __getattr__(self, name):
                    return getattr(self.db, name)

            @contextmanager
            def probed_connection(**kwargs):
                with original(**kwargs) as db:
                    yield ReadRaceProbe(db)

            def attempt():
                try:
                    save()
                    return "saved"
                except ValueError:
                    return "quota"

            with self.subTest(table=table), patch.object(self.store, "connection", probed_connection), ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(attempt) for _ in range(2)]
                outcomes = [f.result(timeout=10) for f in futures]
                self.assertCountEqual(outcomes, ["saved", "quota"])
            with original() as db:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {'user_id' if table == 'plans' else 'owner_id'}=?", (self.owner,)).fetchone()[0], 20)

    def test_account_delete_cascades_private_records_not_shared_cache(self):
        batch = self.batch()
        self.plan()
        self.store.save_preferences(self.owner, self.payload)
        other_token, other_owner = self.store.create_session()
        synthetic = deepcopy(self.analysis)
        synthetic["meta"]["source"] = "synthetic"
        shared = self.store.save_batch(self.rows, synthetic)
        self.store.delete_user(self.owner)
        self.assertIsNone(self.store.batch(batch["meta"]["batchId"], self.owner))
        self.assertIsNotNone(self.store.batch(shared["meta"]["batchId"]))
        self.assertEqual(self.store.stats()["embeddings"], 0)
        self.assertIsNotNone(self.store.session(other_token))
        self.assertEqual(self.store.plans(self.owner), [])
        self.assertIsNone(self.store.preferences(self.owner))
        self.assertEqual(self.store.list_batches(other_owner), [])

    def test_deep_copy_saved_data_does_not_mutate_inputs(self):
        payload = {**self.payload, "reviews": self.rows, "rightsConfirmed": True}
        original = deepcopy(payload)
        self.store.save_plan(self.owner, "가상 시간표", self.result["plans"][0], self.result["meta"], payload)
        self.assertEqual(payload, original)

    def test_simultaneous_same_request_saves_only_one_record(self):
        for kind in ('plan', 'batch'):
            request_id, digest = 'c' * 32, save_hash({'kind': kind, 'payload': self.payload})
            def save():
                if kind == 'plan':
                    return self.store.save_plan(self.owner, '가상', self.result['plans'][0], self.result['meta'], self.payload, request_id=request_id, request_hash=digest)['id']
                return self.store.save_batch(self.rows, self.analysis, self.owner, request_id=request_id, request_hash=digest)['meta']['batchId']
            with ThreadPoolExecutor(max_workers=4) as pool:
                identifiers = [future.result(timeout=10) for future in [pool.submit(save) for _ in range(4)]]
            self.assertEqual(len(set(identifiers)), 1)
            count = len(self.store.plans(self.owner)) if kind == 'plan' else len(self.store.list_batches(self.owner))
            self.assertEqual(count, 1)
            with self.assertRaises(SaveConflict):
                self.store.replay_save(kind, self.owner, request_id, save_hash({'changed': True}))

    def test_replay_at_full_quota_returns_renamed_record(self):
        first = self.store.save_plan(self.owner, '가상', self.result['plans'][0], self.result['meta'], self.payload,
            request_id='d' * 32, request_hash='e' * 64)
        for _ in range(19): self.plan()
        self.store.rename_plan(first['id'], self.owner, '새 이름')
        replay = self.store.save_plan(self.owner, '가상', self.result['plans'][0], self.result['meta'], self.payload,
            request_id='d' * 32, request_hash='e' * 64)
        self.assertEqual(replay['id'], first['id'])
        self.assertEqual(replay['name'], '새 이름')
        self.assertEqual(len(self.store.plans(self.owner)), 20)

    def test_v1_additive_migration_preserves_records(self):
        path = Path(self.temp.name) / 'legacy.sqlite3'
        record = {'id': 'legacy-plan', 'name': '이전 시간표', 'payload': self.payload}
        with closing(sqlite3.connect(path)) as db:
            db.executescript('''
                CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                INSERT INTO metadata VALUES ('schema_version','1');
                CREATE TABLE users(id TEXT PRIMARY KEY,mode TEXT NOT NULL,snapshot TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE TABLE plans(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE TABLE review_batches(id TEXT PRIMARY KEY,owner_id TEXT REFERENCES users(id),source TEXT NOT NULL,analyzer TEXT NOT NULL,fingerprint TEXT NOT NULL,analysis TEXT NOT NULL,created_at TEXT NOT NULL);
            ''')
            db.execute('INSERT INTO users VALUES (?,?,?,?)', ('legacy-user', 'sample', '{}', '2026-10-12'))
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?)', ('legacy-plan', 'legacy-user', '이전 시간표', dumps(record), '2026-10-12'))
            db.commit()
        for _ in range(2):
            migrated = Store(path)
            self.assertEqual(migrated.plans('legacy-user')[0], record)
            with migrated.connection() as db:
                self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0], '2')
                self.assertIsNone(db.execute('SELECT request_id FROM plans').fetchone()[0])

    def test_save_hash_ignores_object_key_order(self):
        self.assertEqual(save_hash({'a': 1, 'b': {'x': 2, 'y': 3}}), save_hash({'b': {'y': 3, 'x': 2}, 'a': 1}))

    def test_unknown_future_schema_is_not_modified(self):
        path = Path(self.temp.name) / 'future.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.executescript("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL); INSERT INTO metadata VALUES ('schema_version','99');")
        with self.assertRaises(sqlite3.DatabaseError):
            Store(path)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0], '99')
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
