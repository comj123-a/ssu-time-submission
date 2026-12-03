"""SQLite persistence for a loopback-only demo. No upstream passwords are stored."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import math
import os
import re
from pathlib import Path
import secrets
import sqlite3
import time
import uuid

from .sample_data import CATALOG, SNAPSHOT

ROOT = Path(__file__).resolve().parents[2]
COOKIE = "ssutime_session"
SESSION_SECONDS = 8 * 60 * 60

class SaveConflict(ValueError):
    pass


def save_hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def without_review_text(value):
    result = deepcopy(value)
    for section in result.get("sections", []):
        profile = section.get("reviewProfile")
        if profile:
            profile["savedWithoutText"] = True
            for feature in profile.get("featureProfiles", {}).values():
                feature["evidence"] = []
    return result


class Store:
    def __init__(self, path=None):
        self.path = Path(path or os.environ.get("SSU_DATABASE_PATH", ROOT / "data/private/ssu-time.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connection(self, *, write=False):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                if write:
                    # Reserve the writer before quota SELECTs, including across processes.
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    def initialize(self):
        with self.connection() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'").fetchone():
                existing = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
                if existing and existing[0] not in ("1", "2"):
                    raise sqlite3.DatabaseError("unsupported schema version")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS courses (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sections (
                    id TEXT PRIMARY KEY, course_id TEXT NOT NULL REFERENCES courses(id), data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('sample','usaint')),
                    snapshot TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS school_identities (
                    identity_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS preferences (
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    data TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS review_batches (
                    id TEXT PRIMARY KEY, owner_id TEXT REFERENCES users(id) ON DELETE CASCADE,
                    source TEXT NOT NULL, analyzer TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    analysis TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS batches_by_owner ON review_batches(owner_id, created_at);
                CREATE TABLE IF NOT EXISTS reviews (
                    batch_id TEXT NOT NULL REFERENCES review_batches(id) ON DELETE CASCADE,
                    id TEXT NOT NULL, section_id TEXT NOT NULL REFERENCES sections(id),
                    text TEXT NOT NULL, PRIMARY KEY(batch_id,id));
                CREATE TABLE IF NOT EXISTS embeddings (
                    batch_id TEXT NOT NULL REFERENCES review_batches(id) ON DELETE CASCADE,
                    review_id TEXT NOT NULL, model TEXT NOT NULL, revision TEXT NOT NULL,
                    dimension INTEGER NOT NULL, vector TEXT NOT NULL,
                    PRIMARY KEY(batch_id,review_id));
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS plans_by_owner ON plans(user_id, created_at);
            """)
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('schema_version','1')")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0]
            if version not in ("1", "2"):
                raise sqlite3.DatabaseError("unsupported schema version")
            # Additive migration: existing records are neither rebuilt nor removed.
            for table in ("plans", "review_batches"):
                columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                for column in ("request_id", "request_hash"):
                    if column not in columns:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS plan_save_requests ON plans(user_id,request_id)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS batch_save_requests ON review_batches(owner_id,request_id)")
            db.execute("UPDATE metadata SET value='2' WHERE key='schema_version'")
            for course in CATALOG:
                record = {k: v for k, v in course.items() if k != "sections"}
                db.execute("INSERT OR IGNORE INTO courses VALUES (?,?)", (course["id"], dumps(record)))
                for section in course["sections"]:
                    db.execute("INSERT OR IGNORE INTO sections VALUES (?,?,?)", (section["id"], course["id"], dumps(section)))

    def catalog(self):
        with self.connection() as db:
            sections = db.execute("SELECT course_id,data FROM sections ORDER BY rowid").fetchall()
            courses = [json.loads(row["data"]) for row in db.execute("SELECT data FROM courses ORDER BY rowid")]
        for course in courses:
            course["sections"] = [json.loads(s["data"]) for s in sections if s["course_id"] == course["id"]]
        return courses

    def session(self, token):
        if not token:
            return None
        with self.connection() as db:
            row = db.execute("""SELECT u.*, EXISTS(SELECT 1 FROM school_identities i WHERE i.user_id=u.id) recoverable
                FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.token_hash=? AND s.expires>?""", (sha256(token.encode()).hexdigest(), time.time())).fetchone()
        return {"id": row["id"], "mode": row["mode"], "snapshot": json.loads(row["snapshot"]),
                'recoverable':bool(row['recoverable'])} if row else None

    def create_session(self, mode="sample", snapshot=None, previous_token=None, *, transient_student_id=None):
        if mode not in ("sample", "usaint"):
            raise ValueError("unsupported session mode")
        token, user_id = secrets.token_urlsafe(32), uuid.uuid4().hex
        if transient_student_id is not None and (mode != 'usaint' or not isinstance(transient_student_id,str)
            or not re.fullmatch(r'[0-9]{4,20}',transient_student_id)):
            raise ValueError('school identity requires confirmed school login')
        with self.connection(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            if previous_token:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (sha256(previous_token.encode()).hexdigest(),))
            existing=None
            if transient_student_id is not None:
                db.execute("INSERT OR IGNORE INTO metadata VALUES ('school_identity_key',?)",(secrets.token_hex(32),))
                key=db.execute("SELECT value FROM metadata WHERE key='school_identity_key'").fetchone()[0]
                if not re.fullmatch(r'[a-f0-9]{64}',key):raise sqlite3.DatabaseError('school identity key invalid')
                digest=hmac.new(bytes.fromhex(key),transient_student_id.encode('ascii'),sha256).hexdigest()
                existing=db.execute('SELECT user_id FROM school_identities WHERE identity_hash=?',(digest,)).fetchone()
            if existing:
                user_id=existing['user_id']
                db.execute('UPDATE users SET snapshot=? WHERE id=?',(dumps(snapshot or SNAPSHOT),user_id))
            else:
                db.execute("INSERT INTO users VALUES (?,?,?,?)", (user_id, mode, dumps(snapshot or SNAPSHOT), now()))
                if transient_student_id is not None:db.execute('INSERT INTO school_identities VALUES (?,?)',(digest,user_id))
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (sha256(token.encode()).hexdigest(), user_id, time.time() + SESSION_SECONDS))
        return token, user_id

    def logout(self, token):
        with self.connection() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (sha256((token or "").encode()).hexdigest(),))

    def delete_user(self, user_id):
        with self.connection() as db:
            db.execute("DELETE FROM users WHERE id=?", (user_id,))

    def preferences(self, user_id):
        with self.connection() as db:
            row = db.execute("SELECT data FROM preferences WHERE user_id=?", (user_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def save_preferences(self, user_id, data):
        with self.connection() as db:
            db.execute("INSERT INTO preferences VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at", (user_id, dumps(data), now()))

    def batch(self, identifier, user_id=None):
        with self.connection() as db:
            row = db.execute("SELECT * FROM review_batches WHERE id=? AND (owner_id IS NULL OR owner_id=?)", (identifier, user_id)).fetchone()
        if not row:
            return None
        analysis = json.loads(row["analysis"])
        analysis["meta"].update({"batchId": row["id"], "cached": True, "storedAt": row["created_at"]})
        return analysis

    def find_sample_batch(self, analyzer, fingerprint):
        with self.connection() as db:
            row = db.execute("SELECT id FROM review_batches WHERE owner_id IS NULL AND analyzer=? AND fingerprint=? ORDER BY created_at DESC LIMIT 1", (analyzer, fingerprint)).fetchone()
        return self.batch(row["id"]) if row else None

    def _replay(self, db, kind, owner, request_id, request_hash):
        if request_id is None and request_hash is None:
            return None
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id) or not isinstance(request_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", request_hash):
            raise ValueError("invalid save request identity")
        table, owner_column = {"plan": ("plans", "user_id"), "batch": ("review_batches", "owner_id")}[kind]
        row = db.execute(f"SELECT * FROM {table} WHERE {owner_column}=? AND request_id=?", (owner, request_id)).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise SaveConflict("같은 저장 요청 번호의 내용이 달라요. 입력을 확인한 뒤 새로운 요청으로 저장해 주세요.")
        if kind == "plan":
            result = json.loads(row["data"])
            result.update(name=row["name"], saveReplayed=True)
        else:
            result = json.loads(row["analysis"])
            result["meta"].update(batchId=row["id"], cached=True, storedAt=row["created_at"], saveReplayed=True)
        return result

    def replay_save(self, kind, owner, request_id, request_hash):
        with self.connection() as db:
            return self._replay(db, kind, owner, request_id, request_hash)

    def save_batch(self, reviews, analysis, owner_id=None, vectors=None, revision="none", *, request_id=None, request_hash=None):
        if owner_id is None and analysis["meta"].get("source") != "synthetic":
            raise ValueError("only synthetic reviews may enter the shared cache")
        if owner_id is None and request_id is not None:
            raise ValueError("save request identity requires a private owner")
        identifier = uuid.uuid4().hex
        vectors = [] if vectors is None else vectors
        if not isinstance(vectors, list) or any(not isinstance(row, (list, tuple)) for row in vectors):
            raise ValueError("invalid embedding vector container")
        if vectors and len(vectors) != len(reviews):
            raise ValueError("embedding/review count mismatch")
        if vectors and (not isinstance(analysis["meta"].get("model"), str) or not analysis["meta"]["model"].strip()):
            raise ValueError("embedding model identity required")
        dimension = len(vectors[0]) if vectors else 0
        for vector in vectors:
            if not 1 <= len(vector) <= 4096 or len(vector) != dimension or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vector):
                raise ValueError("invalid embedding vector")
        with self.connection(write=True) as db:
            replay = self._replay(db, "batch", owner_id, request_id, request_hash)
            if replay is not None:
                return replay
            if owner_id and db.execute("SELECT count(*) FROM review_batches WHERE owner_id=?", (owner_id,)).fetchone()[0] >= 20:
                raise ValueError("저장 분석은 최대 20개입니다. 이전 분석을 삭제해 주세요.")
            db.execute("INSERT INTO review_batches(id,owner_id,source,analyzer,fingerprint,analysis,created_at,request_id,request_hash) VALUES (?,?,?,?,?,?,?,?,?)", (identifier, owner_id, analysis["meta"]["source"], analysis["meta"]["analyzer"], analysis["meta"]["fingerprint"], dumps(analysis), now(), request_id, request_hash))
            db.executemany("INSERT INTO reviews VALUES (?,?,?,?)", [(identifier, r["id"], r["sectionId"], r["text"]) for r in reviews])
            for review, vector in zip(reviews, vectors):
                db.execute("INSERT INTO embeddings VALUES (?,?,?,?,?,?)", (identifier, review["id"], analysis["meta"]["model"], revision, len(vector), dumps(vector)))
        return self.batch(identifier, owner_id)

    def list_batches(self, user_id):
        with self.connection() as db:
            rows = db.execute("""SELECT b.id,b.source,b.analyzer,b.created_at,
                (SELECT count(*) FROM reviews r WHERE r.batch_id=b.id) reviews,
                (SELECT count(*) FROM embeddings e WHERE e.batch_id=b.id) vectors
                FROM review_batches b WHERE owner_id=? ORDER BY created_at DESC""", (user_id,)).fetchall()
        return [dict(row) for row in rows]

    def delete_batch(self, identifier, user_id):
        with self.connection() as db:
            return bool(db.execute("DELETE FROM review_batches WHERE id=? AND owner_id=?", (identifier, user_id)).rowcount)

    def save_plan(self, user_id, name, plan, meta, payload, *, request_id=None, request_hash=None):
        identifier = uuid.uuid4().hex
        safe_payload = deepcopy(payload)
        safe_payload.pop("reviews", None)
        safe_payload["rightsConfirmed"] = False
        record = {"id": identifier, "name": name, "date": now(), "plan": without_review_text(plan),
                  "meta": deepcopy(meta), "payload": safe_payload,
                  "reviewFingerprint": (meta.get("reviewAnalysis") or {}).get("fingerprint")}
        with self.connection(write=True) as db:
            replay = self._replay(db, "plan", user_id, request_id, request_hash)
            if replay is not None:
                return replay
            if db.execute("SELECT count(*) FROM plans WHERE user_id=?", (user_id,)).fetchone()[0] >= 20:
                raise ValueError("시간표는 최대 20개까지 저장합니다.")
            db.execute("INSERT INTO plans(id,user_id,name,data,created_at,request_id,request_hash) VALUES (?,?,?,?,?,?,?)", (identifier, user_id, name, dumps(record), record["date"], request_id, request_hash))
        return record

    def plans(self, user_id):
        with self.connection() as db:
            rows = db.execute("SELECT id,name,data FROM plans WHERE user_id=? ORDER BY created_at", (user_id,)).fetchall()
        result = []
        for row in rows:
            record = json.loads(row["data"])
            record["name"] = row["name"]
            result.append(record)
        return result

    def rename_plan(self, identifier, user_id, name):
        with self.connection() as db:
            return bool(db.execute("UPDATE plans SET name=? WHERE id=? AND user_id=?", (name, identifier, user_id)).rowcount)

    def delete_plan(self, identifier, user_id):
        with self.connection() as db:
            return bool(db.execute("DELETE FROM plans WHERE id=? AND user_id=?", (identifier, user_id)).rowcount)

    def stats(self):
        with self.connection() as db:
            return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    for table in ("courses", "sections", "reviews", "review_batches", "embeddings")}
