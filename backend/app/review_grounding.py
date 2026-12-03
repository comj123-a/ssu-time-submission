"""Offline premise/hypothesis verification. Similarity is never an entailment score."""
from collections import OrderedDict
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
from threading import Lock

MODEL_NAME = 'MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7'
UPSTREAM_REVISION = 'b5113eb38ab63efdd7f280f8c144ea8b13f978ce'
DEFAULT_DIRECTORY = Path(__file__).resolve().parents[2]/'models/review-grounding-mdeberta-v3'
FILES = ('README.md','config.json','model.safetensors','special_tokens_map.json',
         'spm.model','tokenizer.json','tokenizer_config.json')
POLICY_VERSION = 'aspect-grounded-claims-v11'
MIN_ENTAILMENT = .80
MIN_LABEL_MARGIN = .30
MIN_LEVEL_MARGIN = .15
MAX_TOKENS = 512
MAX_PAIRS = 16_384
HYPOTHESES = {
 'assignment':(('과제량이 적다.','보고서 부담이 가볍다.','제출할 작업이 드물다.'),
               ('과제량이 보통이다.',),
               ('과제량이 많다.','보고서 작성 부담이 크다.','제출물 작업에 시간이 많이 든다.')),
 'teamwork':(('팀 프로젝트가 없다.','팀플이 없다.','발표가 없다.'),('팀 프로젝트는 한 번 한다.','팀플은 한 번 했다.','발표는 한 번 한다.'),
             ('팀 프로젝트가 많다.','팀플이 많다.','발표가 많다.','팀 프로젝트가 여러 번 있었다.','팀플이 많았다.','팀플을 여러 번 했다.')),
 'exam':(('시험이 쉽다.','시험 부담이 적다.','시험이 없다.','시험이 쉬웠다.'),
         ('시험 난이도가 보통이다.','시험 난이도가 중간 수준이다.'),
         ('시험이 어렵다.','시험 부담이 크다.','시험이 어려웠다.','시험 난이도가 어려웠다.')),
 'difficulty':(('수업 내용을 이해하기 쉽다.','수업 진도를 따라가기 쉽다.','수업 내용을 이해하기 쉬웠다.','설명을 이해하기 쉽다.'),
               ('수업 내용의 난이도가 보통이다.',),
               ('수업 내용을 이해하기 어렵다.','수업 진도를 따라가기 힘들다.','수업 내용을 이해하기 어려웠다.','설명을 이해하기 어렵다.')),
 'grading':(('학점을 짜게 준다.','성적을 엄격하게 매긴다.'),('학점을 보통 수준으로 준다.',),
            ('학점을 후하게 준다.','성적을 넉넉하게 준다.')),
 'attendance':(('출석을 확인하지 않는다.','출결 관리는 자율적이다.'),('출결 관리는 보통이다.',),
               ('출결 관리가 엄격하다.','출석을 매번 확인한다.')),
 'atmosphere':(('분위기가 차분하다.','조용히 설명을 듣는 수업이다.'),('분위기가 보통이다.',),
               ('분위기가 활기차다.','토론이 활발하다.','학생 참여가 활발하다.')),
}

# A review reports the author's assessment; it need not assert an objective
# property. Preserve that attribution in the hypothesis instead of stripping
# "I felt" from the source or relaxing the entailment threshold.
EVALUATION_CLAIMS = {
 'assignment':('과제량이 적다고','과제량이 보통이라고','과제량이 많다고'),
 'teamwork':('팀 활동이나 발표가 없다고','팀 활동이나 발표가 보통 수준이라고','팀 활동이나 발표가 많다고'),
 'exam':('시험이 쉽다고','시험 난이도가 중간 수준이라고','시험이 어렵다고'),
 'difficulty':('수업 내용을 이해하기 쉽다고','수업 내용의 난이도가 보통이라고','수업 내용을 이해하기 어렵다고'),
 'grading':('학점을 짜게 준다고','학점을 보통 수준으로 준다고','학점을 후하게 준다고'),
 'attendance':('출결 관리가 자율적이라고','출결 관리가 보통이라고','출결 관리가 엄격하다고'),
 'atmosphere':('수업 분위기가 차분하다고','수업 분위기가 보통이라고','수업 분위기가 활기차다고'),
}
HYPOTHESES={feature:tuple(group+(f'작성자는 {claim} 평가한다.',)
    for group,claim in zip(groups,EVALUATION_CLAIMS[feature])) for feature,groups in HYPOTHESES.items()}


def claim_hypotheses(premise,feature):
    # An attributed assessment is a different proposition from a direct claim.
    # Do not let the attributed medium paraphrase blur a plain easy/hard claim.
    personal=bool(re.search(r'제\s*기준|내\s*기준|저는|나는|느꼈|느끼',premise))
    return tuple(group[-1:] if personal else group[:-1] for group in HYPOTHESES[feature])

PRESENCE = {
 'assignment':'학생에게 제출해야 하는 과제가 부과된다.',
 'teamwork':'학생들이 팀 과제나 발표를 한다.',
 'exam':'시험의 난이도나 시험 부담에 대한 평가이다.',
 'difficulty':'수업 내용을 이해하는 난이도에 대한 평가이다.',
 'grading':'성적을 주는 기준에 대한 평가이다.',
 'attendance':'출결 관리 방식에 대한 평가이다.',
 'atmosphere':'수업에서 학생들의 참여와 활동 분위기에 대한 평가이다.',
}


class GroundingUnavailable(RuntimeError):
    pass


def policy_fingerprint():
    return sha256(json.dumps({'version':POLICY_VERSION,'hypotheses':HYPOTHESES,'presence':PRESENCE,
        'entailment':MIN_ENTAILMENT,'labelMargin':MIN_LABEL_MARGIN,'levelMargin':MIN_LEVEL_MARGIN},
        ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def model_directory():
    return Path(os.environ.get('SSU_GROUNDING_MODEL_PATH',DEFAULT_DIRECTORY))


def model_digest(directory):
    result = sha256()
    for name in FILES:
        result.update(name.encode())
        with (directory/name).open('rb') as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b''): result.update(chunk)
    return result.hexdigest()


def grounding_status():
    try:
        path=model_directory()/'model-fingerprint.json'
        if path.stat().st_size>8192: raise ValueError('manifest size')
        meta=json.loads(path.read_text(encoding='utf8'))
        if (not isinstance(meta,dict) or meta.get('model')!=MODEL_NAME or meta.get('upstreamRevision')!=UPSTREAM_REVISION
                or not re.fullmatch('[a-f0-9]{64}',str(meta.get('sha256','')))
                or not all((model_directory()/n).is_file() for n in FILES)):
            raise ValueError('manifest schema')
        return {'ready':True,'model':MODEL_NAME,'revision':meta['sha256'],'policy':POLICY_VERSION,'policyFingerprint':policy_fingerprint()}
    except (OSError,ValueError,TypeError,RecursionError):
        return {'ready':False,'model':MODEL_NAME,'revision':None,'policy':POLICY_VERSION,'policyFingerprint':policy_fingerprint()}


def choose_level(probabilities):
    """Return one supported level, or abstain. Never normalize over candidate labels."""
    if len(probabilities)!=3 or any(len(p)!=3 or any(not isfinite(x) or not 0<=x<=1 for x in p) for p in probabilities):
        raise GroundingUnavailable('invalid NLI output')
    order=sorted(range(3),key=lambda i:probabilities[i][0],reverse=True)
    best=order[0]
    entail,neutral,contradiction=probabilities[best]
    if (entail<MIN_ENTAILMENT or entail-max(neutral,contradiction)<MIN_LABEL_MARGIN
            or entail-probabilities[order[1]][0]<MIN_LEVEL_MARGIN):
        return None
    return best


class LocalGrounding:
    def __init__(self):
        status=grounding_status()
        if not status['ready']: raise GroundingUnavailable('not_prepared')
        try:
            import torch
            from transformers import AutoTokenizer,AutoModelForSequenceClassification
            if model_digest(model_directory())!=status['revision']:
                raise GroundingUnavailable('integrity_mismatch')
            torch.set_num_threads(max(1,min(4,int(os.environ.get('SSU_MODEL_THREADS','2')))))
            self.tokenizer=AutoTokenizer.from_pretrained(str(model_directory()),local_files_only=True,trust_remote_code=False,token=False)
            self.model=AutoModelForSequenceClassification.from_pretrained(str(model_directory()),local_files_only=True,
                trust_remote_code=False,use_safetensors=True,token=False,dtype=torch.float32).to('cpu').eval()
            if {int(k):v.lower() for k,v in self.model.config.id2label.items()}!={0:'entailment',1:'neutral',2:'contradiction'}:
                raise GroundingUnavailable('label_mapping')
            self.revision=status['revision']
            self.directory=str(model_directory().resolve())
            self.cache=OrderedDict()
            self.lock=Lock()
        except GroundingUnavailable: raise
        except Exception: raise GroundingUnavailable('load_failed') from None

    def key(self,premise,hypothesis):
        return sha256(json.dumps([POLICY_VERSION,self.revision,premise,hypothesis],ensure_ascii=False).encode()).hexdigest()

    def prime(self,pairs):
        pending={self.key(a,b):(a,b) for a,b in pairs}
        if len(pending)>MAX_PAIRS: raise GroundingUnavailable('pair_limit')
        with self.lock:
            pending={k:pair for k,pair in pending.items() if k not in self.cache}
            items=list(pending.items())
            try:
                import torch
                with torch.inference_mode():
                    for start in range(0,len(items),16):
                        batch=items[start:start+16];examples=[p for _,p in batch]
                        features=self.tokenizer([a for a,b in examples],[b for a,b in examples],
                            padding=True,truncation=False,return_tensors='pt')
                        if features['input_ids'].shape[1]>MAX_TOKENS: raise GroundingUnavailable('input_limit')
                        rows=torch.softmax(self.model(**features).logits,dim=-1).tolist()
                        if len(rows)!=len(batch): raise GroundingUnavailable('invalid_output')
                        for (key,_),row in zip(batch,rows):
                            if len(row)!=3 or any(not isfinite(x) for x in row): raise GroundingUnavailable('invalid_output')
                            self.cache[key]=tuple(float(x) for x in row)
                            self.cache.move_to_end(key)
                        while len(self.cache)>MAX_PAIRS*2: self.cache.popitem(last=False)
            except GroundingUnavailable: raise
            except Exception: raise GroundingUnavailable('inference_failed') from None

    def probabilities(self,premise,feature):
        groups=claim_hypotheses(premise,feature)
        pairs=[(premise,h) for group in groups for h in group]
        self.prime(pairs)
        with self.lock:
            # "중간" can mean a midterm, and "보통" can mean ordinary. Both
            # equivalent medium propositions must hold for that level; a
            # single lexical shortcut is not sufficient evidence.
            result=[]
            for level,group in enumerate(groups):
                rows=[self.cache[self.key(premise,h)] for h in group]
                result.append((min if feature=='exam' and level==1 else max)(rows,key=lambda p:p[0]))
            return result

    def winning_hypothesis(self,premise,feature,level):
        with self.lock:
            return max(claim_hypotheses(premise,feature)[level],key=lambda h:self.cache[self.key(premise,h)][0])

    def contradicts(self,premise,hypothesis):
        self.prime([(premise,hypothesis)])
        with self.lock: return self.cache[self.key(premise,hypothesis)][2]>=MIN_ENTAILMENT

    def supports(self,premise,hypothesis):
        self.prime([(premise,hypothesis)])
        with self.lock:entail,neutral,contradiction=self.cache[self.key(premise,hypothesis)]
        return entail>=MIN_ENTAILMENT and entail-max(neutral,contradiction)>=MIN_LABEL_MARGIN

    def supports_aspect(self,premise,feature):
        hypothesis=PRESENCE[feature]
        self.prime([(premise,hypothesis)])
        with self.lock: entail,neutral,contradiction=self.cache[self.key(premise,hypothesis)]
        return entail>=MIN_ENTAILMENT and entail-max(neutral,contradiction)>=MIN_LABEL_MARGIN

    def clear(self):
        with self.lock: self.cache.clear()


_instance=None
_lock=Lock()


def get_grounding():
    global _instance
    with _lock:
        status=grounding_status()
        if _instance is not None:
            if (_instance.directory,_instance.revision)!=(str(model_directory().resolve()),status['revision']):
                raise GroundingUnavailable('restart_required')
        else: _instance=LocalGrounding()
        return _instance
