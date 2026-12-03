"""Explicit private evaluation of user-supplied reviews, never a school-data import.

The ordinary authorized import contract is unchanged. This separate pilot keeps
rights unverified, original terms and manual attribution, with private-owner batches.
"""
from copy import deepcopy
from collections import Counter
import json
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator
from .data_contracts import Contract, Identifier, Name, Term
from .prepared_data import read_json
from .review_embeddings import get_embedder
from .reviews import RULES_VERSION, analyze_reviews, apply_profiles, validate_reviews
from .storage import dumps, now, save_hash

ROOT = Path(__file__).resolve().parents[2]
SOURCE = 'user-provided-private-pilot'
PIPELINE = 'private-review-pilot-v1'
NOTICE = ('사용자 제공 강의평 개인 검수 · 원래 학기 보존 · 교수 연결은 사용자 지정/독립 확인 전. '
          '표시 시간·3학점은 웹 연동 검수용 임시 설정이며 실제 개설 분반/수강 자격을 확인한 결과가 아닙니다. '
          '원문 사용 권한은 미확인 상태이며 외부 공유/배포용 자료가 아닙니다.')


class PilotReview(Contract):
    id: Annotated[Identifier, Field(max_length=64)]
    text: Annotated[StrictStr, Field(min_length=1, max_length=2000)]
    term: Term
    rating: Annotated[StrictInt, Field(ge=1, le=5)] | None = None
    sourceImages: Annotated[list[Identifier], Field(min_length=1, max_length=10)]


class PilotDocument(Contract):
    schemaVersion: Literal['ssu-private-review-pilot-v1']
    scope: Literal['private-local-evaluation']
    courseName: Name
    professors: Annotated[list[Name], Field(min_length=1, max_length=6)]
    professorAttribution: Literal['user-specified-unverified']
    referenceTerm: Term
    storageConsent: StrictBool
    rightsConfirmed: StrictBool = False
    transcriptionVerifiedByUser: StrictBool = False
    reviews: Annotated[list[PilotReview], Field(min_length=1, max_length=100)]

    @model_validator(mode='after')
    def private_only(self):
        if not self.storageConsent or self.rightsConfirmed:
            raise ValueError('private pilot requires explicit storage consent and unverified rights')
        if len({r.id for r in self.reviews}) != len(self.reviews): raise ValueError('duplicate review ID')
        if any(not r.text.strip() for r in self.reviews): raise ValueError('blank review')
        if len(set(self.professors)) != len(self.professors): raise ValueError('duplicate professor')
        return self


def parse_document(raw):
    return PilotDocument.model_validate_json(dumps(read_json(raw, limit=300_000)))


def validate_database(path):
    resolved = Path(path).resolve()
    roots = ((ROOT/'data/private/review-pilots').resolve(), (ROOT/'artifacts').resolve())
    if (not any(resolved.is_relative_to(root) for root in roots)
            or not resolved.name.startswith('review-pilot-') or resolved.suffix != '.sqlite3'):
        raise ValueError('use a separate review-pilot-*.sqlite3 private evaluation database')
    return resolved


def pilot_catalog(document):
    key = save_hash({'course':document.courseName, 'professors':document.professors})[:16]
    identifier = 'pilot-' + key
    return [{'id':identifier, 'code':identifier, 'name':document.courseName,
             'credits':3, 'category':'전공선택', 'eligible':True,
             'description':'웹 연동 검수용 임시 학점·시간. 실제 개설/분반 정보 아님.',
             'sections':[{'id':identifier+'-review', 'division':'검수',
                'professor':' / '.join(document.professors), 'professors':document.professors,
                'meetings':[{'day':0,'start':540,'end':615}],
                'features':None, 'featureSource':'missing'}]}]


class ReviewPilotStore:
    def __init__(self, store):
        validate_database(store.path)
        self.store = store
        with store.connection(write=True) as db:
            if db.execute("SELECT 1 FROM users WHERE mode='usaint' LIMIT 1").fetchone():
                raise ValueError('school users must not enter a private review pilot')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS review_pilot_datasets(
                    id TEXT PRIMARY KEY, document TEXT NOT NULL,
                    owner_id TEXT NOT NULL REFERENCES users(id),
                    batch_id TEXT NOT NULL REFERENCES review_batches(id), created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS review_pilot_bindings(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    dataset_id TEXT NOT NULL REFERENCES review_pilot_datasets(id),
                    batch_id TEXT NOT NULL REFERENCES review_batches(id) ON DELETE CASCADE);
            ''')

    def prepare(self, raw, *, embedder=None):
        document = parse_document(raw)
        model = embedder or get_embedder()
        key = save_hash({'document':document.model_dump(mode='json'), 'model':model.model_name,
                         'revision':getattr(model,'analysis_revision',model.model_revision), 'rules':RULES_VERSION, 'pipeline':PIPELINE})
        with self.store.connection() as db:
            existing = db.execute('SELECT id FROM review_pilot_datasets WHERE id=?',(key,)).fetchone()
        if existing: return self.summary(key) | {'cached':True}
        catalog = pilot_catalog(document)
        section_id = catalog[0]['sections'][0]['id']
        # Overlapping screenshots do not create additional votes. Keep term metadata.
        rows, metadata, seen = [], {}, set()
        for review in document.reviews:
            duplicate = (review.term.year, review.term.semester, re.sub(r'\s+',' ',review.text.strip()))
            if duplicate in seen: continue
            seen.add(duplicate)
            rows.append({'id':review.id,'sectionId':section_id,'text':review.text.strip()})
            metadata[review.id] = {'term':review.term.model_dump(), 'rating':review.rating,
                'sourceImages':review.sourceImages, 'professorAttribution':document.professorAttribution}
        # Existing analyzer deduplication is reflected in the stored source metadata.
        cleaned, duplicates = validate_reviews(rows,catalog,max_reviews=100)
        metadata = {r['id']:metadata[r['id']] for r in cleaned}
        analysis = analyze_reviews(cleaned,catalog,analyzer='sbert-hybrid',embedder=model,source=SOURCE)
        vectors = model.encode([r['text'] for r in cleaned])
        from .review_vectors import vector_blob
        if len(vectors) != len(cleaned): raise ValueError('review/vector count mismatch')
        for vector in vectors: vector_blob(vector)  # finite, nonzero 384-dimensional vectors only
        terms = dict(Counter(f"{m['term']['year']}-{m['term']['semester']}" for m in metadata.values()))
        analysis['meta'].update(privateReviewPilot=True, rightsConfirmed=False, sourceVerified=False,
            storageConsent=True, professorAttribution=document.professorAttribution,
            transcriptionVerifiedByUser=document.transcriptionVerifiedByUser,
            reviewMetadata=metadata, originalTerms=terms, referenceTerm=document.referenceTerm.model_dump(),
            pipelineVersion=PIPELINE, vectorCount=len(vectors), vectorDimension=384,
            duplicatesRemoved=len(document.reviews)-len(cleaned), warning=NOTICE)
        with self.store.connection(write=True) as db:
            course = catalog[0]
            db.execute('INSERT OR IGNORE INTO courses VALUES (?,?)',
                       (course['id'],dumps({k:v for k,v in course.items() if k!='sections'})))
            db.execute('INSERT OR IGNORE INTO sections VALUES (?,?,?)',
                       (section_id,course['id'],dumps(course['sections'][0])))
        _, owner = self.store.create_session(snapshot={'name':'강의평 개인 검수','maxCredits':3})
        batch = self.store.save_batch(cleaned,analysis,owner_id=owner,vectors=vectors,revision=model.model_revision)
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO review_pilot_datasets VALUES (?,?,?,?,?)',
                (key,document.model_dump_json(),owner,batch['meta']['batchId'],now()))
        return self.summary(key) | {'cached':False}

    def dataset(self, identifier=None):
        with self.store.connection() as db:
            row = (db.execute('SELECT * FROM review_pilot_datasets WHERE id=?',(identifier,)).fetchone()
                   if identifier else db.execute('SELECT * FROM review_pilot_datasets ORDER BY created_at DESC LIMIT 1').fetchone())
        if not row: raise ValueError('prepare an explicit private review dataset first')
        return dict(row)

    def summary(self, identifier=None):
        row = self.dataset(identifier)
        document = parse_document(row['document'])
        analysis = self.store.batch(row['batch_id'],row['owner_id'])
        if not analysis: raise ValueError('private pilot batch missing')
        meta = analysis['meta']
        return {'ok':True,'datasetId':row['id'],'source':SOURCE,'courseName':document.courseName,
            'professors':document.professors,'professorAttribution':document.professorAttribution,
            'reviewCount':meta['reviewCount'],'originalTerms':meta['originalTerms'],
            'dimension':meta['vectorDimension'],'rightsConfirmed':False,'sourceVerified':False,
            'transcriptionVerifiedByUser':document.transcriptionVerifiedByUser,
            'academicConnected':False,'realOfferingVerified':False,'notice':NOTICE}

    def context(self, current):
        if current['mode'] != 'sample': raise ValueError('private pilot only, no school identities')
        row = self.dataset()
        document = parse_document(row['document'])
        with self.store.connection() as db:
            binding = db.execute('SELECT * FROM review_pilot_bindings WHERE user_id=? AND dataset_id=?',
                (current['id'],row['id'])).fetchone()
        analysis = self.store.batch(binding['batch_id'],current['id']) if binding else None
        if analysis is None:
            original = self.store.batch(row['batch_id'],row['owner_id'])
            if not original: raise ValueError('private pilot batch missing')
            with self.store.connection() as db:
                reviews = [dict(r) for r in db.execute('SELECT id,section_id AS sectionId,text FROM reviews WHERE batch_id=? ORDER BY id',(row['batch_id'],))]
                vectors_by_id = {r['review_id']:json.loads(r['vector']) for r in db.execute(
                    'SELECT review_id,vector FROM embeddings WHERE batch_id=?',(row['batch_id'],))}
            analysis = deepcopy(original)
            for key in ('batchId','cached','storedAt'): analysis['meta'].pop(key,None)
            analysis = self.store.save_batch(reviews,analysis,owner_id=current['id'],
                vectors=[vectors_by_id[r['id']] for r in reviews], revision=analysis['meta']['modelRevision'])
            with self.store.connection(write=True) as db:
                db.execute('INSERT INTO review_pilot_bindings VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                    'dataset_id=excluded.dataset_id,batch_id=excluded.batch_id',
                    (current['id'],row['id'],analysis['meta']['batchId']))
        return {'catalog':apply_profiles(pilot_catalog(document),analysis),'creditLimit':3,
            'analyzer':'sbert-hybrid','graduationAreas':[],
            'meta':{'dataVersion':row['id'],'sample':True,'privateReviewPilot':True,
                'academicConnected':False,'catalogConnected':False,'sourceVerified':False,
                'eligibilityVerifiedBySchool':False,'analysisId':None,'policyVersion':None,
                'reviewAnalysis':analysis['meta'],'featureSource':'review-sbert-hybrid',
                'embeddingsConnected':True,'warning':NOTICE}}
