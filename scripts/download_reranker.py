"""Explicit one-time public reranker download; runtime remains offline."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.review_reranker import MODEL_NAME, DEFAULT_DIRECTORY


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    if not args.download:
        parser.error('Pass --download to fetch the optional ~493 MB public model/tokenizer files.')
    from huggingface_hub import HfApi, snapshot_download
    info = HfApi().model_info(MODEL_NAME, token=False, files_metadata=True)
    allowed = {'config.json', 'model.safetensors', 'tokenizer.json', 'tokenizer_config.json',
               'special_tokens_map.json', 'sentencepiece.bpe.model', 'README.md'}
    names = [file.rfilename for file in info.siblings if file.rfilename in allowed]
    size = sum(file.size or 0 for file in info.siblings if file.rfilename in names)
    if not {'model.safetensors', 'config.json', 'tokenizer_config.json'} <= set(names):
        raise SystemExit('Expected safe weights/tokenizer missing; no pickle fallback.')
    if size > 800_000_000 or shutil.disk_usage(ROOT).free < size * 2 + 100_000_000:
        raise SystemExit('Unexpected model size or insufficient free disk space.')
    print(json.dumps({'model': MODEL_NAME, 'upstreamRevision': info.sha, 'bytes': size}), flush=True)
    snapshot_download(MODEL_NAME, revision=info.sha, token=False,
                      local_dir=str(DEFAULT_DIRECTORY), allow_patterns=names)
    digest = hashlib.sha256()
    for name in sorted(names):
        digest.update(name.encode())
        with (DEFAULT_DIRECTORY / name).open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
    (DEFAULT_DIRECTORY / 'model-fingerprint.json').write_text(json.dumps({
        'model': MODEL_NAME, 'upstreamRevision': info.sha, 'sha256': digest.hexdigest(),
        'license': 'Apache-2.0'}, indent=2), encoding='utf-8')
    print('Prepared local reranker:', DEFAULT_DIRECTORY, flush=True)


if __name__ == '__main__':
    main()
