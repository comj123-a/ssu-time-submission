"""Private per-review references and rules/semantic comparison. No recommendation edits."""
import json
from pathlib import Path
import secrets
from .storage import dumps,now,save_hash
from .sample_data import FEATURES
from .evaluation_metrics import LABELS,LEVELS,predicted_label,summarize
from .review_embeddings import get_embedder,analysis_revision
from .review_jobs import WorkCache
from .review_vectors import ReviewVectorStore
from .reviews import analyze_reviews,RULES_VERSION

ROOT=Path(__file__).resolve().parents[2]
NOTICE='검수 기준과의 비교입니다. 검수자 독립성·정답 자체의 정확도는 확인하지 않았으며 실제 추천 만족도나 교수 평가 정확도를 뜻하지 않습니다.'


class EvaluationConflict(ValueError):pass


class EvaluationStore:
    def __init__(self,store):
        self.store=store
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS evaluation_references(
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    source_key TEXT NOT NULL,case_id TEXT NOT NULL,labels TEXT NOT NULL,
                    revision INTEGER NOT NULL,updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id,source_key,case_id));
                CREATE TABLE IF NOT EXISTS evaluation_runs(
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    signature TEXT NOT NULL,snapshot TEXT NOT NULL,report TEXT NOT NULL,created_at TEXT NOT NULL,
                    UNIQUE(user_id,signature));
            ''')

    def sources(self,current,material):
        sources=[{'id':'authored','name':'직접 작성한 개발 예제','kind':'synthetic'}]
        if material and material[1] and material[2]:sources.append({'id':'current','name':'현재 연결된 강의평','kind':'connected'})
        with self.store.connection() as db:
            rows=db.execute('SELECT id,analysis,created_at FROM review_batches WHERE owner_id=? ORDER BY created_at DESC LIMIT 20',(current['id'],)).fetchall()
        for row in rows:
            meta=json.loads(row['analysis'])['meta']
            sources.append({'id':'batch:'+row['id'],'name':f"보관 분석 · {row['created_at'][:10]} · {meta.get('reviewCount',0)}개",
                'kind':'archive'})
        return sources

    def dataset(self,current,source,material=None):
        cases=[];kind='private-local'
        if source=='authored':
            value=json.loads((ROOT/'data/examples/review-labels.json').read_text(encoding='utf-8'))
            cases=[{'id':c['id'],'text':c['text'],'courseName':'개발용 예제','professor':'가상 사례',
                'term':None,'baseLabels':c['labels']} for c in value['cases']]
            kind='synthetic'
        else:
            if source=='current':
                if not material or not material[1]:raise ValueError('현재 연결된 강의평이 없어요.')
                _,meta,rows=material
                profiles={s['id']:s.get('reviewProfile',{}) for c in material[0] for s in c['sections']}
            elif source.startswith('batch:'):
                identifier=source[6:];analysis=self.store.batch(identifier,current['id'])
                with self.store.connection() as db:
                    owned=db.execute('SELECT 1 FROM review_batches WHERE id=? AND owner_id=?',(identifier,current['id'])).fetchone()
                if not analysis or not owned:raise ValueError('본인의 보관 분석만 사용할 수 있어요.')
                meta=analysis['meta'];profiles=analysis['profiles']
                rows=ReviewVectorStore(self.store).source_rows('batch',identifier,current)
            else:raise ValueError('평가 자료를 선택해 주세요.')
            seen=set()
            for row in rows:
                profile=profiles.get(row['sectionId'],{})
                term=meta.get('reviewMetadata',{}).get(row['id'],{}).get('term')
                identity={'text':row['text'],'courseName':profile.get('courseName','수업'),
                    'professor':profile.get('professor','교수 미확인'),'term':term}
                identifier=save_hash(identity)
                if identifier in seen:continue
                seen.add(identifier)
                cases.append({'id':identifier,**identity,'baseLabels':dict.fromkeys(FEATURES)})
            if meta.get('source')=='synthetic':kind='synthetic-unlabeled'
        if not cases or len(cases)>100:raise ValueError('웹 평가는 원문 1~100개를 지원해요.')
        source_key=save_hash({'kind':kind,'cases':cases})
        with self.store.connection() as db:
            references={r['case_id']:dict(r) for r in db.execute('SELECT * FROM evaluation_references WHERE user_id=? AND source_key=?',(current['id'],source_key))}
        for case in cases:
            saved=references.get(case['id'])
            case['labels']=json.loads(saved['labels']) if saved else case['baseLabels']
            case['referenceRevision']=saved['revision'] if saved else 0
            case['referenceOrigin']='사용자 검수 기준' if saved else '개발 예제 기준' if source=='authored' else '미검수'
            case.pop('baseLabels')
        version=save_hash({'sourceKey':source_key,'cases':cases})
        return {'source':source,'sourceKey':source_key,'version':version,'kind':kind,'cases':cases,
            'features':FEATURES,'labels':LABELS,'notice':NOTICE,'labelsIndependentlyVerified':False}

    def reference(self,current,dataset,body):
        if body['sourceKey']!=dataset['sourceKey']:raise EvaluationConflict('평가 자료가 바뀌었어요. 다시 불러와 주세요.')
        if body['caseId'] not in {c['id'] for c in dataset['cases']}:raise ValueError('이 평가 자료에 없는 문장이에요.')
        labels=body['labels']
        if set(labels)!=set(FEATURES) or any(v is not None and v not in LABELS for v in labels.values()):raise ValueError('일곱 항목의 검수 기준을 확인해 주세요.')
        with self.store.connection(write=True) as db:
            row=db.execute('SELECT revision FROM evaluation_references WHERE user_id=? AND source_key=? AND case_id=?',(current['id'],dataset['sourceKey'],body['caseId'])).fetchone()
            revision=row[0] if row else 0
            if revision!=body['expectedRevision']:raise EvaluationConflict('다른 탭에서 검수 기준을 바꿨어요. 다시 불러와 주세요.')
            db.execute('INSERT INTO evaluation_references VALUES (?,?,?,?,?,?) ON CONFLICT(user_id,source_key,case_id) DO UPDATE SET labels=excluded.labels,revision=excluded.revision,updated_at=excluded.updated_at',
                (current['id'],dataset['sourceKey'],body['caseId'],dumps(labels),revision+1,now()))
        return {'ok':True,'revision':revision+1}

    @staticmethod
    def signature(snapshot,revision=None):
        return save_hash({'snapshot':snapshot,'rules':RULES_VERSION,'model':revision or analysis_revision()})

    def cached(self,current,snapshot):
        with self.store.connection() as db:
            row=db.execute('SELECT id FROM evaluation_runs WHERE user_id=? AND signature=?',(current['id'],self.signature(snapshot))).fetchone()
        return row[0] if row else None

    def perform(self,current,payload,task,*,model=None):
        snapshot=payload['snapshot'];cases=snapshot['cases'];n=len(cases)*len(FEATURES)
        task.progress('로컬 평가 모델 준비 중',0,n*2)
        model=model or get_embedder();task.check()
        revision=getattr(model,'analysis_revision',model.model_revision)
        cache=WorkCache(self.store,current['id'],save_hash({'evaluation':revision,'rules':RULES_VERSION}),task.check)
        catalog=[{'id':'evaluation','name':'문장별 비교','sections':[{'id':c['id'],'professor':'평가 사례'} for c in cases]}]
        rows=[{'id':c['id'],'sectionId':c['id'],'text':c['text']} for c in cases]
        predictions={};models={}
        for index,analyzer in enumerate(('rules','sbert-hybrid')):
            analysis=analyze_reviews(rows,catalog,analyzer=analyzer,embedder=model if index else None,
                source='private-evaluation',max_reviews=100,cancel_check=task.check,
                vote_cache=cache if index else None,
                progress=lambda done,total,i=index:task.progress('규칙·임베딩/NLI 비교 중',i*n+done,n*2))
            predictions[analyzer]={c['id']:{key:predicted_label(analysis['profiles'][c['id']]['featureProfiles'][key]) for key in FEATURES} for c in cases}
            models[analyzer]={key:analysis['meta'].get(key) for key in ('model','modelRevision','analysisRevision','algorithmVersion','analysisStrategy')}
        report=self.build_report(snapshot,predictions,models)
        signature=self.signature(snapshot,revision);identifier=secrets.token_hex(16)
        task.committing()
        with self.store.connection(write=True) as db:
            task.check(db)
            existing=db.execute('SELECT id FROM evaluation_runs WHERE user_id=? AND signature=?',(current['id'],signature)).fetchone()
            if existing:identifier=existing[0]
            else:
                if db.execute('SELECT count(*) FROM evaluation_runs WHERE user_id=?',(current['id'],)).fetchone()[0]>=20:raise ValueError('평가 이력을 먼저 정리해 주세요.')
                db.execute('INSERT INTO evaluation_runs VALUES (?,?,?,?,?,?)',(identifier,current['id'],signature,dumps(snapshot),dumps(report),now()))
        return {'reportId':identifier,'message':'규칙·임베딩/NLI 비교 결과를 저장했어요.'}

    @staticmethod
    def build_report(snapshot,predictions,models):
        methods={};failures=[]
        for analyzer,values in predictions.items():
            per={};all_pairs=[]
            for feature in FEATURES:
                pairs=[(c['labels'][feature],values[c['id']][feature]) for c in snapshot['cases'] if c['labels'][feature] is not None]
                all_pairs.extend(pairs)
                per[feature]={**summarize(pairs),'totalCells':len(snapshot['cases']),
                    'predictionCoverage':sum(values[c['id']][feature] in LEVELS for c in snapshot['cases'])/len(snapshot['cases'])}
            methods[analyzer]={'overall':{**summarize(all_pairs),'totalCells':len(snapshot['cases'])*len(FEATURES),
                'predictionCoverage':sum(v in LEVELS for row in values.values() for v in row.values())/(len(snapshot['cases'])*len(FEATURES))},'perFeature':per,'model':models[analyzer]}
        for index,case in enumerate(snapshot['cases']):
            for key in FEATURES:
                rule=predictions['rules'][case['id']][key];semantic=predictions['sbert-hybrid'][case['id']][key]
                gold=case['labels'][key]
                if rule!=semantic or gold is not None and (rule!=gold or semantic!=gold):
                    failures.append({'caseIndex':index,'caseId':case['id'],'feature':key,'reference':gold,'rules':rule,'sbert-hybrid':semantic})
        return {'schemaVersion':'ssu-evaluation-report-v1','sourceKey':snapshot['sourceKey'],'datasetVersion':snapshot['version'],
            'kind':snapshot['kind'],'caseCount':len(snapshot['cases']),'features':FEATURES,'labels':LABELS,
            'methods':methods,'predictions':predictions,'differences':failures,'notice':NOTICE,
            'labelsIndependentlyVerified':False,'sourceVerified':False,'createdAt':now()}

    def runs(self,current):
        with self.store.connection() as db:
            return [{'id':r['id'],'date':r['created_at'],'caseCount':json.loads(r['report'])['caseCount']} for r in db.execute('SELECT id,created_at,report FROM evaluation_runs WHERE user_id=? ORDER BY created_at DESC',(current['id'],))]

    def report(self,current,identifier):
        with self.store.connection() as db:
            row=db.execute('SELECT report,snapshot FROM evaluation_runs WHERE id=? AND user_id=?',(identifier,current['id'])).fetchone()
        if not row:raise ValueError('본인의 평가 이력을 찾지 못했어요.')
        return {'id':identifier,'report':json.loads(row['report']),'snapshot':json.loads(row['snapshot'])}

    def delete(self,current,identifier):
        with self.store.connection(write=True) as db:
            return bool(db.execute('DELETE FROM evaluation_runs WHERE id=? AND user_id=?',(identifier,current['id'])).rowcount)
