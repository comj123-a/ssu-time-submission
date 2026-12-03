"""Bounded process-local cache of scrubbed answers, isolated by DB and owner."""
from collections import OrderedDict
from copy import deepcopy
import json
from threading import Lock
from time import monotonic

from .storage import save_hash


class JourneyCache:
    def __init__(self, *, ttl=120, max_entries=64, max_bytes=8_000_000, clock=monotonic):
        self.ttl, self.max_entries, self.max_bytes, self.clock = ttl, max_entries, max_bytes, clock
        self.entries, self.bytes, self.lock = OrderedDict(), 0, Lock()

    def _prune(self):
        for key, (created, size, _) in list(self.entries.items()):
            if self.clock()-created >= self.ttl:
                self.bytes -= size
                del self.entries[key]

    def get(self, scope, fingerprint):
        key = (scope, fingerprint)
        with self.lock:
            self._prune()
            item = self.entries.get(key)
            if item is None:
                return None
            created, _, answer = item
            self.entries.move_to_end(key)
            value = deepcopy(answer)
            value['meta']['recommendationCache'] = {'hit':True, 'ageMs':round((self.clock()-created)*1000),
                                                     'ttlSeconds':self.ttl}
            return value

    def put(self, scope, fingerprint, answer):
        # Never make an interrupted search or an error look like a stable answer.
        if answer['meta']['status'] not in ('complete', 'infeasible'):
            return
        value = deepcopy(answer)
        value['meta'].pop('recommendationCache', None)
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8'))
        if size > min(self.max_bytes, 2_000_000):
            return
        with self.lock:
            self._prune()
            key = (scope, fingerprint)
            previous = self.entries.pop(key, None)
            if previous:
                self.bytes -= previous[1]
            self.entries[key] = (self.clock(), size, value)
            self.bytes += size
            while len(self.entries) > self.max_entries or self.bytes > self.max_bytes:
                _, (_, removed_size, _) = self.entries.popitem(last=False)
                self.bytes -= removed_size

    def forget(self, scope=None):
        with self.lock:
            for key in list(self.entries):
                if scope is None or key[0] == scope:
                    self.bytes -= self.entries.pop(key)[1]


def cache_fingerprint(payload, catalog, context, build, solver):
    # Hash the actual current inputs as well as declared source versions. The
    # cache key retains only a digest, not review text or a school credential.
    meta=context['meta'];review=meta.get('reviewAnalysis') or {}
    versions={key:meta.get(key) for key in ('dataVersion','policyVersion','analysisId','featureSource',
              'sample','academicConnected','catalogConnected','planningOnly')}
    versions['review']={key:review.get(key) for key in ('analysisId','fingerprint','analyzer','model','modelRevision','rulesVersion')}
    return save_hash({'request':payload, 'catalog':catalog, 'limit':context['creditLimit'],
        'graduationAreas':context['graduationAreas'], 'graduationDiversity':context.get('graduationDiversity'),
        'versions':versions, 'build':build, 'solver':solver})
