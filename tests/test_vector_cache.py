"""Synthetic vectors only. Tests bounded cache privacy and failure boundaries, not ML accuracy."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.app.review_embeddings import VectorCache, SbertEmbedder, EmbeddingUnavailable, clear_vector_cache


class VectorCacheTests(unittest.TestCase):
    def test_hash_keys_and_immutable_hit(self):
        cache, calls = VectorCache(), []
        def encode(texts):
            calls.append(1)
            return [[.6, .8]]
        first = cache.get('PRIVATE_UNSTORED_TEST', encode)
        self.assertIs(cache.get('PRIVATE_UNSTORED_TEST', encode), first)
        self.assertEqual(calls, [1])
        self.assertEqual(list(cache.entries), [sha256(b'PRIVATE_UNSTORED_TEST').hexdigest()])
        self.assertNotIn('PRIVATE_UNSTORED_TEST', repr(cache.entries))
        self.assertIsInstance(first, tuple)

    def test_lru_eviction_and_size_bound(self):
        cache, calls = VectorCache(2), []
        def encode(texts):
            calls.append(texts[0])
            return [[1., 0.]]
        for text in ('a', 'b', 'a', 'c', 'b'):
            cache.get(text, encode)
        self.assertEqual(calls, ['a', 'b', 'c', 'b'])
        self.assertEqual(len(cache.entries), 2)
        cache.clear()
        self.assertEqual(len(cache.entries), 0)

    def test_different_models_do_not_share_vectors(self):
        left, right = VectorCache(), VectorCache()
        self.assertEqual(left.get('same text', lambda rows: [[1., 0.]]), (1., 0.))
        self.assertEqual(right.get('same text', lambda rows: [[0., 1.]]), (0., 1.))

    def test_simultaneous_hit_encodes_once(self):
        cache, calls = VectorCache(), []
        def encode(texts):
            calls.append(1)
            return [[1., 0.]]
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(lambda _: cache.get('same', encode), range(6)))
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(row is rows[0] for row in rows))

    def test_failures_do_not_fill_cache_or_echo_raw_text(self):
        cache = VectorCache()
        for rows in ([], [[]], [[float('nan')]], [[True]], [['wrong']], [[0.] * 4097], [[1.], [2.]]):
            with self.subTest(size=len(rows)), self.assertRaises(EmbeddingUnavailable) as caught:
                cache.get('PRIVATE_BAD_VECTOR', lambda texts: rows)
            self.assertNotIn('PRIVATE_BAD_VECTOR', str(caught.exception))
            self.assertEqual(len(cache.entries), 0)
        self.assertEqual(cache.get('PRIVATE_BAD_VECTOR', lambda texts: [[1., 0.]]), (1., 0.))

    def test_invalid_cache_limits(self):
        for limit in (0, -1, 1025, True, '2'):
            with self.assertRaises(ValueError):
                VectorCache(limit)

    def test_adapter_output_failures_are_redacted_and_not_cached(self):
        adapter = SbertEmbedder.__new__(SbertEmbedder)
        adapter.lock, adapter.vector_cache = Lock(), VectorCache()
        for values in ([], [[float('inf')]], [[1.], [2., 3.]], [[0.] * 4097]):
            adapter.model = SimpleNamespace(encode=lambda *args, **kwargs: values)
            with self.assertRaises(EmbeddingUnavailable):
                adapter.vector('PRIVATE_BAD_ENCODER')
            self.assertEqual(len(adapter.vector_cache.entries), 0)

    def test_explicit_clear_does_not_unload_model(self):
        instance = SimpleNamespace(vector_cache=VectorCache(), model='fake-loaded-model')
        instance.vector_cache.get('test', lambda rows: [[1., 0.]])
        with patch('backend.app.review_embeddings._instance', instance):
            clear_vector_cache()
            self.assertEqual(instance.vector_cache.entries, {})
            self.assertEqual(instance.model, 'fake-loaded-model')


if __name__ == '__main__':
    unittest.main()
