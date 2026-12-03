"""Owned recommendation receipts/feedback and bounded operational timings."""
import json
import secrets
from .storage import dumps,now,save_hash,without_review_text

REASONS={'time':'시간대','gaps':'공강·빈 시간','taste':'수업 취향','credits':'학점','courses':'과목 구성','other':'기타'}


class FeedbackConflict(ValueError):pass


class Observatory:
    def __init__(self,store):
        self.store=store
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS recommendation_receipts(
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    data TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS recommendation_feedback(
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    receipt_id TEXT NOT NULL REFERENCES recommendation_receipts(id) ON DELETE CASCADE,
                    plan_id TEXT NOT NULL,data TEXT NOT NULL,revision INTEGER NOT NULL,updated_at TEXT NOT NULL,
                    UNIQUE(user_id,receipt_id,plan_id));
                CREATE TABLE IF NOT EXISTS recommendation_timings(
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    data TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS benchmark_runs(
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    data TEXT NOT NULL,created_at TEXT NOT NULL);
            ''')

    def issue(self,current,payload,result):
        if not result['plans']:return None
        meta=result['meta'];review=meta.get('reviewAnalysis') or {}
        data={'versions':{k:meta.get(k) for k in ('dataVersion','policyVersion','recommendationVersion','sample','term')},
            'reviewVersion':review.get('reviewVersion') or review.get('analysisId') or review.get('fingerprint'),
            'request':payload,'plans':[{k:p.get(k) for k in ('id','title','score','credits','metrics','sections')} for p in result['plans']]}
        data=without_review_text(data)
        for plan in data['plans']:
            plan['sections']=[{k:s.get(k) for k in ('id','courseId','courseName','professor','division','meetings')} for s in plan['sections']]
        identifier=save_hash({'owner':current['id'],'data':data})
        with self.store.connection(write=True) as db:
            db.execute('INSERT OR IGNORE INTO recommendation_receipts VALUES (?,?,?,?)',(identifier,current['id'],dumps(data),now()))
            # Keep all feedback parents, and only the latest 100 unused receipts.
            db.execute('DELETE FROM recommendation_receipts WHERE user_id=? AND id NOT IN (SELECT receipt_id FROM recommendation_feedback WHERE user_id=?) AND id NOT IN (SELECT id FROM recommendation_receipts WHERE user_id=? ORDER BY rowid DESC LIMIT 100)',(current['id'],)*3)
        return identifier

    def receipt(self,current,identifier,db=None):
        if db is None:
            with self.store.connection() as connection:return self.receipt(current,identifier,connection)
        row=db.execute('SELECT data FROM recommendation_receipts WHERE id=? AND user_id=?',(identifier,current['id'])).fetchone()
        if not row:raise ValueError('현재 계정에 제시된 추천 결과가 없어요. 다시 추천해 주세요.')
        return json.loads(row['data'])

    def feedback(self,current,receipt,plan):
        value=self.receipt(current,receipt)
        if plan not in {p['id'] for p in value['plans']}:raise ValueError('제시되지 않은 시간표에는 피드백을 남길 수 없어요.')
        with self.store.connection() as db:
            row=db.execute('SELECT * FROM recommendation_feedback WHERE user_id=? AND receipt_id=? AND plan_id=?',(current['id'],receipt,plan)).fetchone()
        return {'revision':row['revision'] if row else 0,'value':json.loads(row['data']) if row else None}

    def save_feedback(self,current,body):
        data={k:body[k] for k in ('rating','decision','reasons','comment')};data['comment']=data['comment'].strip();data['reasons']=sorted(data['reasons'])
        if len(set(data['reasons']))!=len(data['reasons']) or any(k not in REASONS for k in data['reasons']):raise ValueError('피드백 이유를 확인해 주세요.')
        with self.store.connection(write=True) as db:
            receipt=self.receipt(current,body['receiptId'],db)
            if body['planId'] not in {p['id'] for p in receipt['plans']}:raise ValueError('제시되지 않은 시간표예요.')
            row=db.execute('SELECT * FROM recommendation_feedback WHERE user_id=? AND receipt_id=? AND plan_id=?',(current['id'],body['receiptId'],body['planId'])).fetchone()
            revision=row['revision'] if row else 0
            if row and json.loads(row['data'])==data:return {'ok':True,'revision':revision,'replayed':True}
            if revision!=body['expectedRevision']:raise FeedbackConflict('다른 화면에서 피드백을 수정했어요. 최신 값을 불러와 주세요.')
            if not row and db.execute('SELECT count(*) FROM recommendation_feedback WHERE user_id=?',(current['id'],)).fetchone()[0]>=100:raise ValueError('피드백은 최대 100개예요. 이전 기록을 정리해 주세요.')
            identifier=row['id'] if row else secrets.token_hex(16)
            db.execute('INSERT INTO recommendation_feedback VALUES (?,?,?,?,?,?,?) ON CONFLICT(user_id,receipt_id,plan_id) DO UPDATE SET data=excluded.data,revision=excluded.revision,updated_at=excluded.updated_at',
                (identifier,current['id'],body['receiptId'],body['planId'],dumps(data),revision+1,now()))
        return {'ok':True,'revision':revision+1,'message':'피드백을 저장했어요. 추천 점수나 모델을 자동 변경하지는 않습니다.'}

    def feedback_list(self,current):
        with self.store.connection() as db:
            rows=db.execute('SELECT f.*,r.data AS receipt FROM recommendation_feedback f JOIN recommendation_receipts r ON r.id=f.receipt_id WHERE f.user_id=? ORDER BY f.updated_at DESC',(current['id'],)).fetchall()
        items=[{'id':r['id'],'receiptId':r['receipt_id'],'planId':r['plan_id'],'revision':r['revision'],'date':r['updated_at'],'value':json.loads(r['data']),
            'context':json.loads(r['receipt'])} for r in rows]
        count=len(items)
        return {'items':items,'summary':{'count':count,'meanRating':sum(i['value']['rating'] for i in items)/count if count else None,
            'chosen':sum(i['value']['decision']=='chosen' for i in items)},'reasons':REASONS,
            'notice':'현재 계정이 직접 남긴 피드백입니다. 전체 사용자 만족도나 추천 정확도를 뜻하지 않습니다.'}

    def delete_feedback(self,current,identifier):
        with self.store.connection(write=True) as db:
            return bool(db.execute('DELETE FROM recommendation_feedback WHERE id=? AND user_id=?',(identifier,current['id'])).rowcount)

    def timing(self,current,data):
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO recommendation_timings VALUES (?,?,?,?)',(secrets.token_hex(16),current['id'],dumps(data),now()))
            db.execute('DELETE FROM recommendation_timings WHERE user_id=? AND id NOT IN (SELECT id FROM recommendation_timings WHERE user_id=? ORDER BY rowid DESC LIMIT 100)',(current['id'],)*2)

    def timings(self,current):
        with self.store.connection() as db:
            return [{'date':r['created_at'],**json.loads(r['data'])} for r in db.execute('SELECT data,created_at FROM recommendation_timings WHERE user_id=? ORDER BY rowid DESC LIMIT 30',(current['id'],))]

    def benchmark_history(self,current):
        with self.store.connection() as db:
            return [{'id':r['id'],'date':r['created_at'],'report':json.loads(r['data'])} for r in db.execute('SELECT * FROM benchmark_runs WHERE user_id=? ORDER BY rowid DESC LIMIT 10',(current['id'],))]
