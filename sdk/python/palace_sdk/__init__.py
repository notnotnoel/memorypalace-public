"""MemoryPalace Python SDK. Generated from contracts/openapi.json: do not edit by hand."""
from typing import Any

import httpx


class PalaceError(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(f"{status}: {body}")
        self.status, self.body = status, body


class Palace:
    def __init__(self, base_url: str = "http://127.0.0.1:7710", token: str = "", transport: httpx.BaseTransport | None = None, timeout: float = 30.0):
        self._c = httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, transport=transport, timeout=timeout)

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        r = self._c.request(method, path, json=body)
        if r.status_code >= 400:
            raise PalaceError(r.status_code, r.json() if r.headers.get('content-type', '').startswith('application/json') else r.text)
        return r.json()

    def agents(self) -> Any:
        """GET /v1/agents"""
        return self._call('GET', '/v1/agents')

    def ask(self, question: Any, budget_tokens: Any = None, session_id: Any = None) -> Any:
        """POST /v1/ask"""
        body = {k: v for k, v in {'budget_tokens': budget_tokens, 'question': question, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/ask', body)

    def brief(self, budget_tokens: Any = None, folder: Any = None, session_id: Any = None) -> Any:
        """POST /v1/brief"""
        body = {k: v for k, v in {'budget_tokens': budget_tokens, 'folder': folder, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/brief', body)

    def capture(self, text: Any) -> Any:
        """POST /v1/capture"""
        body = {k: v for k, v in {'text': text}.items() if v is not None}
        return self._call('POST', '/v1/capture', body)

    def checkpoint(self, session_id: Any, summary: Any, cwd: Any = None, harness: Any = None) -> Any:
        """POST /v1/checkpoint"""
        body = {k: v for k, v in {'cwd': cwd, 'harness': harness, 'session_id': session_id, 'summary': summary}.items() if v is not None}
        return self._call('POST', '/v1/checkpoint', body)

    def claim(self, id: Any, session_id: Any) -> Any:
        """POST /v1/claim"""
        body = {k: v for k, v in {'id': id, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/claim', body)

    def handoff(self, goal: Any, room: Any, session_id: Any, artifacts: Any = None, constraints: Any = None, decisions: Any = None, done: Any = None, open_questions: Any = None, remaining: Any = None, to: Any = None) -> Any:
        """POST /v1/handoff"""
        body = {k: v for k, v in {'artifacts': artifacts, 'constraints': constraints, 'decisions': decisions, 'done': done, 'goal': goal, 'open_questions': open_questions, 'remaining': remaining, 'room': room, 'session_id': session_id, 'to': to}.items() if v is not None}
        return self._call('POST', '/v1/handoff', body)

    def health(self) -> Any:
        """GET /v1/health"""
        return self._call('GET', '/v1/health')

    def inbox(self) -> Any:
        """GET /v1/inbox"""
        return self._call('GET', '/v1/inbox')

    def map(self) -> Any:
        """GET /v1/map"""
        return self._call('GET', '/v1/map')

    def observe(self, events: Any, harness: Any, session_id: Any, cwd: Any = None) -> Any:
        """POST /v1/observe"""
        body = {k: v for k, v in {'cwd': cwd, 'events': events, 'harness': harness, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/observe', body)

    def open(self, ids: Any, session_id: Any = None) -> Any:
        """POST /v1/open"""
        body = {k: v for k, v in {'ids': ids, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/open', body)

    def outcome(self, ids: Any, result: Any, session_id: Any = None) -> Any:
        """POST /v1/outcome"""
        body = {k: v for k, v in {'ids': ids, 'result': result, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/outcome', body)

    def propose(self, evidence: Any, text: Any, kind: Any = None) -> Any:
        """POST /v1/propose"""
        body = {k: v for k, v in {'evidence': evidence, 'kind': kind, 'text': text}.items() if v is not None}
        return self._call('POST', '/v1/propose', body)

    def recall(self, budget_tokens: Any = None, cursor: Any = None, query: Any = None, room: Any = None, session_id: Any = None, types: Any = None) -> Any:
        """POST /v1/recall"""
        body = {k: v for k, v in {'budget_tokens': budget_tokens, 'cursor': cursor, 'query': query, 'room': room, 'session_id': session_id, 'types': types}.items() if v is not None}
        return self._call('POST', '/v1/recall', body)

    def retain(self, text: Any, idempotency_key: Any = None, room: Any = None, scope: Any = None, session_id: Any = None, type: Any = None) -> Any:
        """POST /v1/retain"""
        body = {k: v for k, v in {'idempotency_key': idempotency_key, 'room': room, 'scope': scope, 'session_id': session_id, 'text': text, 'type': type}.items() if v is not None}
        return self._call('POST', '/v1/retain', body)

    def send(self, text: Any, attach: Any = None, context_id: Any = None, delegate: Any = None, state: Any = None, task_id: Any = None, to: Any = None, topic: Any = None) -> Any:
        """POST /v1/send"""
        body = {k: v for k, v in {'attach': attach, 'context_id': context_id, 'delegate': delegate, 'state': state, 'task_id': task_id, 'text': text, 'to': to, 'topic': topic}.items() if v is not None}
        return self._call('POST', '/v1/send', body)

    def sessions(self, level: Any = None, query: Any = None, session_id: Any = None) -> Any:
        """POST /v1/sessions"""
        body = {k: v for k, v in {'level': level, 'query': query, 'session_id': session_id}.items() if v is not None}
        return self._call('POST', '/v1/sessions', body)

