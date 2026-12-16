"""The A2A information bus (design §8C): the Palace is the bus. Registry, mailbox, relay, clearance-checked delivery,
hop/size/rate limits, topics, and a recorder (every message is an item, so forget and backup cover it)."""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from palace.core.errors import forbidden, invalid, not_found
from palace.core.ids import derived_ulid, sha256
from palace.core.scope import Passport, Restrictions
from palace.keeper import recall as R
from palace.store.vault import Vault
from palace.store.writer import Op, Writer

if TYPE_CHECKING:
    from palace.keeper.service import Palace

MAX_HOPS = 5
MAX_TEXT = 32_000
TTL = 7 * 86400
REG = "bus/agents.json"
STATES = {"submitted", "working", "completed", "failed", "canceled", "input_required", "held", "dead", "expired"}


def _sc(r: Restrictions) -> dict[str, list[str]]:
    return {"flags": sorted(r.flags), "rooms": sorted(r.rooms)}


# ------------------------------------------------------------ registry (owner-managed; tied to passports)
def agents(P: Palace) -> dict[str, Any]:
    t = P.vault.read_text(REG)
    return json.loads(t) if t else {}


def register(P: Palace, step: str | None, name: str, passport: str, card: dict[str, Any] | None = None, endpoint: str | None = None,
             topics: list[str] | None = None) -> dict[str, Any]:
    """Owner action (INV-11). Validates the Agent Card with the official a2a-sdk types."""
    P.gate.require_stepup(step)
    if P.gate.passport(passport) is None:
        raise invalid("No such passport.", "issue the passport first")
    card = card or {"name": name, "description": f"{name} (registered with the Palace)", "version": "1.0.0", "capabilities": {},
                    "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"], "skills": [],
                    "supportedInterfaces": [{"url": f"http://127.0.0.1:7710/a2a/agents/{name}", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]}
    from a2a.types import AgentCard
    from google.protobuf import json_format
    try:
        json_format.ParseDict(card, AgentCard())
    except Exception as e:
        raise invalid("That Agent Card is not valid A2A 1.0.", str(e)[:120]) from None
    reg = agents(P)
    reg[name] = {"card": card, "endpoint": endpoint, "passport": passport, "topics": topics or []}
    P.vault.write_atomic(REG, json.dumps(reg, indent=1).encode())
    return {"registered": name, "mode": "relay" if endpoint else "mailbox"}


def visible_agents(P: Palace, p: Passport) -> list[dict[str, Any]]:
    return [{"name": n, "description": a["card"].get("description", ""), "mode": "relay" if a.get("endpoint") else "mailbox", "topics": a.get("topics", [])}
            for n, a in agents(P).items()]


# ------------------------------------------------------------ send
def _thread_info(P: Palace, ctx: str) -> tuple[int, Restrictions]:
    with P.pools.full().conn() as c:
        rows = c.execute("SELECT flags, rooms, meta FROM items WHERE kind IN ('bus_message','bus_task') AND session=?", (ctx,)).fetchall()
    hops, sc = 0, Restrictions()
    for r in rows:
        hops = max(hops, json.loads(r["meta"]).get("hop", 0))
        sc = sc.union(R.restr(r))
    return hops, sc


def send(P: Palace, p: Passport, to: str, text: str, *, context_id: str | None = None, task_id: str | None = None, message_id: str | None = None,
         attach: list[str] | None = None, topic: str | None = None, state: str | None = None, delegate: bool = False,
         relay: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
    if not text.strip() or len(text) > MAX_TEXT:
        raise invalid("Message is empty or too large.", f"max {MAX_TEXT} characters")
    P.gate.count(p, "writes")
    reg = agents(P)
    if topic:
        return _broadcast(P, p, topic, text, context_id, message_id, attach)
    if to not in reg:
        raise not_found()
    ctx = context_id or derived_ulid(0, "ctx", p.agent, message_id or text, str(P.clock()))
    mid = message_id or derived_ulid(int(P.clock() * 1000), "msg", p.agent, ctx, text)
    hops, tscope = _thread_info(P, ctx)
    hop = hops + 1
    attach = attach or []
    att_rows = R.load_for(p, P.pools.for_passport(p), attach, P.clock()) if attach else []
    R.require_all(att_rows, attach)  # a sender can only attach what it can read
    ascope = Restrictions()
    if attach:
        with P.pools.full().conn() as c:
            for i in attach:
                ascope = ascope.union(R.restr(c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()))
    scope = P.scope_for_write(p, "Bus", Restrictions(), Restrictions()).union(tscope, ascope)  # sender floor ∪ thread ∪ attachments
    rcpt = P.gate.passport(reg[to]["passport"])
    if hop > MAX_HOPS:
        status = "dead"  # loop guard: dead letters show on the dashboard
    elif rcpt is None or not rcpt.can_read(scope):
        status = "held"  # INV-14: held for the owner, never delivered above the recipient's clearance
    else:
        status = state if state in STATES else "submitted"
    tid = task_id or derived_ulid(0, "task", ctx, mid)
    ack = _record(P, p, to, ctx, tid, mid, text, scope, hop, status, delegate, topic)
    out = {**ack, "context_id": ctx, "task_id": tid, "status": status, "hop": hop}
    ep = reg[to].get("endpoint")
    if status == "submitted" and ep and relay:
        if not scope.is_open and not _loopback(ep):
            return out  # restricted bus traffic never leaves the machine
        try:
            resp = relay(ep, _jsonrpc(text, ctx, tid, mid))
            out["relay"] = "ok"
            _absorb(P, p, to, ctx, tid, resp)
        except Exception:
            out["relay"] = "mailbox"  # endpoint down: the task simply stays submitted in the mailbox
    return out


def _loopback(url: str) -> bool:
    from urllib.parse import urlparse
    return urlparse(url).hostname in {"127.0.0.1", "localhost", "::1"}


def _jsonrpc(text: str, ctx: str, tid: str, mid: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "method": "SendMessage",
            "params": {"message": {"messageId": mid, "contextId": ctx, "taskId": tid, "role": "ROLE_USER", "parts": [{"text": text}]}}}


def _absorb(P: Palace, p: Passport, to: str, ctx: str, tid: str, resp: dict[str, Any]) -> None:
    """Record the relay's reply (status update + artifacts) as the recipient's message."""
    res = (resp.get("result") or {})
    task = res.get("task") or res
    st = (task.get("status") or {}).get("state", "")
    txt = "\n".join(pt.get("text", "") for a in task.get("artifacts", []) for pt in a.get("parts", [])) or \
          "\n".join(pt.get("text", "") for pt in ((task.get("status") or {}).get("message") or {}).get("parts", []))
    state = {"TASK_STATE_COMPLETED": "completed", "TASK_STATE_FAILED": "failed", "TASK_STATE_WORKING": "working", "TASK_STATE_CANCELED": "canceled",
             "TASK_STATE_INPUT_REQUIRED": "input_required"}.get(st, "working")
    if txt.strip():
        sender = P.gate.passport(agents(P)[to]["passport"]) or p
        send(P, sender, p.agent if p.agent in agents(P) else to, txt, context_id=ctx, task_id=tid, state=state)
    else:
        set_state(P, tid, state)


def _record(P: Palace, p: Passport, to: str, ctx: str, tid: str, mid: str, text: str, scope: Restrictions, hop: int, status: str,
            delegate: bool, topic: str | None) -> dict[str, Any]:
    msg_id = derived_ulid(0, "busmsg", p.agent, mid)
    meta = {"thread": ctx, "task": tid, "from": p.agent, "to": to, "hop": hop, "message_id": mid, "topic": topic}

    def build(w: Writer):
        if w.full.execute("SELECT 1 FROM items WHERE id=?", (msg_id,)).fetchone():
            return [], {}, {"message_id": mid, "duplicate": True}
        evs, files = [], {}
        recs = [(msg_id, "bus_message", text, "delivered" if status not in ("held", "dead") else status, meta)]
        if not w.full.execute("SELECT 1 FROM items WHERE id=?", (tid,)).fetchone():
            recs.append((tid, "bus_task", f"Task {tid} from {p.agent} to {to}", status, {**meta, "state": status}))
        for rid, rtype, body, st, m in recs:
            path = w.vault.record_path(rtype, rid)
            files[path] = Vault.dump_record({"id": rid, "rtype": rtype, "author": p.agent, "session": ctx, "sources": [], "status": st, "meta": m}, body)
            evs.append(w.new_event("record_written", ulid=rid, rtype=rtype, room="Bus", author=p.agent, session=ctx, scope=_sc(scope), sources=[],
                                   body_hash=sha256(files[path]), seed_ts=P.clock()))
        if w.full.execute("SELECT 1 FROM items WHERE id=?", (tid,)).fetchone() and not any(r[0] == tid for r in recs):
            evs.append(w.new_event("status_changed", target=tid, status=status, meta={"state": status}, scope=_sc(scope), author=p.agent))
        return evs, files, {"message_id": mid}

    ack = P.writer.submit(Op(build, idem=(p.agent, f"bus:{mid}"))).result(timeout=30)
    if delegate and status == "submitted":
        from palace.keeper import sessions
        sessions.handoff(P, p, to=to, room="Bus", goal=text[:300], session=ctx)
    return ack


def set_state(P: Palace, tid: str, state: str) -> None:
    with P.pools.full().conn() as c:
        r = c.execute("SELECT flags, rooms FROM items WHERE id=?", (tid,)).fetchone()
    if r:
        sc = {"flags": [x for x in r["flags"].split(",") if x], "rooms": [x for x in r["rooms"].split(",") if x]}
        P.writer.submit(Op(lambda w: ([w.new_event("status_changed", target=tid, status=state, meta={"state": state}, scope=sc, author="bus")], {}, {}))).result(timeout=30)


def _broadcast(P: Palace, p: Passport, topic: str, text: str, ctx: str | None, mid: str | None, attach: list[str] | None) -> dict[str, Any]:
    """R3-05 topics: a room topic fans out to subscribers whose clearance covers the scope; the rest simply do not get it."""
    delivered, skipped = [], 0
    for name, a in agents(P).items():
        if topic not in a.get("topics", []) or a["passport"] == p.agent:
            continue
        rc = P.gate.passport(a["passport"])
        scope = P.scope_for_write(p, "Bus", Restrictions(), Restrictions())
        if rc is None or not rc.can_read(scope) or not ("*" in rc.rooms or topic.removeprefix("room:") in rc.rooms):
            skipped += 1
            continue
        r = send(P, p, name, text, context_id=ctx, message_id=(mid or "t") + ":" + name)
        delivered.append(name)
        _ = r
    return {"topic": topic, "delivered": delivered, "skipped": skipped}


# ------------------------------------------------------------ mailbox / tasks / owner actions
def inbox(P: Palace, p: Passport) -> list[dict[str, Any]]:
    """Tasks addressed to this agent, still waiting (submitted/working/input_required), readable by it."""
    pool = P.pools.for_passport(p)
    with pool.conn() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM items WHERE kind='bus_message' AND status='delivered' ORDER BY recorded DESC LIMIT 100")
               if json.loads(c.execute("SELECT meta FROM items WHERE id=?", (r[0],)).fetchone()[0]).get("to") == p.agent]
        pending = {r[0] for r in c.execute("SELECT id FROM items WHERE kind='bus_task' AND status IN ('submitted','working','input_required')")}
        tasks = {i: json.loads(c.execute("SELECT meta FROM items WHERE id=?", (i,)).fetchone()[0]).get("task") for i in ids}
    keep = [i for i in ids if tasks[i] in pending]
    return R.load_for(p, pool, keep, P.clock())


def tasks_get(P: Palace, p: Passport, tid: str) -> dict[str, Any]:
    with P.pools.for_passport(p).conn() as c:
        r = c.execute("SELECT * FROM items WHERE id=? AND kind='bus_task'", (tid,)).fetchone()
        if r is None or not p.can_read(R.restr(r)):
            raise not_found()
        msgs = [x["id"] for x in c.execute("SELECT id FROM items WHERE kind='bus_message' AND session=? ORDER BY recorded", (r["session"],))]
        return {"id": tid, "context_id": r["session"], "state": r["status"], "messages": R.load_for(p, P.pools.for_passport(p), msgs, P.clock())}


def release(P: Palace, step: str | None, tid: str) -> dict[str, Any]:
    """Owner: after declassifying (or deciding it is fine), release a held task to its recipient if it can now read it."""
    P.gate.require_stepup(step)
    with P.pools.full().conn() as c:
        r = c.execute("SELECT * FROM items WHERE id=? AND kind='bus_task' AND status='held'", (tid,)).fetchone()
        if r is None:
            raise not_found()
        to = json.loads(r["meta"])["to"]
        msgs = [x["id"] for x in c.execute("SELECT id FROM items WHERE kind='bus_message' AND session=? AND status='held'", (r["session"],))]
    rc = P.gate.passport(agents(P)[to]["passport"])
    sc = R.restr(r)
    if rc is None or not rc.can_read(sc):
        raise forbidden("The recipient still cannot read this.", "declassify it first")
    sc_d = _sc(sc)
    P.writer.submit(Op(lambda w: ([w.new_event("status_changed", target=i, status=("submitted" if i == tid else "delivered"), meta={"state": "submitted"}, scope=sc_d, author="owner") for i in [tid, *msgs]], {}, {}))).result(timeout=30)
    return {"released": tid}


def expire(P: Palace) -> int:
    old = []
    with P.pools.full().conn() as c:
        old = [(r["id"], r["flags"], r["rooms"]) for r in c.execute("SELECT id,flags,rooms FROM items WHERE kind='bus_task' AND status IN ('submitted','working','input_required') AND recorded<?", (P.clock() - TTL,))]
    if old:
        P.writer.submit(Op(lambda w: ([w.new_event("status_changed", target=i, status="expired", scope={"flags": [x for x in f.split(",") if x], "rooms": [x for x in r.split(",") if x]}, author="bus") for i, f, r in old], {}, {}), lane="background")).result(timeout=30)
    return len(old)


def dead_letters(P: Palace) -> list[dict[str, Any]]:
    with P.pools.full().conn() as c:
        return [dict(r) for r in c.execute("SELECT id,title,room,recorded FROM items WHERE kind IN ('bus_task','bus_message') AND status='dead'")]


def held(P: Palace) -> list[dict[str, Any]]:
    with P.pools.full().conn() as c:
        return [dict(r) for r in c.execute("SELECT id,title,room,recorded FROM items WHERE kind='bus_task' AND status='held'")]


def forget_thread(P: Palace, step: str | None, ctx: str) -> list[str]:
    from palace.keeper import owner
    P.gate.require_stepup(step)
    with P.pools.full().conn() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM items WHERE session=? AND kind IN ('bus_message','bus_task')", (ctx,))]
    if not ids:
        raise not_found()
    return owner.forget_now(P, ids)

