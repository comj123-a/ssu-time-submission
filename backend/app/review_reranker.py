"""Optional local-only CrossEncoder, for evidence ordering, never plan scoring.

Only already authorized same-section cosine candidates reach this module.
The bounded cache contains digest keys and scores, not review text.
"""
from collections import OrderedDict
from hashlib import sha256
import importlib.util
import json
from math import isfinite
import os
from pathlib import Path
import re
from threading import Lock
from time import perf_counter

MODEL_NAME = 'cross-encoder/mmarco-mMiniLMv2-L12-H384-v1'
DEFAULT_DIRECTORY = Path(__file__).resolve().parents[2] / 'models' / MODEL_NAME.split('/')[-1]
MAX_CANDIDATES = 12
MAX_TOKENS = 512
PIPELINE = 'evidence-rerank-v1'


class RerankerUnavailable(RuntimeError):
    pass


def model_directory():
    return Path(os.environ.get('SSU_RERANKER_MODEL_PATH', str(DEFAULT_DIRECTORY)))


def manifest():
    try:
        path = model_directory() / 'model-fingerprint.json'
        if path.stat().st_size > 8192:
            raise ValueError('oversized manifest')
        data = json.loads(path.read_text(encoding='utf-8'))
        if (data.get('model') != MODEL_NAME or
                not re.fullmatch(r'[a-f0-9]{64}', str(data.get('sha256', ''))) or
                not re.fullmatch(r'[a-f0-9]{40}', str(data.get('upstreamRevision', '')))):
            raise ValueError('invalid manifest')
        return data
    except (OSError, UnicodeError, ValueError, AttributeError, RecursionError):
        return None


def reranker_status():
    mode = os.environ.get('SSU_REVIEW_RERANKER', 'auto')
    metadata = manifest()
    installed = importlib.util.find_spec('sentence_transformers') is not None
    ready = bool(installed and metadata and (model_directory() / 'model.safetensors').is_file())
    return {'mode': mode, 'ready': ready, 'model': MODEL_NAME,
            'revision': metadata['sha256'] if metadata else None,
            'enabled': mode == 'auto' and ready, 'localOnly': True,
            'integrityVerified': False, 'experimental': True}


class LocalReranker:
    def __init__(self):
        status = reranker_status()
        if not status['ready']:
            raise RerankerUnavailable('not_prepared')
        try:
            import torch
            from sentence_transformers import CrossEncoder
            torch.set_num_threads(max(1, min(4, int(os.environ.get('SSU_MODEL_THREADS', '2')))))
            self.model = CrossEncoder(str(model_directory()), device='cpu',
                local_files_only=True, trust_remote_code=False, token=False,
                model_kwargs={'use_safetensors': True}, max_length=MAX_TOKENS,
                activation_fn=torch.nn.Identity())
            self.directory = str(model_directory().resolve())
            self.revision = status['revision']
            self.lock = Lock()
            self.cache = OrderedDict()
        except Exception:
            raise RerankerUnavailable('load_failed') from None

    def score(self, query, documents):
        if (not isinstance(query, str) or not 1 <= len(query) <= 300 or
                not 1 <= len(documents) <= MAX_CANDIDATES or
                any(not isinstance(text, str) or not 2 <= len(text) <= 600 for text in documents)):
            raise RerankerUnavailable('input_limit')
        key = sha256(json.dumps([PIPELINE, self.revision, query, documents],
                                ensure_ascii=False).encode()).hexdigest()
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key], True
            try:
                # Never silently truncate a sentence's final negation/context.
                encoded = self.model.tokenizer([query] * len(documents), documents,
                                                truncation=False, padding=False)
                if any(len(ids) > MAX_TOKENS for ids in encoded['input_ids']):
                    raise RerankerUnavailable('input_limit')
                scores = self.model.predict([(query, text) for text in documents],
                    batch_size=8, show_progress_bar=False, convert_to_numpy=True)
                values = tuple(float(v) for v in scores.reshape(-1))
                if len(values) != len(documents) or not all(isfinite(v) for v in values):
                    raise ValueError('invalid model output')
            except RerankerUnavailable:
                raise
            except Exception:
                raise RerankerUnavailable('inference_failed') from None
            self.cache[key] = values
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
            return values, False

    def clear(self):
        with self.lock:
            self.cache.clear()


_instance = None
_failed = None
_lock = Lock()


def get_reranker():
    global _instance, _failed
    status = reranker_status()
    if not status['ready']:
        raise RerankerUnavailable('not_prepared')
    key = (str(model_directory().resolve()), status['revision'])
    with _lock:
        if _instance is not None:
            if (_instance.directory, _instance.revision) != key:
                raise RerankerUnavailable('restart_required')
            return _instance
        if _failed == key:
            raise RerankerUnavailable('load_failed')
        try:
            _instance = LocalReranker()
        except RerankerUnavailable:
            _failed = key
            raise
        return _instance


def clear_reranker_cache():
    with _lock:
        if _instance is not None:
            _instance.clear()


def rerank_candidates(query, rows):
    """Atomic group fallback: preserve cosine order if any scoring fails.

    Raw relevance logits are internal ordering signals, not calibrated confidence.
    Always preserve original dicts, quotes and similarity; no generative rewrite.
    """
    start = perf_counter()
    mode = os.environ.get('SSU_REVIEW_RERANKER', 'auto')
    meta = {'status': 'disabled' if mode == 'off' else 'fallback', 'model': MODEL_NAME,
            'candidateCount': len(rows), 'cached': False}
    if mode == 'off':
        return list(rows), meta
    try:
        if mode != 'auto':
            raise RerankerUnavailable('invalid_configuration')
        if not rows:
            return [], {**meta, 'status': 'empty', 'elapsedMs': 0}
        if len(rows) > MAX_CANDIDATES:
            raise RerankerUnavailable('input_limit')
        model = get_reranker()
        scores, cached = model.score(query, [row['text'] for row in rows])
        if len(scores) != len(rows) or any(type(v) not in (int, float) or not isfinite(v) for v in scores):
            raise RerankerUnavailable('invalid_scores')
        # Python stable ordering preserves cosine/ID/ordinal tie-breaks.
        result = [dict(rows[i], rerankScore=round(scores[i], 6)) for i in
                  sorted(range(len(rows)), key=lambda i: -scores[i])]
        return result, {**meta, 'status': 'applied', 'revision': model.revision,
                        'cached': cached, 'elapsedMs': round((perf_counter() - start) * 1000, 2)}
    except RerankerUnavailable as error:
        # Only our fixed code, never a library exception or private text/path.
        reason = str(error) if str(error) in {'not_prepared', 'load_failed', 'input_limit',
            'restart_required', 'invalid_scores', 'inference_failed', 'invalid_configuration'} else 'inference_failed'
        return list(rows), {**meta, 'reason': reason,
                           'elapsedMs': round((perf_counter() - start) * 1000, 2)}
