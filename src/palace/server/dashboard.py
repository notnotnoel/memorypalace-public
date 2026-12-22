"""Owner dashboard: server-rendered, no JavaScript, full page loads. Step-up (TOTP) cookie session, 15 min."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from palace.core.errors import PalaceError
from palace.core.scope import Backing, Clearance, HttpToken, Passport, named_scope
from palace.keeper import access, bus, insights, nightly, owner, quality, review
from palace.keeper.service import Palace
from palace.server import theme

T = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
COOKIE = "palace_session"
SHIM = str(Path(__file__).resolve().parents[3] / ".venv" / "bin" / "palace")
PRESETS = [("claude-code", "Claude Code", "claude mcp add -s user palace -- {shim} mcp --agent {name}"),
           ("codex", "Codex", "codex mcp add palace -- {shim} mcp --agent {name}"),
           ("gemini", "Gemini CLI", "gemini mcp add palace {shim} mcp --agent {name}"),
           ("other", "Other (any MCP client)", "Command: {shim}   Args: mcp --agent {name}")]

T.env.filters["timestamp"] = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "never"  # type: ignore[assignment]
T.env.globals["light"] = theme.css(theme.LIGHT)  # type: ignore[assignment]
T.env.globals["dark"] = theme.css(theme.DARK)  # type: ignore[assignment]


def build(P: Palace) -> APIRouter:
    r = APIRouter(include_in_schema=False)

    def csrf_for(sid: str) -> str:
        return hmac.new(P.secret, sid.encode(), hashlib.sha256).hexdigest()[:32]

    def page(req: Request, name: str, status: int = 200, **ctx):
        sid = req.cookies.get(COOKIE)
        q = req.query_params
        return T.TemplateResponse(req, name, {"signed_in": bool(sid), "csrf": csrf_for(sid) if sid else "", "msg": q.get("msg"), "err": q.get("err"), **ctx}, status_code=status)

    def go(path: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
        sep = "&" if "?" in path else "?"
        extra = f"{sep}msg={quote(msg)}" if msg else f"{sep}err={quote(err)}" if err else ""
        return RedirectResponse(path + extra, status_code=303)

    def session(req: Request) -> str | None:
        sid = req.cookies.get(COOKIE)
        try:
            P.gate.require_stepup(sid)
            return sid
        except PalaceError:
            return None

    async def form(req: Request) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs((await req.body()).decode()).items()}

    async def posted(req: Request) -> tuple[str, dict[str, str]] | RedirectResponse:
        sid = session(req)
        f = await form(req)
        if not sid:
            return go("/login", err="Your session ended. Sign in again.")
        if not hmac.compare_digest(f.get("csrf", ""), csrf_for(sid)):
            return go("/", err="That form was not valid. Try again.")
        return sid, f

    def guard(req: Request) -> RedirectResponse | None:
        return None if session(req) else go("/login", err="Sign in to continue.")

    @r.get("/login", response_class=HTMLResponse)
    def login_page(req: Request):
        return page(req, "login.html")

    @r.post("/login")
    async def login(req: Request):
        f = await form(req)
        try:
            sid = P.gate.stepup(f.get("code", "").replace(" ", ""))
        except PalaceError:
            return go("/login", err="That code was not accepted. Check the code and try again.")
        resp = go("/", msg="Signed in. This session lasts 15 minutes.")
        resp.set_cookie(COOKIE, sid, httponly=True, samesite="strict", max_age=15 * 60)
        return resp

    @r.post("/logout")
    async def logout(req: Request):
        resp = go("/login", msg="Signed out.")
        resp.delete_cookie(COOKIE)
        return resp

    @r.get("/", response_class=HTMLResponse)
    def health(req: Request):
        if (g := guard(req)):
            return g
        h = P.health()
        problems = owner.verify(P)
        status = "Stopped: a write error needs attention" if not h["ok"] else ("Degraded: model is off, using rules only" if h["model"] == "rules-only" else "Healthy")
        if problems:
            status = "Needs attention: index check found problems"
        return page(req, "health.html", h=h, state=status, problems=problems, o=insights.overview(P), now=P.clock())

    @r.get("/classes", response_class=HTMLResponse)
    def classes_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "classes.html", rows=insights.classes(P))

    @r.get("/latest", response_class=HTMLResponse)
    def latest_page(req: Request, kind: str = "", room: str = ""):
        if (g := guard(req)):
            return g
        return page(req, "latest.html", rows=insights.latest(P, kind, room), kind=kind, room=room, kinds=[c["kind"] for c in insights.classes(P)])

    @r.get("/connect", response_class=HTMLResponse)
    def connect_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "connect.html", clients=insights.clients(P), rooms=[m["room"] for m in P.map(owner.owner_passport())["rooms"]],
                    presets=PRESETS, shim=SHIM, new=req.query_params.get("new"))

    @r.post("/connect")
    async def connect_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        _, f = x
        name = "".join(ch for ch in f.get("name", "").strip().lower().replace(" ", "-") if ch.isalnum() or ch in "-_")[:40]
        if not name:
            return go("/connect", err="Give the client a name.")
        rooms = f.get("rooms", "*") or "*"
        read = Clearance(level="none") if f.get("access") == "write" else Clearance(level="open")
        try:
            tok = P.gate.issue(Passport(agent=name, backing=Backing.CLOUD, channel=HttpToken(), rooms=frozenset(rooms.split(",")), read=read))
        except PalaceError as e:
            return go("/connect", err=e.message)
        tdir = Path.home() / ".palace" / "tokens"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / name).write_text(tok or "")
        (tdir / name).chmod(0o600)
        return go(f"/connect?new={quote(name)}", msg=f"“{name}” is connected. Its key is saved on this Mac, not shown here.")

    @r.post("/connect/revoke")
    async def connect_revoke(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        _, f = x
        P.gate.revoke(f.get("agent", ""))
        (Path.home() / ".palace" / "tokens" / "".join(c for c in f.get("agent", "") if c.isalnum() or c in "-_")).unlink(missing_ok=True)
        return go("/connect", msg="Client removed. Its key no longer works.")

    @r.get("/map", response_class=HTMLResponse)
    def map_(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "map.html", m=P.map(owner.owner_passport()))

    @r.get("/records", response_class=HTMLResponse)
    def records(req: Request, q: str = "", room: str = ""):
        if (g := guard(req)):
            return g
        rows = owner.list_records(P, q or room)
        return page(req, "records.html", rows=rows, q=q or room)

    @r.get("/record/{id}", response_class=HTMLResponse)
    def record(req: Request, id: str):
        if (g := guard(req)):
            return g
        try:
            return page(req, "record.html", r=owner.record_view(P, id))
        except PalaceError:
            return go("/records", err="That record does not exist.")

    @r.get("/declassify/{id}", response_class=HTMLResponse)
    def declassify_page(req: Request, id: str):
        if (g := guard(req)):
            return g
        v = owner.record_view(P, id)
        if not v["flags"]:
            return go(f"/record/{id}", err="That record is already open to all agents.")
        return page(req, "declassify.html", r=v)

    @r.post("/declassify/{id}")
    async def declassify_do(req: Request, id: str):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            v = owner.record_view(P, id)
            owner.declassify(P, sid, id, named_scope(f.get("to", "shared"), v["room"]))
        except (PalaceError, ValueError) as e:
            return go(f"/record/{id}", err=getattr(e, "message", str(e)))
        return go(f"/record/{id}", msg=f"Declassified “{v['title']}” at {time.strftime('%H:%M', time.localtime(P.clock()))}.")

    @r.get("/forget", response_class=HTMLResponse)
    def forget_page(req: Request):
        if (g := guard(req)):
            return g
        pend = [{**e, "due_text": time.strftime("%H:%M", time.localtime(e["due"]))} for e in owner.forget_pending(P)]
        return page(req, "forget.html", pending=pend)

    @r.get("/forget/confirm/{id}", response_class=HTMLResponse)
    def forget_confirm(req: Request, id: str):
        if (g := guard(req)):
            return g
        return page(req, "forget_confirm.html", r=owner.record_view(P, id), cannot=owner.UNERASABLE)

    @r.post("/forget")
    async def forget_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            out = owner.forget_request(P, sid, [f["id"]])
        except (PalaceError, KeyError) as e:
            return go("/forget", err=getattr(e, "message", "Could not forget that."))
        t = time.strftime("%H:%M", time.localtime(out["pending_until"]))
        return go("/forget", msg=f"“{out['titles'][0]}” will be forgotten at {t}. Undo until then.")

    @r.post("/forget/undo")
    async def forget_undo(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        return go("/forget", msg="Forget cancelled. The record is kept." if owner.forget_undo(P, sid, f.get("id", "")) else "") if f.get("id") else go("/forget")

    @r.get("/access", response_class=HTMLResponse)
    def access_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "access.html", v=access.view(P))

    @r.post("/access")
    async def access_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        act = f.get("do", "")
        try:
            access.stop(P, sid, f.get("id", "")) if act == "stop" else access.decide(P, sid, f.get("id", ""), act == "approve")
        except PalaceError as e:
            return go("/access", err=e.message)
        return go("/access", msg={"approve": "Open for 24 hours at most.", "stop": "Access stopped."}.get(act, "Refused."))

    @r.get("/approve/{id_}", response_class=HTMLResponse)
    def approve_page(req: Request, id_: str):
        """The link an agent gives the owner. No sign-in: the code typed here is the approval, for this one request."""
        a = access.waiting(P, id_)
        return page(req, "approve.html", 200 if a else 404, a=a)

    @r.post("/approve/{id_}")
    async def approve_do(req: Request, id_: str):
        f = await form(req)
        yes = f.get("do") == "approve"
        a = access.waiting(P, id_)
        if a is None:
            return page(req, "approve.html", 404, a=None)
        try:
            access.decide(P, P.gate.stepup(f.get("code", "").replace(" ", "")), id_, yes)
        except PalaceError as e:
            return page(req, "approve.html", 403, a=a, err=f"{e.message} Try again." if e.code != "CAP_EXCEEDED" else "Too many wrong codes. Wait 5 minutes.")
        return page(req, "approve.html", a=None, msg=f"{a['agent']} can read {a['topic']} {'one time' if a['once'] else 'for 24 hours'}." if yes else "Refused.")

    @r.get("/logo.svg")
    def logo():
        return Response((Path(__file__).parent / "templates" / "logo.svg").read_text(), media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    @r.get("/icon.png")
    def icon():
        """The logo for the Dock and the Home Screen, which do not take SVG."""
        return Response((Path(__file__).parent / "templates" / "icon.png").read_bytes(), media_type="image/png", headers={"Cache-Control": "max-age=86400"})

    @r.get("/quality", response_class=HTMLResponse)
    def quality_page(req: Request):
        if (g := guard(req)):
            return g
        qs = [q for q in nightly.questions(P) if q["q"]]
        return page(req, "quality.html", u=nightly.usage(P, P.clock() - 7 * 86400), q=quality.health(P), names=quality.NAMES, clear=quality.clear_shelf(P, dry_run=True), keep=quality.keep_days(P), runs=nightly.reports(P, 14)[::-1], questions=qs)

    @r.get("/review", response_class=HTMLResponse)
    def review_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "review.html", n=review.needs_you(P))

    @r.post("/review/decide")
    async def review_decide(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            review.decide(P, sid, f.get("id", ""), f.get("approve") == "1")
        except PalaceError as e:
            return go("/review", err=e.message)
        return go("/review", msg="Done. Applied." if f.get("approve") == "1" else "Dismissed.")

    @r.post("/review/draft")
    async def review_draft(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            review.approve_draft(P, sid, f.get("id", ""), f.get("approve") == "1")
        except PalaceError as e:
            return go("/review", err=e.message)
        return go("/review", msg="Hand-off published." if f.get("approve") == "1" else "Draft discarded.")

    @r.get("/bus", response_class=HTMLResponse)
    def bus_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "bus.html", agents=bus.visible_agents(P, owner.owner_passport()), held=bus.held(P), dead=bus.dead_letters(P))

    @r.post("/bus/release")
    async def bus_release(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            bus.release(P, sid, f.get("id", ""))
        except PalaceError as e:
            return go("/review", err=e.message)
        return go("/review", msg="Message released to its recipient.")

    @r.get("/sessions", response_class=HTMLResponse)
    def sessions_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "sessions.html", v=owner.sessions_view(P))

    @r.get("/import", response_class=HTMLResponse)
    def import_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "import.html", rep=owner.import_report(P))

    @r.get("/drill", response_class=HTMLResponse)
    def drill(req: Request):
        if (g := guard(req)):
            return g
        t = P.vault.read_text("../reports/drill.json") if (P.home / "reports" / "drill.json").exists() else None
        d = json.loads((P.home / "reports" / "drill.json").read_text()) if (P.home / "reports" / "drill.json").exists() else None
        _ = t
        return page(req, "drill.html", d=d)

    return r
