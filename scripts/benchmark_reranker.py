"""Fixed authored topical labels: exact cosine vs same-candidate CrossEncoder.

No school network/database. Opposite opinions are relevant, not negative labels.
This small provisional benchmark is not real-review accuracy or satisfaction.
"""
import argparse
from hashlib import sha256
import json
from math import log2
import os
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.sample_reviews import PHRASES
from backend.app.review_embeddings import get_embedder
from backend.app.review_reranker import get_reranker, rerank_candidates


def metrics(rows, grades, k=3):
    gains = [grades[row['review_id']] for row in rows[:k]]
    dcg = sum((2**grade - 1) / log2(i + 2) for i, grade in enumerate(gains))
    ideal = sum((2**grade - 1) / log2(i + 2) for i, grade in
                enumerate(sorted(grades.values(), reverse=True)[:k]))
    rank = next((i + 1 for i, grade in enumerate(gains) if grade == 2), None)
    return {'ndcgAt3': dcg / ideal if ideal else 0,
            'mrrAt3': 1 / rank if rank else 0,
            'directEvidenceAt3': sum(grade == 2 for grade in gains) / k}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'artifacts/reranker-benchmark.json')
    args = parser.parse_args()
    target = args.output.resolve()
    if not target.is_relative_to((ROOT/'artifacts').resolve()):
        parser.error('output must stay inside artifacts/')
    raw = (ROOT/'data/examples/reranker-evaluation.json').read_bytes()
    fixture = json.loads(raw)
    os.environ['SSU_REVIEW_RERANKER'] = 'auto'
    start = perf_counter()
    embedder = get_embedder()
    embedding_load = (perf_counter() - start) * 1000
    start = perf_counter()
    reranker = get_reranker()
    model_load = (perf_counter() - start) * 1000
    cases = []
    for group in fixture['groups']:
        documents = group['passages']
        vectors = embedder.encode([doc['text'] for doc in documents])
        grades = {doc['id']: doc['grade'] for doc in documents}
        for level in (0, 2):
            query = PHRASES[group['feature']][level]
            start = perf_counter()
            query_vector = embedder.vector(query)
            candidates = [{'review_id': doc['id'], 'text': doc['text'],
                           'distance': 1 - sum(a * b for a, b in zip(query_vector, vector))}
                          for doc, vector in zip(documents, vectors)]
            candidates.sort(key=lambda row: (row['distance'], row['review_id']))
            baseline_ms = (perf_counter() - start) * 1000
            ranked, metadata = rerank_candidates(query, candidates[:12])
            if metadata['status'] != 'applied':
                raise RuntimeError('Reranker unavailable; never benchmark a fallback as success.')
            repeated, warm = rerank_candidates(query, candidates[:12])
            if not warm['cached'] or ranked != repeated:
                raise RuntimeError('Cache regression')
            cases.append({'feature': group['feature'], 'level': level,
                'cosine': metrics(candidates, grades), 'reranked': metrics(ranked, grades),
                'cosineQueryMs': round(baseline_ms, 2), 'rerankMs': metadata['elapsedMs'],
                'cachedRerankMs': warm['elapsedMs'],
                'cosineTop3': [r['review_id'] for r in candidates[:3]],
                'rerankTop3': [r['review_id'] for r in ranked[:3]]})
    averages = {engine: {key: round(sum(case[engine][key] for case in cases) / len(cases), 6)
                for key in ('ndcgAt3', 'mrrAt3', 'directEvidenceAt3')} for engine in ('cosine', 'reranked')}
    report = {'ok': True, 'source': fixture['provenance'], 'fixtureSha256': sha256(raw).hexdigest(),
        'model': reranker_status_model(reranker), 'embeddingModel': embedder.model_name,
        'queries': len(cases), 'passages': sum(len(g['passages']) for g in fixture['groups']),
        'embeddingLoadMs': round(embedding_load, 2), 'rerankerLoadMs': round(model_load, 2),
        'meanRerankMs': round(sum(c['rerankMs'] for c in cases) / len(cases), 2),
        'averages': averages, 'cases': cases,
        'notes': ['same eight authorized-style section candidates; cosine computed in memory, not DB performance',
                  'query embedding timed; document embeddings and model loading excluded from warm retrieval',
                  'relevance includes contradictory opinions; this does not test polarity classification',
                  'one local CPU run, self-authored examples; not independent/real-review quality or universal speed']}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'cases'}, ensure_ascii=False, indent=2))


def reranker_status_model(model):
    from backend.app.review_reranker import MODEL_NAME
    return {'name': MODEL_NAME, 'revision': model.revision}


if __name__ == '__main__':
    main()
