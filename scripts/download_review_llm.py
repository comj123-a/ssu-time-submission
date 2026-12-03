"""Explicit, pinned local-model setup. No reviews are transmitted."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODEL_REPO = 'lmstudio-community/Qwen3-4B-Instruct-2507-GGUF'
MODEL_REVISION = '4edb920b6f14e3b9284d4502a6485103d72cde05'
MODEL_FILE = 'Qwen3-4B-Instruct-2507-Q4_K_M.gguf'
MODEL_SHA = '8cdb57cbb880d313736a9bc4e3d3d2485f145b5e19cf33783746e753e82641fc'
RUNTIME_TAG = 'b12125'
RUNTIME_FILE = 'llama-b12125-bin-win-cpu-x64.zip'
RUNTIME_SHA = '968091ccb8c230e0cf7e0eed386310703bebae4a4fd4375f0c57db53958307d8'


def digest(path):
    h = sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def download(url, target, expected):
    if target.is_file() and digest(target) == expected:
        print(f'verified {target.name}', flush=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + '.part')
    request = urllib.request.Request(url, headers={'User-Agent': 'ssu-time-local-setup/1'})
    with urllib.request.urlopen(request, timeout=120) as response, partial.open('wb') as f:
        total = 0
        boundary = 0
        for chunk in iter(lambda: response.read(4 * 1024 * 1024), b''):
            f.write(chunk)
            total += len(chunk)
            if total >= boundary:
                print(f'{target.name}: {total // (1024 * 1024)} MiB', flush=True)
                boundary = total + 256 * 1024 * 1024
    if digest(partial) != expected:
        raise ValueError('SHA256 mismatch; downloaded file will not be used')
    partial.replace(target)
    print(f'verified {target.name}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='download about 2.6 GB of public weights/runtime')
    parser.add_argument('--variant',choices=('instruct','thinking'),default='instruct')
    args = parser.parse_args()
    if not args.download:
        parser.print_help()
        return
    repo,revision,filename,expected,folder=MODEL_REPO,MODEL_REVISION,MODEL_FILE,MODEL_SHA,'review-instruct'
    if args.variant=='thinking':
        repo='lmstudio-community/Qwen3-4B-Thinking-2507-GGUF'
        revision='0252537265b088d8c6f681066e1d4c2f415d090b'
        filename='Qwen3-4B-Thinking-2507-Q4_K_M.gguf'
        expected='899e910ac7d04373bedca3779f8a1d7330e1988f332b6bb7bbef9dec703455be'
        folder='review-thinking'
    model = ROOT / 'models' / folder / filename
    runtime = ROOT / '.tools' / f'llama-{RUNTIME_TAG}'
    if not model.exists() and shutil.disk_usage(ROOT).free < 4_000_000_000:
        raise RuntimeError('At least 4 GB of free space is required')
    download(f'https://huggingface.co/{repo}/resolve/{revision}/{filename}', model, expected)
    archive = ROOT / '.tools' / RUNTIME_FILE
    download(f'https://github.com/ggml-org/llama.cpp/releases/download/{RUNTIME_TAG}/{RUNTIME_FILE}', archive, RUNTIME_SHA)
    runtime.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        if any(not (runtime / name).resolve().is_relative_to(runtime.resolve()) for name in z.namelist()):
            raise ValueError('unsafe archive entry')
        z.extractall(runtime)
    (model.parent / 'model-fingerprint.json').write_text(json.dumps({
        'model': repo, 'upstreamRevision': revision, 'file': filename,
        'sha256': expected, 'runtimeTag': RUNTIME_TAG, 'runtimeArchiveSha256': RUNTIME_SHA,
    }, indent=2), encoding='utf8')
    print('Local review model ready. Nothing is started automatically.', flush=True)


if __name__ == '__main__':
    main()
