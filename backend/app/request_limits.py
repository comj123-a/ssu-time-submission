"""Bound HTTP mutation bodies before application parsing, using only public ASGI messages."""
import asyncio
import json
from math import isfinite
from time import monotonic
from starlette.responses import JSONResponse


def reject_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError("nonstandard JSON constant")


def validate_json(body, max_depth):
    text = body.decode('utf-8-sig')
    depth, quoted, escaped = 0, False, False
    for char in text:
        if quoted:
            if escaped: escaped = False
            elif char == '\\': escaped = True
            elif char == '"': quoted = False
        elif char == '"': quoted = True
        elif char in '[{':
            depth += 1
            if depth > max_depth: raise ValueError("JSON depth limit")
        elif char in ']}': depth -= 1
    value = json.loads(text, object_pairs_hook=reject_duplicates, parse_constant=reject_constant)
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.keys()); pending.extend(item.values())
        elif isinstance(item, list): pending.extend(item)
        elif isinstance(item, str): item.encode('utf-8')
        elif isinstance(item, float) and not isfinite(item): raise ValueError("nonfinite JSON number")


class BoundedJSONMiddleware:
    def __init__(self, app, max_bytes=300_000, max_depth=32, timeout_seconds=10, path_limits=None):
        self.app, self.max_bytes, self.max_depth, self.timeout_seconds = app, max_bytes, max_depth, timeout_seconds
        self.path_limits=path_limits or {}

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] in ('GET', 'HEAD', 'OPTIONS'):
            return await self.app(scope, receive, send)

        async def failure(status, code, message):
            await JSONResponse(status_code=status, content={'detail': {'code': code, 'message': message}})(scope, receive, send)

        max_bytes=self.path_limits.get(scope.get('path'),self.max_bytes)
        limit_message=f'요청은 {max_bytes:,}바이트 이하여야 해요.'

        lengths = [value.strip() for key, value in scope.get('headers', []) if key.lower() == b'content-length']
        if len(lengths) > 1 or (lengths and (not lengths[0].isdigit() or len(lengths[0]) > 12)):
            return await failure(400, 'invalid_length', '요청 길이 형식을 확인해 주세요.')
        declared = int(lengths[0]) if lengths else None
        if declared is not None and declared > max_bytes:
            return await failure(413, 'body_too_large', limit_message)
        chunks, size, deadline = [], 0, monotonic() + self.timeout_seconds
        try:
            while True:
                message = await asyncio.wait_for(receive(), timeout=max(0, deadline - monotonic()))
                if message['type'] == 'http.disconnect':
                    return await failure(400, 'request_disconnected', '요청 본문이 완전히 전달되지 않았어요.')
                if message['type'] != 'http.request':
                    return await failure(400, 'invalid_request', '요청 형식을 확인해 주세요.')
                chunk = message.get('body', b'')
                size += len(chunk)
                if size > max_bytes:
                    # Never append the oversized chunk or consume the rest of the stream.
                    return await failure(413, 'body_too_large', limit_message)
                chunks.append(chunk)
                if not message.get('more_body', False): break
        except TimeoutError:
            return await failure(408, 'body_timeout', '요청 본문 수신 시간이 초과됐어요. 같은 입력으로 다시 시도해 주세요.')
        if declared is not None and declared != size:
            return await failure(400, 'length_mismatch', '요청 길이와 실제 본문이 달라요.')
        body = b''.join(chunks)
        if body:
            try: validate_json(body, self.max_depth)
            except (ValueError, UnicodeError, RecursionError):
                return await failure(422, 'invalid_schema', 'JSON 형식·깊이·중복 키·문자·유한 숫자를 확인해 주세요.')
        delivered = False
        async def replay_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()
        await self.app(scope, replay_receive, send)
