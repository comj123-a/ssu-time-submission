"""Optional CPU SBERT adapter. Never download models or execute remote model code at runtime."""
import importlib.util
from collections import OrderedDict
from math import isfinite
import os
from pathlib import Path
from threading import Lock
from hashlib import sha256
import json
import re

from .review_semantics import SEMANTIC_VERSION
from .review_grounding import HYPOTHESES,PRESENCE,grounding_status,get_grounding,choose_level,GroundingUnavailable

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
BASELINE_MODEL_NAME = "jhgan/ko-sroberta-multitask"
DEFAULT_MODEL_DIRECTORY = Path(__file__).resolve().parents[2] / "models" / MODEL_NAME.split("/")[-1]


class EmbeddingUnavailable(RuntimeError):
    pass


class VectorCache:
    """Bounded, per-model cache of digests and immutable vectors, never raw text keys."""
    def __init__(self, maxsize=1024):
        if type(maxsize) is not int or not 1 <= maxsize <= 1024:
            raise ValueError("invalid vector cache limit")
        self.maxsize = maxsize
        self.entries = OrderedDict()
        self.lock = Lock()

    def get(self, text, encoder):
        digest = sha256(text.encode()).hexdigest()
        with self.lock:
            if digest in self.entries:
                self.entries.move_to_end(digest)
                return self.entries[digest]
            try:
                rows = encoder([text])
                if not isinstance(rows, (list, tuple)) or len(rows) != 1:
                    raise ValueError("invalid encoder row count")
                vector = tuple(rows[0])
                if not 1 <= len(vector) <= 4096 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) for v in vector):
                    raise ValueError("invalid vector")
            except Exception as error:
                raise EmbeddingUnavailable("문장 벡터를 계산하지 못했어요. 입력 원문을 오류에 표시하지 않습니다.") from error
            self.entries[digest] = vector
            if len(self.entries) > self.maxsize:
                self.entries.popitem(last=False)
            return vector

    def clear(self):
        with self.lock:
            self.entries.clear()

    def prime(self, texts, encoder):
        """Batch unique contexts once before feature comparisons; keep the same bound."""
        pending = {sha256(text.encode()).hexdigest():text for text in texts}
        with self.lock:
            pending = {key:text for key,text in pending.items() if key not in self.entries}
        items = list(pending.items())
        for start in range(0, len(items), 32):
            batch = items[start:start+32]
            try:
                rows = encoder([text for _,text in batch])
                if len(rows) != len(batch): raise ValueError('encoder row count')
                vectors = [tuple(row) for row in rows]
                if any(not 1 <= len(v) <= 4096 or any(isinstance(x,bool) or not isinstance(x,(int,float))
                           or not isfinite(x) for x in v) for v in vectors):
                    raise ValueError('invalid encoder vector')
            except Exception as error:
                raise EmbeddingUnavailable('문장 벡터 준비에 실패했어요. 입력 원문은 표시하지 않습니다.') from error
            with self.lock:
                for (key,_),vector in zip(batch,vectors):
                    self.entries[key] = vector
                    self.entries.move_to_end(key)
                while len(self.entries) > self.maxsize:
                    self.entries.popitem(last=False)


def embedding_status():
    installed = importlib.util.find_spec("sentence_transformers") is not None
    default = DEFAULT_MODEL_DIRECTORY
    directory = os.environ.get("SSU_EMBEDDING_MODEL_PATH", str(default))
    configured = bool(directory and Path(directory).is_dir())
    manifest, metadata_error = read_manifest()
    weights = any(model_directory().glob("*.safetensors")) or any(model_directory().glob("*/*.safetensors"))
    loaded = (_instance is not None and getattr(_instance,"directory",None) == str(model_directory().resolve())
              and getattr(_instance,"model_revision",None) == model_revision())
    grounding=semantic_status()
    return {"installed": installed, "configured": configured,
            "ready": installed and configured and weights and not metadata_error,
            "safeWeightsPresent": weights, "manifestStatus": "invalid" if metadata_error else "recorded" if manifest else "missing",
            "metadataError": metadata_error, "integrityVerified": False,
            "model": model_identity(), "experimental": True, "loaded": loaded,
            'grounding':grounding,'analysisReady':installed and configured and weights and not metadata_error and grounding['ready']}


def read_manifest():
    path = model_directory() / "model-fingerprint.json"
    if not path.is_file():
        return None, None
    try:
        if path.stat().st_size > 8192:
            raise ValueError("oversized")
        data = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(data,dict) or not isinstance(data.get("model"),str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}",data["model"])
            or not isinstance(data.get("sha256"),str) or not re.fullmatch(r"[a-f0-9]{64}",data["sha256"])
            or (data.get("upstreamRevision") is not None and not re.fullmatch(r"[a-f0-9]{40}",str(data["upstreamRevision"])))):
            raise ValueError("invalid schema")
        return data, None
    except (OSError,UnicodeError,ValueError,RecursionError):
        return None, "모델 지문 파일이 손상되었거나 형식이 잘못되었습니다. 규칙 방식은 사용할 수 있습니다."


def model_identity():
    manifest,error = read_manifest()
    return manifest["model"] if manifest else "local-invalid-metadata" if error else "local-unverified"


def model_directory():
    return Path(os.environ.get("SSU_EMBEDDING_MODEL_PATH", DEFAULT_MODEL_DIRECTORY))


def model_revision():
    directory = model_directory()
    manifest,error = read_manifest()
    if manifest:
        return manifest["sha256"]
    if error:
        return "invalid-manifest"
    files = sorted((p.relative_to(directory).as_posix(),p.stat().st_size,p.stat().st_mtime_ns)
                   for p in directory.rglob("*") if p.is_file() and ".cache" not in p.parts)
    return "local-metadata-" + sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:20]


def analysis_revision(embedding_revision=None):
    status=semantic_status()
    return sha256(json.dumps({'embedding':embedding_revision or model_revision(),
        'classifier':status['revision'],'policy':status.get('policyFingerprint',status['policy']),
        'strategy':semantic_engine()},sort_keys=True).encode()).hexdigest()


def semantic_engine():
    engine=os.environ.get('SSU_REVIEW_SEMANTIC_ENGINE','nli-legacy')
    if engine not in ('instruct','nli-legacy'):
        raise EmbeddingUnavailable('지원하지 않는 문맥 분석 모델 설정입니다.')
    return engine


def semantic_status():
    if semantic_engine()=='instruct':
        from .review_instruct import status
        return status()
    return grounding_status()


class SbertEmbedder:
    model_name = MODEL_NAME
    grounding_required = True

    def __init__(self):
        self.engine = semantic_engine()
        self.whole_review_required = self.engine == 'instruct'
        status = embedding_status()
        if not status["ready"]:
            raise EmbeddingUnavailable("SBERT 미준비: 로컬 모델과 선택 의존성을 준비해 주세요. 규칙 방식으로 자동 전환하지 않습니다.")
        if self.whole_review_required and not status.get('analysisReady'):
            raise EmbeddingUnavailable('로컬 문맥 분석 모델을 먼저 실행해 주세요. 다른 모델이나 규칙으로 대체하지 않습니다.')
        try:
            from sentence_transformers import SentenceTransformer
            import torch
            torch.set_num_threads(max(1,min(4,int(os.environ.get("SSU_MODEL_THREADS","2")))))
            self.model = SentenceTransformer(str(model_directory()),device="cpu",local_files_only=True,
                trust_remote_code=False,model_kwargs={"use_safetensors":True})
            self.lock = Lock()
            self.vector_cache = VectorCache()
            self.directory = str(model_directory().resolve())
            self.model_name = model_identity()
            self.model_revision = model_revision()
            # Vectors select candidate sentences only. They never assign a level.
            if self.whole_review_required:
                from .review_instruct import InstructExtractor
                self.extractor = InstructExtractor()
            else:
                self.references = {key:self.encode([h for group in groups for h in group])
                                   for key,groups in HYPOTHESES.items()}
        except Exception:
            raise EmbeddingUnavailable("로컬 임베딩 모델을 불러오지 못했어요.") from None

    @property
    def analysis_revision(self):
        return analysis_revision(self.model_revision)

    def encode(self, texts):
        try:
            with self.lock:
                values = self.model.encode(texts,batch_size=32,normalize_embeddings=True,show_progress_bar=False)
            rows = [[float(v) for v in row] for row in values]
            dimension = len(rows[0]) if rows else 0
            if len(rows)!=len(texts) or any(not 1<=len(row)<=4096 or len(row)!=dimension
                or not all(isfinite(v) for v in row) for row in rows):
                raise ValueError("invalid encoder output")
            return rows
        except Exception:
            raise EmbeddingUnavailable("로컬 모델의 벡터 계산에 실패했어요. 입력 원문은 표시하지 않습니다.") from None

    def vector(self,text):
        return self.vector_cache.get(text,self.encode)

    @staticmethod
    def contexts(text,feature):
        from .reviews import claim_spans,SEMANTIC_TOPICS,SEMANTIC_TOPIC_PATTERN,uncertain_context
        from .review_claims import eligible_claim
        for context in claim_spans(text):
            if uncertain_context(context): continue
            if not eligible_claim(context,feature):continue
            remainder=re.sub(SEMANTIC_TOPICS[feature],' ',context,flags=re.I)
            if not re.search(r'[가-힣a-zA-Z0-9]{2,}',remainder): continue
            # Generic Korean negation is not reliably grounded by this model.
            # Withhold the assertion rather than let a high logit ignore 'not'.
            if re.search(r'않|아니|아님|아닙|(?:^|\s)안\s*[가-힣]',context): continue
            # Keep full context, but bind it to the attribute actually discussed.
            topics=list(SEMANTIC_TOPIC_PATTERN.finditer(context))
            own=[m for m in re.finditer(SEMANTIC_TOPICS[feature],context,re.I)
                 if not any(t.start()<m.start() and t.end()>=m.end() for t in topics)]
            if not own and topics: continue
            yield context

    def candidates(self,text,feature):
        from .reviews import SEMANTIC_TOPICS
        contexts=list(self.contexts(text,feature))
        ranked=[]
        for i,context in enumerate(contexts):
            if not re.search(SEMANTIC_TOPICS[feature],context,re.I):
                if not self.grounding().supports_aspect(context,feature): continue
            vector=self.vector(context)
            relevance=max(sum(a*b for a,b in zip(vector,ref)) for ref in self.references[feature])
            ranked.append((relevance,-i,context))
        return [row[2] for row in sorted(ranked,reverse=True)[:4]]

    def grounding(self):
        try: return get_grounding()
        except GroundingUnavailable:
            raise EmbeddingUnavailable("원문 근거 판정 모델이 준비되지 않았거나 실행에 실패했어요. full 설치와 로컬 NLI 모델을 확인해 주세요. 유사도 점수로 대체하지 않습니다.") from None

    def prepare(self,texts):
        if getattr(self,'whole_review_required',False):
            from .review_instruct import InstructUnavailable
            try:
                for text in texts: self.extractor.extract(text)
            except InstructUnavailable as error:
                raise EmbeddingUnavailable(str(error)) from error
            return
        from .reviews import SEMANTIC_TOPICS,claim_contexts
        self.grounding()  # Even a wholly unknown/grammatical batch requires the declared model.
        contexts=[c for text in texts for feature in HYPOTHESES for c in self.contexts(text,feature)]
        self.vector_cache.prime(contexts,self.encode)
        presence=[(c,PRESENCE[feature]) for text in texts for feature in HYPOTHESES
                  for c in self.contexts(text,feature) if not re.search(SEMANTIC_TOPICS[feature],c,re.I)]
        if presence:
            try: self.grounding().prime(presence)
            except GroundingUnavailable: raise EmbeddingUnavailable('평가 항목의 원문 근거 확인에 실패했어요.') from None
        pairs=[(c,h) for text in texts for feature,groups in HYPOTHESES.items()
               for c in self.candidates(text,feature) for group in groups for h in group]
        pairs.extend((parent,h) for text in texts for feature,groups in HYPOTHESES.items()
            for c in self.candidates(text,feature) for claim,parent in claim_contexts(text) if claim==c and parent!=c
            for group in groups for h in group)
        if pairs:
            try: self.grounding().prime(pairs)
            except GroundingUnavailable:
                raise EmbeddingUnavailable("원문 근거 검증에 실패했어요. 입력 한도와 로컬 모델을 확인해 주세요.") from None

    def vote(self,text,feature):
        if getattr(self,'whole_review_required',False):
            from .review_instruct import InstructUnavailable
            try: return self.extractor.vote(text,feature)
            except InstructUnavailable as error: raise EmbeddingUnavailable(str(error)) from error
        from .reviews import claim_contexts,rule_votes
        candidates=self.candidates(text,feature)
        if not candidates: return []
        classifier=self.grounding()
        votes=[]
        try:
            for context in candidates:
                probabilities=classifier.probabilities(context,feature)
                level=choose_level(probabilities)
                if level is None: continue
                # A model confidence cannot override an unambiguous opposite
                # statement/count in the SAME source span. Veto, never relabel.
                explicit={v['value'] for v in rule_votes(context,feature)[0]}
                if len(explicit)==1 and [.1,.5,.9][level] not in explicit: continue
                hypothesis=classifier.winning_hypothesis(context,feature,level)
                parents=[parent for claim,parent in claim_contexts(text) if claim==context and parent!=context]
                if any(not classifier.supports(parent,hypothesis) for parent in parents): continue
                entail,neutral,contradiction=probabilities[level]
                votes.append({'value':[.1,.5,.9][level],'quote':context,'method':'nli',
                    'entailmentScore':round(entail,4),'neutralScore':round(neutral,4),
                    'contradictionScore':round(contradiction,4)})
        except GroundingUnavailable:
            raise EmbeddingUnavailable("원문 근거 검증에 실패했어요. 유사도 점수로 대신 판단하지 않습니다.") from None
        return votes


_instance = None
_initialization_lock = Lock()


def clear_vector_cache():
    with _initialization_lock:
        if _instance is not None:
            _instance.vector_cache.clear()


def get_embedder():
    global _instance
    with _initialization_lock:
        if _instance is not None and (getattr(_instance,"directory",None) != str(model_directory().resolve())
                                      or getattr(_instance,"model_revision",None) != model_revision()
                                      or getattr(_instance,'engine','nli-legacy') != semantic_engine()):
            raise EmbeddingUnavailable("모델 설정이나 지문이 변경되었습니다. 캐시된 다른 모델을 사용하지 않습니다. 로컬 서버를 재시작해 주세요.")
        if _instance is None:
            _instance = SbertEmbedder()
    return _instance
