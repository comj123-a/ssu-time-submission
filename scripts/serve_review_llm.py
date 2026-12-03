"""Start the pinned instruction model on loopback; never downloads automatically."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.review_instruct import MODEL, MODEL_FOLDER, WEIGHTS_SHA, REASONING_BUDGET
from scripts.download_review_llm import RUNTIME_TAG, RUNTIME_FILE, RUNTIME_SHA, digest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', type=int, default=8772)
    p.add_argument('--threads', type=int, default=4)
    args = p.parse_args()
    if not 1024 <= args.port <= 65535 or not 1 <= args.threads <= 16:
        p.error('invalid port or thread count')
    model = ROOT / 'models' / MODEL_FOLDER / (MODEL + '.gguf')
    archive = ROOT / '.tools' / RUNTIME_FILE
    runtime = ROOT / '.tools' / f'llama-{RUNTIME_TAG}'
    if digest(model) != WEIGHTS_SHA or digest(archive) != RUNTIME_SHA:
        raise RuntimeError('local model/runtime integrity check failed')
    # Verify the actual executable and every DLL against the verified archive.
    import zipfile
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            if not entry.is_dir():
                if digest(runtime / entry.filename) != sha256(z.read(entry)).hexdigest():
                    raise RuntimeError('extracted runtime integrity check failed')
    command = [str(runtime / 'llama-server.exe'), '-m', str(model), '--alias', MODEL,
        '--host', '127.0.0.1', '--port', str(args.port), '--ctx-size', '8192',
        '--parallel', '1', '--threads', str(args.threads), '--threads-batch', str(args.threads),
        '--no-context-shift', '--no-webui', '--log-disable',
        '--reasoning-budget',str(REASONING_BUDGET),'--reasoning-format','deepseek']
    print(json.dumps({'model': MODEL, 'host': '127.0.0.1', 'port': args.port,
        'runtime': RUNTIME_TAG, 'integrityVerified': True, 'remoteRequests': False}), flush=True)
    process = subprocess.Popen(command, cwd=ROOT)
    try:
        return process.wait()
    except KeyboardInterrupt:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
