"""Local sentence retrieval, scoped to a server-authorized analysis and section.

sqlite-vec performs exact cosine search over float32 BLOBs in regular SQLite
tables. Ordinary foreign keys keep derived vectors deletable without loading an
extension on every application connection. This is NOT an ANN/HNSW index.
"""
from math import isfinite, sqrt
import re
import sqlite3
import struct

from .sample_data import FEATURES
from .sample_reviews import PHRASES
from .reviews import review_votes
from .review_reranker import rerank_candidates
from .storage import now, save_hash

DIMENSION = 384
PIPELINE = 'review-sentences-v1'
MAX_SENTENCES = 12_000


class VectorSearchUnavailable(RuntimeError):
    pass


def load_extension(db):
    """Load only the installed package, never a client-supplied path."""
    try:
        import sqlite_vec
        db.enable_load_extension(True)
        try:
            sqlite_vec.load(db)
        finally:
            db.enable_load_extension(False)
    except (ImportError, AttributeError, OSError, RuntimeError, sqlite3.Error) as error:
        raise VectorSearchUnavailable('벡터 검색 준비가 필요해요. requirements-vector.txt 설치와 SQLite 확장 지원을 확인해 주세요.') from error


def vector_blob(vector):
    if (len(vector) != DIMENSION or any(type(v) not in (int, float) or not isfinite(v) for v in vector)
            or not any(vector)):
        raise VectorSearchUnavailable('문장 벡터의 차원이나 값이 올바르지 않아요. 분석 모델을 확인해 주세요.')
    norm = sqrt(sum(v * v for v in vector))
    if not isfinite(norm) or norm == 0:
        raise VectorSearchUnavailable('문장 벡터를 비교할 수 없어요.')
    return struct.pack(f'<{DIMENSION}f', *(v / norm for v in vector))


def sentences(text):
    """Keep exact contiguous source quotes; do not truncate away negation."""
    seen = set()
    for match in re.finditer(r'[^.!?。\n;]+[.!?。;]?', text):
        quote = match.group().strip()
        if 2 <= len(quote) <= 600 and quote not in seen:
            seen.add(quote)
            yield quote


def reference_items(originals):
    """Show bounded excerpts from this section without inferring a feature."""
    items = []
    for row in originals:
        quote = next(sentences(row['text']), None)
        if quote:
            items.append({'reviewId': row['id'], 'quote': quote})
        if len(items) == 2:
            break
    return items


def bucket(value):
    return 0 if value < .34 else 1 if value < .67 else 2


class ReviewVectorStore:
    def __init__(self, store):
        # Both possible parent tables must exist, including in ordinary demo mode.
        from .prepared_data import PreparedStore
        PreparedStore(store)
        self.store = store
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS review_vector_sets(
                    id TEXT PRIMARY KEY,
                    prepared_id TEXT REFERENCES prepared_analyses(id) ON DELETE CASCADE,
                    batch_id TEXT REFERENCES review_batches(id) ON DELETE CASCADE,
                    model TEXT NOT NULL, revision TEXT NOT NULL,
                    sentence_count INTEGER NOT NULL, created_at TEXT NOT NULL,
                    CHECK ((prepared_id IS NULL) != (batch_id IS NULL)));
                CREATE TABLE IF NOT EXISTS review_sentence_vectors(
                    set_id TEXT NOT NULL REFERENCES review_vector_sets(id) ON DELETE CASCADE,
                    review_id TEXT NOT NULL, section_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    text TEXT NOT NULL, embedding BLOB NOT NULL CHECK(length(embedding)=1536),
                    PRIMARY KEY(set_id, review_id, ordinal));
                CREATE INDEX IF NOT EXISTS sentence_vectors_by_section
                    ON review_sentence_vectors(set_id, section_id);
            ''')

    def source_rows(self, kind, identifier, current):
        """Prepared IDs must ONLY come from the caller's validated journey context."""
        with self.store.connection() as db:
            if kind == 'prepared':
                return [dict(r) for r in db.execute(
                    'SELECT id,section_id AS sectionId,text FROM prepared_reviews WHERE analysis_id=? ORDER BY id', (identifier,))]
            if kind != 'batch':
                raise ValueError('unsupported evidence source')
            parent = db.execute('SELECT owner_id,source FROM review_batches WHERE id=?', (identifier,)).fetchone()
            if not parent or not (parent['owner_id'] == current['id'] or
                                  parent['owner_id'] is None and parent['source'] == 'synthetic'):
                raise ValueError('evidence source not owned')
            if parent['source']=='user-provided-school-local':
                return [dict(r) for r in db.execute(
                    'SELECT id,section_id AS sectionId,text FROM local_review_rows WHERE batch_id=? ORDER BY id',(identifier,))]
            return [dict(r) for r in db.execute(
                'SELECT id,section_id AS sectionId,text FROM reviews WHERE batch_id=? ORDER BY id', (identifier,))]

    def ensure_index(self, kind, identifier, reviews, analysis, embedder):
        meta = analysis['meta']
        if getattr(embedder,'grounding_required',False) is True and meta.get('analysisRevision')!=embedder.analysis_revision:
            raise VectorSearchUnavailable('근거 판정 모델이나 정책이 바뀌었어요. 강의평을 다시 분석해 주세요.')
        if (meta.get('analyzer') != 'sbert-hybrid' or meta.get('model') != embedder.model_name
                or meta.get('modelRevision') != embedder.model_revision):
            raise VectorSearchUnavailable('연결된 분석과 현재 임베딩 모델이 달라요. 같은 모델로 자료를 다시 준비해 주세요.')
        key = save_hash({'source': kind, 'id': identifier, 'rows': reviews,
                         'model': embedder.model_name, 'revision': embedder.model_revision,
                         'pipeline': PIPELINE})
        with self.store.connection() as db:
            load_extension(db)
            cached = db.execute('SELECT sentence_count FROM review_vector_sets WHERE id=?', (key,)).fetchone()
            count = db.execute('SELECT count(*) FROM review_sentence_vectors WHERE set_id=?', (key,)).fetchone()[0]
            if cached and cached[0] == count:
                return key, True, count
        rows = [(r['id'], r['sectionId'], i, text)
                for r in reviews for i, text in enumerate(sentences(r['text']))]
        if len(rows) > MAX_SENTENCES:
            raise VectorSearchUnavailable('문장 검색 준비 한도를 넘었어요. 강의평 묶음을 나누어 준비해 주세요.')
        encoded = []
        for offset in range(0, len(rows), 64):
            batch = rows[offset:offset + 64]
            vectors = embedder.encode([r[3] for r in batch])
            if len(vectors) != len(batch):
                raise VectorSearchUnavailable('문장과 벡터 개수가 일치하지 않아요.')
            encoded.extend((*r, vector_blob(v)) for r, v in zip(batch, vectors))
        with self.store.connection(write=True) as db:
            # Atomic replacement also repairs an incomplete/corrupt derived set.
            db.execute('DELETE FROM review_vector_sets WHERE id=?', (key,))
            db.execute('INSERT INTO review_vector_sets VALUES (?,?,?,?,?,?,?)',
                       (key, identifier if kind == 'prepared' else None,
                        identifier if kind == 'batch' else None,
                        embedder.model_name, embedder.model_revision, len(rows), now()))
            db.executemany('INSERT INTO review_sentence_vectors VALUES (?,?,?,?,?,?)',
                           [(key, *r) for r in encoded])
        return key, False, len(rows)

    def search(self, key, section_id, query_vector, limit=12):
        """Filter BEFORE ranking: no other section/user/term competes for top-k."""
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError('invalid evidence limit')
        with self.store.connection() as db:
            load_extension(db)
            rows = db.execute('''SELECT review_id,text,
                    vec_distance_cosine(embedding, ?) AS distance
                FROM review_sentence_vectors WHERE set_id=? AND section_id=?
                ORDER BY distance,review_id,ordinal LIMIT ?''',
                (vector_blob(query_vector), key, section_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def evidence(self, kind, identifier, current, analysis, section, targets, embedder):
        reviews = self.source_rows(kind, identifier, current)
        key, cached, count = self.ensure_index(kind, identifier, reviews, analysis, embedder)
        originals = {r['id']: r for r in reviews if r['sectionId'] == section['id']}
        groups = []
        profile = analysis['profiles'].get(section['id'], {})
        for feature, target in sorted(targets.items(), key=lambda item: -item[1].get('weight', 1)):
            wanted = target.get('value')
            if wanted is None or target.get('weight', 1) <= 0:
                continue
            query = PHRASES[feature][bucket(wanted)]
            candidates = self.search(key, section['id'], embedder.vector(query))
            candidates, rerank = rerank_candidates(query, candidates)
            items, seen_reviews = [], set()
            for row in candidates:
                original = originals.get(row['review_id'])
                quote = row['text']
                if not original or quote not in original['text'] or row['review_id'] in seen_reviews:
                    continue
                # Structured extraction must retain whole-review context. Never
                # reinterpret a retrieved sentence in isolation (e.g. a hearsay
                # clause followed by its correction in the next sentence).
                source = original['text'] if getattr(embedder,'whole_review_required',False) is True else quote
                votes, mentioned = review_votes(source,feature,
                    analyzer=analysis['meta'].get('analyzer','rules'),embedder=embedder)
                if getattr(embedder,'whole_review_required',False) is True:
                    votes=[v for v in votes if v['quote'] in quote or quote in v['quote']]
                    if votes:
                        quote=votes[0]['quote']
                    else:
                        continue
                if not mentioned and not votes:
                    continue
                values = {v['value'] for v in votes}
                value = next(iter(values)) if len(values) == 1 else None
                relation = ('unconfirmed' if value is None else
                            'aligned' if bucket(wanted) == bucket(value) else 'different')
                items.append({'reviewId': row['review_id'], 'quote': quote,
                    'relation': relation, 'estimatedValue': value,
                    'similarity': round(1 - row['distance'], 4),
                    **({'rerankScore': row['rerankScore']} if 'rerankScore' in row else {})})
                if analysis['meta'].get('privateReviewPilot') or analysis['meta'].get('privateLocalReviews'):
                    review_term = analysis['meta'].get('reviewMetadata',{}).get(row['review_id'],{}).get('term')
                    items[-1].update(reviewTerm=review_term,
                        historical=review_term != analysis['meta'].get('referenceTerm'),
                        professorAttribution='user-specified-unverified')
                seen_reviews.add(row['review_id'])
                if len(items) == 2:
                    break
            feature_profile = profile.get('featureProfiles', {}).get(feature, {})
            groups.append({'feature': feature, 'label': FEATURES[feature], 'wanted': wanted,
                'actual': feature_profile.get('value'), 'status': feature_profile.get('status', 'missing'),
                'support': feature_profile.get('support', 0), 'items': items, 'reranker': rerank})
        return {'status': 'ready', 'groups': groups,
                'referenceItems': reference_items(originals.values()) if not any(g['items'] for g in groups) else [],
                'meta': {
            'engine': 'sqlite-vec', 'search': 'exact-cosine', 'dimension': DIMENSION,
            'model': embedder.model_name, 'indexCached': cached, 'sentenceCount': count,
            'synthetic': analysis['meta']['source'] == 'synthetic', 'sourceVerified': False,
            **({'privateReviewPilot':True,'rightsConfirmed':False}
               if analysis['meta'].get('privateReviewPilot') else {}),
            **({'privateLocalReviews':True,'rightsConfirmed':False}
               if analysis['meta'].get('privateLocalReviews') else {}),
            'notice': '문장 유사도는 정확도나 만족 확률이 아닙니다. 일부 관련 문장이며 전체 강의평을 대표하지 않습니다.'}}
