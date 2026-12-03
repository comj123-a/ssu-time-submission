"""Verify checkout-local packages/models with fictional CPU inputs only. Offline.

No school authentication, private database read or model download is performed.
"""
import argparse
from hashlib import sha256
import importlib.util
import json
from math import isfinite
import os
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def local_package(name, root=ROOT):
    spec=importlib.util.find_spec(name)
    return bool(spec and spec.origin and Path(spec.origin).resolve().is_relative_to((root/'.venv').resolve()))


def reranker_digest(directory):
    names={'config.json','model.safetensors','tokenizer.json','tokenizer_config.json',
           'special_tokens_map.json','sentencepiece.bpe.model','README.md'}
    digest=sha256()
    for name in sorted(names):
        path=directory/name
        if path.is_file():
            digest.update(name.encode())
            with path.open('rb') as stream:
                for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def check(full=False):
    from scripts.setup_local import local_environment
    if Path(sys.prefix).resolve() != (ROOT/'.venv').resolve():
        raise ValueError('Run this checkout\'s .venv Python, not a sibling/system Python.')
    # These are process-local verification settings, not persistent shell changes.
    safe=local_environment()
    for key in ('SSU_EMBEDDING_MODEL_PATH','SSU_RERANKER_MODEL_PATH','SSU_GROUNDING_MODEL_PATH','SSU_REVIEW_RERANKER','SSU_ENABLE_USAINT'):
        os.environ[key]=safe[key]
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    names=['fastapi','uvicorn','httpx','ortools']
    if full:names+=['rusaint','sentence_transformers','torch','sqlite_vec']
    origins={name:local_package(name) for name in names}
    if not all(origins.values()):raise ValueError('A package is missing or resolved outside this checkout\'s .venv.')
    result={'ok':True,'localVenv':True,'packagesLocal':origins,'schoolNetworkUsed':False,
        'privateDatabaseRead':False,'publicModelDownloadUsed':False}
    if full:
        from backend.app.usaint_python import python_status
        from backend.app.review_embeddings import get_embedder,model_directory,read_manifest
        from backend.app.review_reranker import get_reranker,manifest,model_directory as reranker_directory
        from scripts.doctor import model_digest
        metadata,error=read_manifest()
        if error or not metadata or model_digest(model_directory())!=metadata['sha256']:
            raise ValueError('Local MiniLM fingerprint mismatch; no automatic overwrite.')
        reranker_meta=manifest()
        if not reranker_meta or reranker_digest(reranker_directory())!=reranker_meta['sha256']:
            raise ValueError('Local reranker fingerprint mismatch; no automatic overwrite.')
        model=get_embedder();vectors=model.encode(['가상 과목은 과제가 적어요.'])
        if len(vectors)!=1 or len(vectors[0])!=384 or not all(isfinite(v) for v in vectors[0]):
            raise ValueError('Unexpected CPU embedding output')
        from backend.app.review_grounding import get_grounding,grounding_status,choose_level
        classifier=get_grounding()
        if str(classifier.model.device)!='cpu':raise ValueError('Grounding must use CPU')
        if choose_level(classifier.probabilities('시험이 어려웠다.','exam'))!=2:
            raise ValueError('Grounding positive-control check failed')
        if choose_level(classifier.probabilities('공부 방법을 설명했다.','exam')) is not None:
            raise ValueError('Grounding neutral-control check failed')
        reranker=get_reranker();scores,_=reranker.score('과제가 적은 수업', ['가상 과목은 과제가 적어요.'])
        if len(scores)!=1 or not all(isfinite(s) for s in scores):raise ValueError('Unexpected reranker output')
        if str(model.model.device)!='cpu' or str(reranker.model.model.device)!='cpu':
            raise ValueError('Smoke checks must use CPU')
        result.update(embeddingDimension=384,embeddingCpu=True,rerankerCpu=True,groundingCpu=True,
            groundingModel=grounding_status()['model'],
            modelFingerprintsVerified=True,schoolBindingReady=python_status()['available'])
        if not result['schoolBindingReady']:raise ValueError('rusaint binding unavailable')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--full',action='store_true');args=parser.parse_args()
    try:print(json.dumps(check(args.full),ensure_ascii=False,indent=2))
    except ValueError as error:raise SystemExit(str(error)) from None
