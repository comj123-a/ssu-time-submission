"""Synthetic ASGI streams; no external server, account, or real slow network."""
import asyncio
import json
import unittest
from backend.app.request_limits import BoundedJSONMiddleware


class RequestLimitsTests(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, chunks, *, headers=(), max_bytes=300_000, timeout=10, method='POST', delay=0):
        received, sent, app_bodies = [], [], []
        async def receive():
            if delay: await asyncio.sleep(delay)
            index = len(received)
            received.append(index)
            return chunks[index] if index < len(chunks) else {'type': 'http.disconnect'}
        async def send(message): sent.append(message)
        async def app(scope, receive, send):
            message = await receive()
            app_bodies.append(message.get('body', b''))
            await send({'type':'http.response.start', 'status':200, 'headers':[]})
            await send({'type':'http.response.body', 'body':b'ok'})
        middleware = BoundedJSONMiddleware(app, max_bytes=max_bytes, timeout_seconds=timeout)
        await middleware({'type':'http', 'method':method, 'path':'/api/fake', 'headers':list(headers)}, receive, send)
        return sent[0]['status'], received, app_bodies, b''.join(m.get('body', b'') for m in sent)

    def frames(self, *values):
        return [{'type':'http.request', 'body':value, 'more_body':index < len(values)-1} for index, value in enumerate(values)]

    async def test_chunked_over_limit_stops_without_consuming_remaining(self):
        status, received, bodies, _ = await self.run_stream(self.frames(b'[' * 10, b'x' * 11, b'NEVER_READ'), max_bytes=20)
        self.assertEqual(status, 413); self.assertEqual(received, [0, 1]); self.assertEqual(bodies, [])

    async def test_declared_over_limit_does_not_read_body(self):
        status, received, bodies, _ = await self.run_stream(self.frames(b'NEVER_READ'), headers=[(b'content-length', b'300001')])
        self.assertEqual(status, 413); self.assertEqual(received, []); self.assertEqual(bodies, [])

    async def test_boundary_and_valid_chunks_are_replayed_once(self):
        payload = json.dumps({'text':'한국어 {} [문자] " 따옴표 \\ 끝'}, ensure_ascii=False).encode()
        status, received, bodies, _ = await self.run_stream(self.frames(payload[:10], payload[10:]), max_bytes=len(payload), headers=[(b'content-length', str(len(payload)).encode())])
        self.assertEqual(status, 200); self.assertEqual(received, [0, 1]); self.assertEqual(bodies, [payload])

    async def test_malformed_or_ambiguous_length_is_rejected(self):
        for lengths in ([b'-1'], [b'+2'], [b'bad'], [b'2', b'2'], [b'9' * 13]):
            status, received, _, _ = await self.run_stream(self.frames(b'{}'), headers=[(b'content-length', x) for x in lengths])
            self.assertEqual(status, 400); self.assertEqual(received, [])
        self.assertEqual((await self.run_stream(self.frames(b'{}'), headers=[(b'content-length', b'1')]))[0], 400)

    async def test_json_depth_duplicates_constants_and_unicode_are_redacted(self):
        payloads = [b'[' * 33 + b'0' + b']' * 33, b'{"consent":false,"consent":true}', b'{"nested":{"key":1,"key":2}}', b'{"PRIVATE_INPUT":NaN}', b'{"PRIVATE_INPUT":1e999}', b'{"text":"PRIVATE_INPUT\\ud800"}', b'{broken', b'\xff']
        for payload in payloads:
            status, _, bodies, response = await self.run_stream(self.frames(payload))
            self.assertEqual(status, 422); self.assertEqual(bodies, []); self.assertNotIn(b'PRIVATE_INPUT', response)

    async def test_receive_timeout_and_disconnect_do_not_call_app(self):
        status, _, bodies, _ = await self.run_stream(self.frames(b'{}'), timeout=.01, delay=.05)
        self.assertEqual(status, 408); self.assertEqual(bodies, [])
        status, _, bodies, _ = await self.run_stream([{'type':'http.disconnect'}])
        self.assertEqual(status, 400); self.assertEqual(bodies, [])

    async def test_get_is_not_buffered_or_parsed(self):
        status, received, bodies, _ = await self.run_stream(self.frames(b'not json'), method='GET')
        self.assertEqual(status, 200); self.assertEqual(received, [0]); self.assertEqual(bodies, [b'not json'])


if __name__ == '__main__': unittest.main()
