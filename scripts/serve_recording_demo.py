"""Start a team demo or personal school session on this PC."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def prepare_recording(mode):
    from backend.app.storage import Store
    from backend.app.synthetic_review_demo import (
        RECORDING_FIXTURE, RECORDING_VECTOR_FIXTURE, context, validate_database,
    )

    fixture = RECORDING_VECTOR_FIXTURE if mode == 'vector' else RECORDING_FIXTURE
    path = validate_database(ROOT / f'artifacts/synthetic-review-{fixture}.sqlite3')
    os.environ.update(SSU_DATABASE_PATH=str(path), SSU_ENABLE_USAINT='0',
                      SSU_SYNTHETIC_REVIEW_DEMO='1', SSU_SYNTHETIC_REVIEW_FIXTURE=fixture)
    if mode == 'vector':
        from backend.app.review_embeddings import EmbeddingUnavailable
        from backend.app.review_vectors import VectorSearchUnavailable
        from scripts.serve_vector_demo import prepare_vectors

        os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        print('Preparing the example review analysis and vector index on this CPU...', flush=True)
        try:
            print(json.dumps(prepare_vectors(path, fixture)), flush=True)
        except (EmbeddingUnavailable, VectorSearchUnavailable) as error:
            raise SystemExit(f'{error}\nRun setup.cmd --mode full first.') from None
    else:
        context(Store(path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('recording', 'vector', 'school'), default='recording')
    parser.add_argument('--port', type=int)
    args = parser.parse_args()
    port = args.port if args.port is not None else {'recording': 8771, 'vector': 8772, 'school': 8765}[args.mode]
    if not 1024 <= port <= 65535:
        parser.error('port must be 1024..65535')

    from backend.app.journey_solver import load_cp_model
    os.environ.update(SSU_PRIVATE_REVIEW_PILOT='0', SSU_FRONTEND_VARIANT='desktop')
    if args.mode == 'school':
        from backend.app.usaint_python import python_status

        if not python_status()['available']:
            raise SystemExit('School login needs the local rusaint package. Run setup.cmd --mode full first.')
        os.environ.update(SSU_ENABLE_USAINT='1', SSU_USAINT_PROVIDER='python', SSU_SYNTHETIC_REVIEW_DEMO='0')
    else:
        prepare_recording(args.mode)
    load_cp_model()
    import uvicorn
    print(f'SSU-TIME ({args.mode}): http://127.0.0.1:{port}/', flush=True)
    uvicorn.run('backend.app.main:app', host='127.0.0.1', port=port)


if __name__ == '__main__':
    main()
