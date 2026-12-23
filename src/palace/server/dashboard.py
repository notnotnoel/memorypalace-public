"""Owner dashboard: server-rendered, full page loads, works without JavaScript (the chat has a few lines that show "Thinking"). Step-up (TOTP) cookie session, 15 min."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from palace.core.errors import PalaceError
from palace.core.scope import Backing, Clearance, HttpToken, Passport, named_scope
from palace.keeper import access, ask, backup, bus, insights, nightly, owner, quality, review
from palace.keeper.service import Palace
from palace.server import theme

T = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
COOKIE = "palace_session"
SHIM = str(Path(__file__).resolve().parents[3] / ".venv" / "bin" / "palace")
PRESETS = [("claude-code", "Claude Code", "claude mcp add -s user palace -- {shim} mcp --agent {name}"),
           ("codex", "Codex", "codex mcp add palace -- {shim} mcp --agent {name}"),
           ("gemini", "Gemini CLI", "gemini mcp add palace {shim} mcp --agent {name}"),
           ("other", "Other (any MCP client)", "Command: {shim}   Args: mcp --agent {name}")]

# Main menu: group -> pages (path, name, what it is for). The page header and the guide on the overview use the same words.
NAV = [("Overview", [("/", "Overview", "See if all is well, and do the main jobs from here.")]),
       ("Needs you", [("/review", "Needs you", "Questions and suggestions that wait for your yes or no.")]),
       ("Memories", [("/records", "Find", "Search everything that is saved, also your private memories."),
                     ("/latest", "Newest", "What was saved last."),
                     ("/map", "Rooms", "A room holds the memories of one subject or project. You choose which agents can use it."),
                     ("/sessions", "Sessions", "Short summaries of past work with your agents, and notes from one session to the next."),
                     ("/classes", "Types", "The kinds of memory, and how many there are of each.")]),
       ("Agents", [("/connect", "Connected", "The AI tools that use this memory, and what each one can see."),
                   ("/access", "Private data", "An agent must ask before it reads private data. You say yes or no here. A yes ends after 24 hours at most."),
                   ("/bus", "Messages", "Agents can send messages to each other. You see here if one is stuck.")]),
       ("Care", [("/drill", "Backups", "A backup is a safe copy of all memories. A check proves that the copy works."),
                 ("/model", "Helper model", "The AI model on this Mac that writes summaries and answers you. See if it works, or choose another one."),
                 ("/quality", "Quality", "How often agents find what they look for."),
                 ("/forget", "Forget", "Memories that will be deleted soon. You can still stop it here."),
                 ("/import", "Imports", "Notes that were copied in from other places, such as Obsidian.")])]
PAGES = {path: (group, name, what) for group, pages in NAV for path, name, what in pages}
UNDER = {"record": "Memories", "declassify": "Memories", "forget": "Care"}  # pages that are not in the menu
KINDS = {"fact": "Fact", "belief": "Conclusion", "entity": "Person or project", "playbook": "How-to", "event": "Note", "experience": "Lesson", "observation": "Raw session note",
         "session_card": "Session summary", "handoff": "Hand-off", "page": "Room summary", "review": "Question for you", "you_model": "About you"}
STATUS = {"active": "In use", "stale": "Maybe old", "superseded": "Replaced by a newer one", "archived": "Put away", "proposed": "Waits for you", "draft": "Waits for you", "disputed": "Marked as wrong"}
WHO = {"room": "Only agents in the room", "all": "All connected agents", "private": "Private: only you"}

T.env.filters["timestamp"] = lambda t: time.strftime("%-d %b %Y, %H:%M", time.localtime(t)) if t else "never"  # type: ignore[assignment]
T.env.filters["iso"] = lambda t: time.strftime("%-d %b %Y, %H:%M", datetime.fromisoformat(t).astimezone().timetuple()) if t else "never"  # type: ignore[assignment]
T.env.filters["kind"] = lambda k: KINDS.get(k, k.replace("_", " ").capitalize())  # type: ignore[assignment]
T.env.filters["status"] = lambda k: STATUS.get(k, k.replace("_", " ").capitalize())  # type: ignore[assignment]
T.env.globals["light"] = theme.css(theme.LIGHT)  # type: ignore[assignment]
T.env.globals.update(ground=theme.LIGHT["bg2"], nav=NAV, who=WHO, presets=PRESETS)  # type: ignore[arg-type]


def build(P: Palace) -> APIRouter:
    r = APIRouter(include_in_schema=False)
    chats: dict[str, list[dict[str, object]]] = {}  # session -> talk with the helper model; in memory only

    def csrf_for(sid: str) -> str:
        return hmac.new(P.secret, sid.encode(), hashlib.sha256).hexdigest()[:32]

    def page(req: Request, name: str, status: int = 200, **ctx):
        sid = req.cookies.get(COOKIE)
        q, path = req.query_params, req.url.path
        group, _, what = PAGES.get(path) or (UNDER.get(path.split("/")[1], ""), "", "")
        return T.TemplateResponse(req, name, {"group": group, "what": what, "signed_in": bool(sid), "csrf": csrf_for(sid) if sid else "", "msg": q.get("msg"), "err": q.get("err"), **ctx}, status_code=status)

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
        """Ticked boxes with one name come back as one list with commas."""
        return {k: ",".join(v) for k, v in parse_qs((await req.body()).decode()).items()}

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
        chats.pop(req.cookies.get(COOKIE, ""), None)
        resp = go("/login", msg="Signed out.")
        resp.delete_cookie(COOKIE)
        return resp

    @r.get("/", response_class=HTMLResponse)
    def health(req: Request):
        if (g := guard(req)):
            return g
        h = P.health()
        problems = owner.verify(P)
        n, ready = review.needs_you(P), P.router.ready()
        if not h["ok"]:
            state, good = "Saving has stopped. Restart MemoryPalace.", False
        elif problems:
            state, good = "The memory store needs a check", False
        elif not ready:
            state, good = "Working, but the helper model is off", True
        else:
            state, good = "Everything works", True
        return page(req, "health.html", state=state, good=good, problems=problems, o=insights.overview(P), needs=sum(len(v) for v in n.values()), waiting=n["access"],
                    open=access.view(P)["open"], rooms=owner.rooms(P), agents=len(P.gate.agents()), ready=ready, model=h["model"], turns=chats.get(req.cookies.get(COOKIE, ""), []), folder=backup.folder(P))

    @r.post("/chat")
    async def chat_do(req: Request):
        """The owner's own talk: it reads private memories too. The model runs on this Mac, and the talk is not saved."""
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        if f.get("do") == "clear":
            chats.pop(sid, None)
            return go("/")
        q = f.get("q", "").strip()[:500]
        if not q:
            return go("/", err="Type a message first.")
        turns = chats.get(sid, [])
        try:
            t = await anyio.to_thread.run_sync(lambda: ask.chat(P, owner.owner_passport(), turns, q))
        except PalaceError as e:
            return go("/", err=e.message)
        chats[sid] = [*turns, t][-20:]
        while len(chats) > 3:  # sessions that ended
            chats.pop(next(iter(chats)))
        return go("/#chat")

    @r.get("/model", response_class=HTMLResponse)
    def model_page(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "model.html", servers=owner.helpers(P), ready=P.router.ready(), model=P.health()["model"])

    @r.post("/model")
    async def model_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        url, _, model = f.get("model", "").partition(" ")
        try:
            await anyio.to_thread.run_sync(lambda: owner.set_helper(P, sid, url, model))
        except PalaceError as e:
            return go("/model", err=e.message)
        return go("/model", msg=f"{model.split('/')[-1]} answered the test. It is the helper model now.")

    @r.post("/remember")
    async def remember_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            ack = await anyio.to_thread.run_sync(lambda: owner.remember(P, sid, f.get("text", ""), f.get("room", ""), f.get("who", "")))
        except PalaceError as e:
            return go("/records", err=e.message)
        return go(f"/record/{ack['event_id']}", msg="Saved.")

    @r.post("/rooms")
    async def room_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        try:
            name = owner.make_room(P, sid, f.get("name", ""), f.get("who", ""))
        except PalaceError as e:
            return go("/map", err=e.message)
        return go("/map", msg=f"The room “{name}” is ready." + (" Next: open Agents and give an agent this room." if f.get("who") == "room" else ""))

    @r.post("/drill")
    async def drill_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        check = f.get("do") == "check"
        try:
            out = await anyio.to_thread.run_sync(lambda: backup.by_owner(P, sid, check))
        except (PalaceError, OSError) as e:
            return go("/drill", err=getattr(e, "message", "The backup folder cannot be used. Check that the disk is connected."))
        if check and not out["ok"]:
            return go("/drill", err="The check found a problem with the backup.")
        return go("/drill", msg="The backup works: a copy was restored and compared." if check else "Backup done.")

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
        return page(req, "connect.html", clients=insights.clients(P), rooms=owner.rooms(P), shim=SHIM, new=req.query_params.get("new"),
                    tool=req.query_params.get("tool"))

    @r.post("/connect")
    async def connect_do(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        _, f = x
        name = "".join(ch for ch in f.get("name", "").strip().lower().replace(" ", "-") if ch.isalnum() or ch in "-_")[:40]
        if not name:
            return go("/connect", err="Give the agent a name.")
        if P.gate.passport(name):  # a second key would stop the agent that uses the first one
            return go("/connect", err=f"“{name}” is already connected. Use Change next to its name.")
        rooms = f.get("rooms", "")
        if not rooms:
            return go("/connect", err="Choose one room or more.")
        read = Clearance(level="none") if f.get("access") == "write" else Clearance(level="open")
        try:
            tok = P.gate.issue(Passport(agent=name, backing=Backing.CLOUD, channel=HttpToken(), rooms=frozenset(rooms.split(",")), read=read))
        except PalaceError as e:
            return go("/connect", err=e.message)
        tdir = Path.home() / ".palace" / "tokens"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / name).write_text(tok or "")
        (tdir / name).chmod(0o600)
        tool = f"&tool={quote(f['tool'])}" if f.get("tool") else ""
        return go(f"/connect?new={quote(name)}{tool}", msg=f"“{name}” has a key now. Do the last step below.")

    @r.post("/connect/change")
    async def connect_change(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        sid, f = x
        if not f.get("rooms"):
            return go("/connect", err="Choose one room or more. To stop an agent, use Remove.")
        try:
            P.gate.change(sid, f.get("agent", ""), frozenset(f["rooms"].split(",")), f.get("access") == "read")
        except PalaceError as e:
            return go("/connect", err=e.message)
        return go("/connect", msg=f"Saved. “{f['agent']}” has the new access now.")

    @r.post("/connect/revoke")
    async def connect_revoke(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        _, f = x
        P.gate.revoke(f.get("agent", ""))
        (Path.home() / ".palace" / "tokens" / "".join(c for c in f.get("agent", "") if c.isalnum() or c in "-_")).unlink(missing_ok=True)
        return go("/connect", msg="Agent removed. Its key no longer works.")

    @r.get("/map", response_class=HTMLResponse)
    def map_(req: Request):
        if (g := guard(req)):
            return g
        return page(req, "map.html", rooms=owner.rooms(P))

    @r.get("/records", response_class=HTMLResponse)
    def records(req: Request, q: str = ""):
        if (g := guard(req)):
            return g
        return page(req, "records.html", rows=owner.list_records(P, q), q=q, rooms=owner.rooms(P))

    @r.get("/record/{id}", response_class=HTMLResponse)
    def record(req: Request, id: str):
        if (g := guard(req)):
            return g
        try:
            return page(req, "record.html", r=owner.record_view(P, id), rooms=owner.rooms(P))
        except PalaceError:
            return go("/records", err="That memory does not exist.")

    @r.post("/record/{id}")
    async def record_do(req: Request, id: str):
        """Make a memory private, or put it in another room."""
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        f, back = x[1], f"/record/{id}"
        if f.get("do") == "lock":
            n = quality.lock(P, [id])
            return go(back, msg=f"Private now, with {n - 1} memories made from it." if n > 1 else "Private now.")
        if f.get("room") not in {m["room"] for m in owner.rooms(P)}:
            return go(back, err="That room does not exist.")
        quality.move(P, [id], f["room"])
        return go(back, msg=f"Moved to {f['room']}. Who can read it did not change.")

    @r.get("/declassify/{id}", response_class=HTMLResponse)
    def declassify_page(req: Request, id: str):
        if (g := guard(req)):
            return g
        v = owner.record_view(P, id)
        if not v["flags"]:
            return go(f"/record/{id}", err="Agents can already read this memory.")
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
        return go(f"/record/{id}", msg=f"Shared “{v['title']}” at {time.strftime('%H:%M', time.localtime(P.clock()))}.")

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
        return go("/forget", msg="Stopped. The memory is kept." if owner.forget_undo(P, sid, f.get("id", "")) else "") if f.get("id") else go("/forget")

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

    @r.post("/access/stop-all")
    async def access_stop_all(req: Request):
        x = await posted(req)
        if isinstance(x, RedirectResponse):
            return x
        for a in access.view(P)["open"]:
            access.stop(P, x[0], a["id"])
        return go("/access", msg="All private data is closed.")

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
        f = P.home / "reports" / "drill.json"
        return page(req, "drill.html", d=json.loads(f.read_text()) if f.exists() else None, last=insights.overview(P)["last_backup"], folder=backup.folder(P),
                    locked=bool(P.config().get("backup_recipient")))

    return r
