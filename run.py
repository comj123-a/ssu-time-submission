"""Start only on loopback. .deps is an optional ignored local development install."""
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
deps = root / ".deps"
if deps.is_dir() and sys.prefix == sys.base_prefix and sys.version_info[:2] == (3, 12):
    sys.path.insert(0, str(deps))

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description='Run this SSU-Time checkout on loopback only.')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port must be 1024..65535')
    try:
        import uvicorn
    except ImportError:
        raise SystemExit("먼저 python -m pip install -r requirements.txt 를 실행해 주세요.")
    from backend.app.review_embeddings import DEFAULT_MODEL_DIRECTORY
    model = DEFAULT_MODEL_DIRECTORY
    if model.is_dir():
        import os
        os.environ.setdefault("SSU_EMBEDDING_MODEL_PATH", str(model))
    from backend.app.app_meta import BUILD_ID, PROJECT_ID
    print(f'{PROJECT_ID} / {BUILD_ID} / http://127.0.0.1:{args.port}/', flush=True)
    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=args.port, reload=False)
