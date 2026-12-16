// MemoryPalace TypeScript SDK. Generated from contracts/openapi.json: do not edit by hand.
export class PalaceError extends Error {
  status: number; body: unknown;
  constructor(status: number, body: unknown) { super(`${status}: ${JSON.stringify(body)}`); this.status = status; this.body = body; }
}

export class Palace {
  baseUrl: string; token: string;
  constructor(baseUrl = 'http://127.0.0.1:7710', token = '') { this.baseUrl = baseUrl; this.token = token; }
  private async call(method: string, path: string, body?: unknown): Promise<any> {
    const r = await fetch(this.baseUrl + path, { method, headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${this.token}` }, body: body === undefined ? undefined : JSON.stringify(body) });
    const t = await r.text(); let j: unknown = t; try { j = JSON.parse(t); } catch {}
    if (!r.ok) throw new PalaceError(r.status, j);
    return j;
  }
  agents(): Promise<any> { return this.call('GET', '/v1/agents'); }
  ask(args: { budget_tokens?: any; question: any; session_id?: any }): Promise<any> { return this.call('POST', '/v1/ask', args); }
  brief(args: { budget_tokens?: any; folder?: any; session_id?: any }): Promise<any> { return this.call('POST', '/v1/brief', args); }
  capture(args: { text: any }): Promise<any> { return this.call('POST', '/v1/capture', args); }
  checkpoint(args: { cwd?: any; harness?: any; session_id: any; summary: any }): Promise<any> { return this.call('POST', '/v1/checkpoint', args); }
  claim(args: { id: any; session_id: any }): Promise<any> { return this.call('POST', '/v1/claim', args); }
  handoff(args: { artifacts?: any; constraints?: any; decisions?: any; done?: any; goal: any; open_questions?: any; remaining?: any; room: any; session_id: any; to?: any }): Promise<any> { return this.call('POST', '/v1/handoff', args); }
  health(): Promise<any> { return this.call('GET', '/v1/health'); }
  inbox(): Promise<any> { return this.call('GET', '/v1/inbox'); }
  map(): Promise<any> { return this.call('GET', '/v1/map'); }
  observe(args: { cwd?: any; events: any; harness: any; session_id: any }): Promise<any> { return this.call('POST', '/v1/observe', args); }
  open(args: { ids: any; session_id?: any }): Promise<any> { return this.call('POST', '/v1/open', args); }
  outcome(args: { ids: any; result: any; session_id?: any }): Promise<any> { return this.call('POST', '/v1/outcome', args); }
  propose(args: { evidence: any; kind?: any; text: any }): Promise<any> { return this.call('POST', '/v1/propose', args); }
  recall(args: { budget_tokens?: any; cursor?: any; query?: any; room?: any; session_id?: any; types?: any }): Promise<any> { return this.call('POST', '/v1/recall', args); }
  retain(args: { idempotency_key?: any; room?: any; scope?: any; session_id?: any; text: any; type?: any }): Promise<any> { return this.call('POST', '/v1/retain', args); }
  send(args: { attach?: any; context_id?: any; delegate?: any; state?: any; task_id?: any; text: any; to?: any; topic?: any }): Promise<any> { return this.call('POST', '/v1/send', args); }
  sessions(args: { level?: any; query?: any; session_id?: any }): Promise<any> { return this.call('POST', '/v1/sessions', args); }
}
