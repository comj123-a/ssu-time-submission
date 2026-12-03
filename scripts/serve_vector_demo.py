"""Isolated authored-review vector demo. Never authenticates to a school."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def prepare_vectors(path, fixture):
    from backend.app.storage import Store
    from backend.app.synthetic_review_demo import context, validate_database
    from backend.app.prepared_data import PreparedStore
    from backend.app.review_embeddings import get_embedder
    from backend.app.review_vectors import ReviewVectorStore

    model = get_embedder()
    store = Store(validate_database(path))
    ctx = context(store, embedder=model, fixture_name=fixture)
    meta = ctx['meta']['reviewAnalysis']
    analysis = PreparedStore(store).analysis(meta['analysisId'], meta['catalogFingerprint'])
    vectors = ReviewVectorStore(store)
    rows = vectors.source_rows('prepared', meta['analysisId'], {'id': 'synthetic-launcher'})
    _, cached, count = vectors.ensure_index('prepared', meta['analysisId'], rows, analysis, model)
    return {'ok': True, 'source': 'authored-synthetic-only', 'fixture': fixture,
            'reviewCount': meta['reviewCount'], 'courseCount': len(ctx['catalog']), 'engine': 'sqlite-vec',
            'dimension': meta['vectorDimension'], 'sentenceCount': count, 'indexCached': cached,
            'realReviewAccuracyMeasured': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8769)
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--fixture', choices=('baseline', 'realistic'), default='realistic')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port must be 1024..65535')
    path = ROOT / f'artifacts/synthetic-review-vectors-{args.fixture}.sqlite3'
    os.environ.update(SSU_DATABASE_PATH=str(path), SSU_ENABLE_USAINT='0',
                      SSU_SYNTHETIC_REVIEW_DEMO='1', SSU_FRONTEND_VARIANT='desktop',
                      SSU_SYNTHETIC_REVIEW_FIXTURE=args.fixture)
    from backend.app.review_embeddings import EmbeddingUnavailable
    from backend.app.review_vectors import VectorSearchUnavailable
    try:
        print(json.dumps(prepare_vectors(path, args.fixture)), flush=True)
    except (EmbeddingUnavailable, VectorSearchUnavailable):
        print('Prepare requirements-ml.txt, requirements-vector.txt and the local MiniLM model first.', flush=True)
        return 1
    if not args.check_only:
        import uvicorn
        print(f'Synthetic demo: http://localhost:{args.port}/login.html (school login disabled)', flush=True)
        uvicorn.run('backend.app.main:app', host='127.0.0.1', port=args.port)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
