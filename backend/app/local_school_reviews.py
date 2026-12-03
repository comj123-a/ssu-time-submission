"""Reuse explicit local pilot inputs against exact real school offerings, privately."""
from copy import deepcopy
import json
from pathlib import Path
import re
import secrets
import unicodedata
from .review_pilot import parse_document
from .review_jobs import WorkCache
from .reviews import analyze_reviews,validate_reviews,RULES_VERSION
from .review_embeddings import get_embedder
from .review_vectors import vector_blob
from .school_catalog import SchoolStore
from .school_reviews import SchoolReviewStore
from .prepared_data import PreparedStore
from .storage import dumps,now,save_hash

ROOT=Path(__file__).resolve().parents[2]
SOURCE='user-provided-school-local'
NOTICE='제공 강의평 개인 연결 · 같은 과목·교수의 분반에 공통 적용 · 원래 수강 학기 보존 · 해석/출처/분반별 차이 미검증'
normalize=lambda text:re.sub(r'\s+','',unicodedata.normalize('NFKC',text)).casefold()


def local_sources():
    base=(ROOT/'data/private').resolve()
    paths=[base/'review-pilot-input.json',*(base/'review-pilots').glob('*/input.json')]
    output={}
    for path in paths[:10]:
        if not path.is_file() or not path.resolve().is_relative_to(base) or path.stat().st_size>300_000:continue
        try:document=parse_document(path.read_text(encoding='utf-8-sig'))
        except (ValueError,OSError):continue
        identifier=save_hash(document.model_dump(mode='json'))
        output[identifier]=document
    return output


def identities(catalog,section_ids):
    return {s['id']:{'course':{k:c.get(k) for k in ('id','code','name','credits','category')},
        'section':{k:s.get(k) for k in ('id','division','professors','professor','meetings')}}
        for c in catalog for s in c['sections'] if s['id'] in section_ids}


class LocalSchoolReviews:
    def __init__(self,store):
        self.store=store;self.school=SchoolStore(store)
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS local_school_review_bindings(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    snapshot_hash TEXT NOT NULL,data TEXT NOT NULL,
                    batch_id TEXT NOT NULL REFERENCES review_batches(id) ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS local_review_rows(
                    batch_id TEXT NOT NULL REFERENCES review_batches(id) ON DELETE CASCADE,
                    id TEXT NOT NULL,section_id TEXT NOT NULL,text TEXT NOT NULL,vector TEXT NOT NULL,
                    PRIMARY KEY(batch_id,id));
                CREATE TABLE IF NOT EXISTS local_review_documents(
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    id TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(user_id,id));
            ''')

    def sources(self,current):
        sources=local_sources()
        with self.store.connection() as db:
            rows=db.execute('SELECT id,data FROM local_review_documents WHERE user_id=?',(current['id'],)).fetchall()
        for row in rows:
            document=parse_document(row['data'])
            if save_hash(document.model_dump(mode='json'))!=row['id']:raise ValueError('보관 원문 식별자를 확인해 주세요.')
            sources[row['id']]=document
        return sources

    def catalog(self,current):
        if current['mode']!='usaint':raise ValueError('학교 로그인 후 현재 과목 목록에서 연결해 주세요.')
        data=self.school.candidates(current)
        try:context=PreparedStore(self.store).context(current)
        except ValueError:context=None
        if not context:
            context=self.school.planning_context(current)
            if context:context=SchoolReviewStore(self.store).apply(current,context)
        if not data or not context:raise ValueError('현재 학기의 과목 목록을 먼저 불러와 주세요.')
        if context['meta'].get('reviewAnalysis') and not context['meta'].get('privateLocalReviews'):
            raise ValueError('다른 검수 강의평 분석이 이미 연결되어 있어요. 해당 연결을 먼저 확인해 주세요.')
        return data,context['catalog']

    def matching_analysis(self,current,row,plan,catalog,term):
        if not row or identities(catalog,set(plan['identities']))!=plan['identities']:
            return None
        analysis=self.store.batch(row['batch_id'],current['id'])
        if not analysis:
            return None
        reference=analysis['meta'].get('referenceTerm')
        if reference and reference!=term:
            return None
        # A fresh academic profile can still use the same account's exact offering links.
        if row['snapshot_hash']!=save_hash(current['snapshot']) and (
            not term or reference!=term or analysis['meta'].get('source')!=SOURCE):
            return None
        return analysis

    def preview(self,current):
        data,catalog=self.catalog(current);sources=self.sources(current);output=[]
        for identifier,document in sources.items():
            matches=[(c,s) for c in catalog if normalize(c['name'])==normalize(document.courseName)
                for s in c['sections'] if {normalize(p) for p in s.get('professors',[])}=={normalize(p) for p in document.professors}]
            ambiguous=len({c['id'] for c,s in matches})>1
            output.append({'id':identifier,'courseName':document.courseName,'professors':document.professors,
                'reviewCount':len(document.reviews),'ready':bool(matches) and not ambiguous,
                'message':'과목 코드가 여러 개여서 자동 연결하지 않아요.' if ambiguous else '과목·교수 일치' if matches else '현재 목록에 같은 과목·교수의 분반이 없어요.',
                'sections':[{'id':s['id'],'courseId':c['id'],'division':s['division'],'credits':c['credits'],
                    'meetings':s['meetings']} for c,s in matches] if not ambiguous else []})
        with self.store.connection() as db:
            row=db.execute('SELECT * FROM local_school_review_bindings WHERE user_id=?',(current['id'],)).fetchone()
        plan=json.loads(row['data']) if row else None
        connected=bool(self.matching_analysis(current,row,plan,catalog,data['term']))
        return {'dataVersion':data['version'],'sources':output,'connected':connected,'staleBinding':bool(row and not connected),
            'connectedSections':len(plan['identities']) if connected else 0,'notice':NOTICE}

    def plan(self,current,payload):
        preview=self.preview(current)
        if payload['dataVersion']!=preview['dataVersion']:raise ValueError('과목 목록이 바뀌었어요. 다시 확인해 주세요.')
        ids=payload['sourceIds'];available={r['id']:r for r in preview['sources'] if r['ready']}
        if not ids or len(ids)!=len(set(ids)) or any(i not in available for i in ids):
            raise ValueError('같은 과목·교수의 분반이 확인된 기존 강의평만 연결할 수 있어요.')
        _,catalog=self.catalog(current)
        sections={i:[s['id'] for s in available[i]['sections']] for i in ids}
        all_ids={s for values in sections.values() for s in values}
        # Two source files for the same offering require explicit consolidation, never double voting.
        if sum(map(len,sections.values()))!=len(all_ids):raise ValueError('같은 분반의 중복 원문 묶음을 먼저 정리해 주세요.')
        return {'snapshot':save_hash(current['snapshot']),'sections':sections,'identities':identities(catalog,all_ids)}

    def perform(self,current,payload,task,*,model=None):
        plan=self.plan(current,payload);documents=self.sources(current);data,catalog=self.catalog(current)
        rows=[];metadata={};original_count=0
        for source_id,section_ids in plan['sections'].items():
            document=documents[source_id];original_count+=len(document.reviews)
            for section_id in section_ids:
                for review in document.reviews:
                    identifier=save_hash({'source':source_id,'review':review.id,'section':section_id})
                    rows.append({'id':identifier,'sectionId':section_id,'text':review.text.strip()})
                    metadata[identifier]={'term':review.term.model_dump(),'sourceReviewId':review.id,
                        'professorAttribution':'user-specified-unverified','sharedAcrossDivisions':True}
        if len(rows)>2000:raise ValueError('한 번에 연결할 원문 범위를 줄여 주세요.')
        rows,duplicates=validate_reviews(rows,catalog,max_reviews=2000)
        metadata={row['id']:metadata[row['id']] for row in rows}
        task.progress('로컬 분석 모델 준비 중')
        model=model or get_embedder();task.check()
        revision=save_hash({'model':model.model_name,'revision':getattr(model,'analysis_revision',model.model_revision),'rules':RULES_VERSION})
        cache=WorkCache(self.store,current['id'],revision,task.check)
        analysis=analyze_reviews(rows,catalog,analyzer='sbert-hybrid',embedder=model,source=SOURCE,max_reviews=2000,
            cancel_check=task.check,vote_cache=cache,
            progress=lambda done,total:task.progress('강의평 문맥·항목 확인 중',done,total))
        vectors=[]
        for index,row in enumerate(rows):
            task.check();cached=cache.read(row['text'],'embedding')
            vector=cached if cached is not None else model.encode([row['text']])[0]
            vector_blob(vector)
            if cached is None:cache.write(row['text'],'embedding',vector)
            vectors.append(vector);task.progress('임베딩 벡터 저장 준비',index+1,len(rows))
        task.check()
        fresh_documents=self.sources(current)
        if any(i not in fresh_documents for i in payload['sourceIds']):raise ValueError('기존 원문이 바뀌었어요.')
        with self.store.connection() as db:
            expected_catalog=db.execute('SELECT data FROM school_candidates WHERE user_id=?',(current['id'],)).fetchone()['data']
        _,fresh=self.catalog(current)
        if identities(fresh,set(plan['identities']))!=plan['identities']:raise ValueError('연결 대상 분반이 바뀌었어요.')
        batch_id=secrets.token_hex(16)
        analysis['meta'].update(batchId=batch_id,privateLocalReviews=True,rightsConfirmed=False,sourceVerified=False,
            professorAttribution='user-specified-unverified',reviewMetadata=metadata,
            originalReviewCount=original_count,vectorCount=len(vectors),vectorDimension=384,
            referenceTerm=data['term'],warning=NOTICE,sourceIds=payload['sourceIds'])
        task.committing()
        with self.store.connection(write=True) as db:
            task.check(db)
            owner=db.execute('SELECT snapshot FROM users WHERE id=?',(current['id'],)).fetchone()
            if not owner or save_hash(json.loads(owner['snapshot']))!=plan['snapshot']:raise ValueError('학교 계정 정보가 바뀌었어요.')
            latest=db.execute('SELECT data FROM school_candidates WHERE user_id=?',(current['id'],)).fetchone()
            if not latest or latest['data']!=expected_catalog:
                raise ValueError('현재 과목 목록이 바뀌었어요.')
            if db.execute('SELECT count(*) FROM review_batches WHERE owner_id=? AND source=?',(current['id'],SOURCE)).fetchone()[0]>=20:
                raise ValueError('개인 분석 저장 한도에 도달했어요.')
            db.execute('INSERT INTO review_batches(id,owner_id,source,analyzer,fingerprint,analysis,created_at) VALUES (?,?,?,?,?,?,?)',
                (batch_id,current['id'],SOURCE,'sbert-hybrid',analysis['meta']['fingerprint'],dumps(analysis),now()))
            db.executemany('INSERT INTO local_review_rows VALUES (?,?,?,?,?)',
                [(batch_id,r['id'],r['sectionId'],r['text'],dumps(vectors[i])) for i,r in enumerate(rows)])
            db.executemany('INSERT OR IGNORE INTO local_review_documents VALUES (?,?,?)',
                [(current['id'],key,documents[key].model_dump_json()) for key in payload['sourceIds']
                    if key==save_hash(documents[key].model_dump(mode='json'))])
            db.execute('INSERT INTO local_school_review_bindings VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET snapshot_hash=excluded.snapshot_hash,data=excluded.data,batch_id=excluded.batch_id',
                (current['id'],plan['snapshot'],dumps(plan),batch_id))
        return {'message':'기존 강의평을 실제 분반에 연결했어요. 다시 추천하면 반영됩니다.',
            'batchId':batch_id,'originalReviewCount':original_count,'linkedSections':len(plan['identities']),
            'vectorCount':len(vectors),'deduplicatedRows':duplicates,'reusedItems':cache.hits,'notice':NOTICE}

    def apply(self,current,context):
        with self.store.connection() as db:
            row=db.execute('SELECT * FROM local_school_review_bindings WHERE user_id=?',(current['id'],)).fetchone()
        plan=json.loads(row['data']) if row else None
        if context['meta'].get('reviewAnalysis') and not context['meta'].get('privateLocalReviews'):return context
        analysis=self.matching_analysis(current,row,plan,context['catalog'],context['meta'].get('term'))
        if not analysis:return context
        analysis['meta'].setdefault('referenceTerm',context['meta'].get('term'))
        output=deepcopy(context)
        for c in output['catalog']:
            for s in c['sections']:
                profile=analysis['profiles'].get(s['id']) if s['id'] in plan['identities'] else None
                if profile:
                    s.update(reviewProfile=profile,features=profile['features'] if any(v is not None for v in profile['features'].values()) else None,
                        featureSource='review-sbert-hybrid',evidenceCount=profile['reviewCount'])
        output['meta'].update(reviewAnalysis=analysis['meta'],privateLocalReviews=True,
            featureSource='review-sbert-hybrid',embeddingsConnected=True,warning=NOTICE,
            policyVersion=save_hash({'policy':context['meta'].get('policyVersion'),'localBatch':row['batch_id']}))
        return output

    def unbind(self,current,*,worker=None):
        with self.store.connection(write=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_analysis_jobs'").fetchone():
                active=db.execute("SELECT worker FROM local_analysis_jobs WHERE user_id=? AND state IN ('queued','running','committing')",(current['id'],)).fetchall()
                if any(worker is None or row['worker']==worker for row in active):
                    raise ValueError('진행 중인 분석을 취소하고 종료를 확인한 뒤 연결을 해제해 주세요.')
                # An abandoned process must not publish a new binding after this unbind.
                db.execute("UPDATE local_analysis_jobs SET cancel_requested=1 WHERE user_id=? AND state IN ('queued','running','committing')",(current['id'],))
            db.execute('DELETE FROM local_school_review_bindings WHERE user_id=?',(current['id'],))
        return {'ok':True,'message':'현재 계정의 추천 연결만 해제했어요. 기존 원문과 분석은 보존됩니다.'}
