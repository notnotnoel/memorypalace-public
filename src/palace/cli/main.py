"""palace CLI (Typer). Every command has --json; exit codes: 0 ok, 1 error, 2 usage, 3 step-up/forbidden, 4 not found."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from palace.core.errors import PalaceError

app = typer.Typer(add_completion=False, help="MemoryPalace: one memory for all your agents.", no_args_is_help=True)
imp = typer.Typer(help="Import notes into the Palace.", no_args_is_help=True)
app.add_typer(imp, name="import")
pp = typer.Typer(help="Passports (who may connect).", no_args_is_help=True)
app.add_typer(pp, name="passport")

HOME = Annotated[Path, typer.Option("--home", envvar="PALACE_HOME", help="Palace home folder.")]
JSON = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]
CODE = Annotated[str, typer.Option("--code", help="6-digit step-up code from your authenticator app.")]
DEFAULT_HOME = Path.home() / ".palace"
EXIT = {"STEPUP_REQUIRED": 3, "FORBIDDEN": 3, "NOT_FOUND": 4}


def _palace(home: Path | None, embed: bool = False):
    from palace.keeper.router import chosen
    from palace.keeper.service import Palace
    h = home or DEFAULT_HOME
    P = Palace(h, provider=chosen(h), embed=embed)
    return P


def _out(data: Any, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2, default=str))
    elif isinstance(data, dict):
        for k, v in data.items():
            typer.echo(f"{k}: {v}")
    else:
        typer.echo(str(data))


def _fail(e: PalaceError, as_json: bool) -> None:
    typer.echo(json.dumps(e.as_dict()) if as_json else f"Error ({e.code}): {e.message} {e.hint}".strip(), err=True)
    raise typer.Exit(EXIT.get(e.code, 1))


def run(home: Path | None, as_json: bool, fn, embed: bool = False):
    try:
        P = _palace(home, embed)
    except PalaceError as e:
        _fail(e, as_json)
        return
    try:
        _out(fn(P), as_json)
    except PalaceError as e:
        _fail(e, as_json)
    finally:
        P.close()


@app.command()
def init(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Create the Palace home, an authenticator secret, and the standard passports."""
    def go(P):
        secret = P.gate.totp_secret()
        P.vault.append_lines("keeper/active.log", [])
        from palace.core.scope import Backing, Clearance, Passport, SocketPeer
        for name, read in (("observer", Clearance(level="none")), ("claude-code-hook", Clearance(level="open"))):  # used by hooks/ over the local socket
            if not P.gate.passport(name):
                P.gate.issue(Passport(agent=name, backing=Backing.CLOUD, channel=SocketPeer(uid=os.getuid()),
                                      rooms=frozenset({"*"}), read=read))
        return {"home": str(P.home), "totp_secret": secret, "next": "Add the secret to your authenticator app, then: palace passport add claude-code"}
    run(home, json_, go)


@app.command()
def health(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Is the Palace healthy? (words, not colours)"""
    def go(P):
        h = P.health()
        return {"status": "Healthy" if h["ok"] and h["model"] != "rules-only" else "Degraded: model off, rules-only" if h["ok"] else "Stopped: write error",
                **{k: h[k] for k in ("records", "queued_jobs", "oldest_job_age_s", "seq")}}
    run(home, json_, go)


@pp.command("add")
def passport_add(agent: str, home: HOME = DEFAULT_HOME, local: Annotated[bool, typer.Option(help="Local model agent (may be given private access via --socket-uid).")] = False,
                 socket_uid: Annotated[int, typer.Option(help="OS user id of a local agent (never your own).")] = -1,
                 private: Annotated[bool, typer.Option(help="Allow private reads (local + socket only).")] = False,
                 write_only: Annotated[bool, typer.Option(help="Cannot read, only write.")] = False,
                 rooms: Annotated[str, typer.Option(help="Comma-separated rooms or *")] = "*", json_: JSON = False):
    """Issue a passport. HTTP agents get a token, shown once."""
    from palace.core.scope import PRIVATE, Backing, Clearance, HttpToken, Passport, SocketPeer
    def go(P):
        read = Clearance(level="none") if write_only else Clearance(level="restricted", flags=frozenset({"local_only", "private"})) if private else Clearance(level="open")
        ch = SocketPeer(uid=socket_uid) if socket_uid >= 0 else HttpToken()
        p = Passport(agent=agent, backing=Backing.LOCAL if local else Backing.CLOUD, channel=ch, rooms=frozenset(rooms.split(",")),
                     read=read, write_floor=PRIVATE if private else Passport.model_fields["write_floor"].default)
        tok = P.gate.issue(p)
        return {"agent": agent, **({"token": tok, "note": "Shown once. Put it in the agent's MCP config."} if tok else {"channel": f"socket uid {socket_uid}"})}
    run(home, json_, go)


@pp.command("list")
def passport_list(home: HOME = DEFAULT_HOME, json_: JSON = False):
    run(home, json_, lambda P: {"agents": P.gate.agents()})


@pp.command("revoke")
def passport_revoke(agent: str, home: HOME = DEFAULT_HOME, json_: JSON = False):
    run(home, json_, lambda P: (P.gate.revoke(agent), {"revoked": agent})[1])


@app.command()
def serve(home: HOME = DEFAULT_HOME, host: str = "127.0.0.1", port: int = 7710, sock: Annotated[str, typer.Option(help="Also listen on this Unix socket (hooks, local agents).")] = "",
          tunnel_port: Annotated[int, typer.Option(help="Also serve the open-tier OAuth tunnel app on this loopback port (0 = off).")] = 0,
          public_base: Annotated[str, typer.Option(help="Public https URL of the tunnel")] = "https://palace.example"):
    """Run the daemon: HTTP + MCP on loopback, optional Unix socket door."""
    import threading

    import uvicorn

    from palace.server.app import create_app
    from palace.server.uds import serve_uds
    P = _palace(home, embed=True)
    P.start_background()
    web = create_app(P, {f"{host}:{port}", host, "palace"})
    if sock:
        threading.Thread(target=serve_uds(web, sock).run, daemon=True).start()
    if tunnel_port:
        from palace.server.tunnel import create_tunnel
        ts = uvicorn.Server(uvicorn.Config(create_tunnel(P, public_base), host="127.0.0.1", port=tunnel_port, log_level="warning", lifespan="off"))
        ts.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        threading.Thread(target=ts.run, daemon=True).start()
    from palace.bus import relay as _rl
    P.notify_post = _rl.forward
    try:
        uvicorn.run(web, host=host, port=port, log_level="warning")
    finally:
        P.close()


@app.command()
def stepup(home: HOME = DEFAULT_HOME, code: str = typer.Option(..., "--code"), json_: JSON = False):
    """Check that your authenticator code works."""
    run(home, json_, lambda P: (P.gate.stepup(code), {"stepup": "ok", "valid_minutes": 15})[1])


@app.command()
def verify(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Check the vault: sequence, checksums, forget ledger, and that open.db holds nothing restricted."""
    from palace.keeper import owner
    try:
        P = _palace(home)
    except PalaceError as e:
        _fail(e, json_)
        return
    try:
        bad = owner.verify(P)
        _out({"ok": not bad, "problems": bad}, json_)
        if bad:
            raise typer.Exit(1)
    finally:
        P.close()


@app.command()
def tick(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Run housekeeping once (the daemon does this every 5 s): attention, due forgets, expiry, Keeper queue."""
    run(home, json_, lambda P: (P.tick(), {"ticked": True})[1])


@app.command()
def rebuild(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Delete both indexes and rebuild them from the vault."""
    from palace.keeper import owner
    run(home, json_, lambda P: (owner.rebuild(P), {"rebuilt": True})[1])


@app.command()
def repair(home: HOME = DEFAULT_HOME, dry_run: Annotated[bool, typer.Option("--dry-run", help="Show the changes, change nothing.")] = False,
           undo: Annotated[str, typer.Option(help="Take back the status changes of one run.")] = "", json_: JSON = False):
    """Bring all stored records to today's quality rules. Deletes nothing. Stop the daemon first; model work continues in the daemon."""
    from palace.keeper import quality
    run(home, json_, lambda P: {"taken_back": quality.undo(P, undo)} if undo else quality.repair(P, dry_run))


@app.command()
def move(ids: list[str], room: Annotated[str, typer.Option(help="The new room.")], home: HOME = DEFAULT_HOME, json_: JSON = False):
    """File records in another room. Who may read them does not change."""
    from palace.keeper import quality
    run(home, json_, lambda P: {"moved": quality.move(P, ids, room)})


@app.command()
def lock(ids: list[str], home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Make records private, with the pages and facts made from them. Only you can open them again (Declassify page)."""
    from palace.keeper import quality
    run(home, json_, lambda P: {"locked": quality.lock(P, ids)})


@app.command()
def clear_shelf(home: HOME = DEFAULT_HOME, days: Annotated[int, typer.Option(help="Only records on the shelf for this many days.")] = 30,
                dry_run: Annotated[bool, typer.Option("--dry-run", help="Show the numbers, delete nothing.")] = False, json_: JSON = False):
    """Delete old records of no use for good. The nightly run does this too; `[shelf] keep_days = 0` in config.toml stops it."""
    from palace.keeper import quality
    run(home, json_, lambda P: quality.clear_shelf(P, max(1, days), dry_run))


@app.command()
def nightly(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Do the nightly run now: tidy, consolidate, test the search, report. The daemon does this at 03:00."""
    from palace.keeper import nightly as N
    run(home, json_, lambda P: N.run(P))


@app.command()
def forget(ids: Annotated[list[str] | None, typer.Argument()] = None, home: HOME = DEFAULT_HOME, code: str = "", pending: bool = False,
           undo: Annotated[str, typer.Option(help="Undo a pending forget by record id.")] = "", json_: JSON = False):
    """Forget records for good (after 10 minutes; undo until then)."""
    from palace.keeper import owner
    def go(P):
        if pending:
            return {"pending": owner.forget_pending(P)}
        sid = P.gate.stepup(code) if code else None
        if undo:
            return {"undone": owner.forget_undo(P, sid, undo)}
        return owner.forget_request(P, sid, ids or [])
    run(home, json_, go)


@app.command()
def declassify(id: str, to: Annotated[str, typer.Option(help="public | shared")] = "public", room: str = "", home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    """Make a restricted record visible to more agents. Owner only; logged; frozen afterwards."""
    from palace.core.scope import named_scope
    from palace.keeper import owner
    def go(P):
        return owner.declassify(P, P.gate.stepup(code) if code else None, id, named_scope(to, room or "Unsorted"))
    run(home, json_, go)


@app.command()
def export(dest: Path, home: HOME = DEFAULT_HOME, code: str = "", fmt: Annotated[str, typer.Option("--format")] = "markdown", json_: JSON = False):
    """Write a plaintext copy (anything running as you can read it)."""
    from palace.keeper import owner
    def go(P):
        return owner.export_plaintext(P, P.gate.stepup(code) if code else None, dest, 0.0, ())
    run(home, json_, go)


@app.command("install-harness")
def install_harness(harness: str, dry_run: bool = False, revert: bool = False, settings: Annotated[Path, typer.Option(help="Claude Code settings file.")] = Path.home() / ".claude" / "settings.json"):
    """Install capture hooks into a harness. Try --dry-run first."""
    from palace.cli import harness as H
    if harness != "claude-code":
        typer.echo("Only claude-code is available in R1.", err=True)
        raise typer.Exit(2)
    script = Path(__file__).resolve().parents[3] / "hooks" / "palace-hook.sh"
    typer.echo(H.install(settings, script, dry_run, revert))


@app.command()
def observe(home: HOME = DEFAULT_HOME, spool: Path = Path.home() / ".palace" / "spool" / "claude-code.jsonl",
            transcripts: Annotated[Path, typer.Option(help="Claude Code transcripts folder")] = Path.home() / ".claude" / "projects", json_: JSON = False):
    """Replay the hook spool and read transcripts (fallback when hooks are off). Safe to run repeatedly."""
    from palace.core.scope import Clearance, Passport
    from palace.keeper import sessions
    from palace.keeper import transcripts as T
    def go(P):
        obs = Passport(agent="observer", rooms=frozenset({"*"}), read=Clearance(level="none"))
        n = 0
        if spool.exists():
            for ln in spool.read_text().splitlines():
                try:
                    d = json.loads(ln)
                    n += sessions.observe(P, obs, d["session_id"], "claude-code", d.get("cwd"), [d])["accepted"]
                except (ValueError, KeyError, PalaceError):
                    continue
            spool.unlink()
        m = 0
        for f in sorted(transcripts.glob("*/*.jsonl")) if transcripts.exists() else []:
            sid, cwd, evs = T.transcript_events(f)
            if sid and evs:
                m += sessions.observe(P, obs, sid, "claude-code", cwd, evs)["accepted"]
        return {"spool_events": n, "transcript_events": m}
    run(home, json_, go)


@imp.command("map")
def import_map(vault_dir: Path, map_path: Annotated[Path, typer.Option("--map")], check: bool = False, sign: bool = False, plain: bool = False, json_: JSON = False):
    """Check or sign the scope map (folder/tag -> room + scope). Unmapped notes are private."""
    from palace.keeper import importer
    if sign:
        _out({"signed": importer.sign(map_path)}, json_)
    if check or not sign:
        r = importer.check(vault_dir, map_path)
        if plain and not json_:
            typer.echo(f"{r['notes']} notes; {r['open']} open ({round(r['open_share'] * 100)}%)")
            for k, v in sorted(r["by_room"].items()):
                typer.echo(f"  {k}: {v}")
        else:
            _out(r, json_)


@imp.command("notes")
def import_notes(vault_dir: Path, map_path: Annotated[Path, typer.Option("--map")], home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Import Obsidian notes (needs a signed map). Re-running creates nothing new for unchanged notes."""
    from palace.core.scope import Clearance, Passport
    from palace.keeper import importer
    sync = Passport(agent="obsidian-sync", rooms=frozenset({"*"}), read=Clearance(level="none"))
    run(home, json_, lambda P: importer.import_notes(P, sync, vault_dir, map_path))


@app.command()
def sync(vault_dir: Path, map_path: Annotated[Path, typer.Option("--map")], home: HOME = DEFAULT_HOME, json_: JSON = False):
    """One sync pass of your notes folder (the signed LaunchAgent wrapper is a [mac] follow-up)."""
    import_notes(vault_dir, map_path, home, json_)


@app.command()
def backup(dest: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Back up the vault (encrypted if config.toml has backup_recipient; see palace backup-key)."""
    from palace.keeper import backup as B
    run(home, json_, lambda P: B.backup(P, dest))


@app.command("backup-key")
def backup_key():
    """Make the backup key once. Put the public line in config.toml; keep the private file in your password manager, then delete it here."""
    from palace.keeper import sealed
    typer.echo(f'backup_recipient = "{sealed.keygen(name="backup")}"   # put this line at the top of config.toml')
    typer.echo(f"Private key: {sealed.OWNER_DIR / 'backup-identity.txt'}  Without it nobody can open the backups.")


@app.command()
def restore(src: Path, to: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Restore the newest backup into an empty folder, applying the forget ledger first. Asks for the backup key if the backup is encrypted."""
    from palace.keeper import backup as B
    key = os.environ.get("PALACE_BACKUP_KEY") or (typer.prompt("Backup key", hide_input=True) if any(src.glob("*.age")) else None)
    out = B.restore(src, to, key)
    typer.echo(json.dumps({"restored_to": str(out)}) if json_ else f"Restored to {out}")


@app.command()
def drill(dest: Path, scratch: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Restore drill: backup, restore to a scratch folder, rebuild, verify, report."""
    from palace.keeper import backup as B
    run(home, json_, lambda P: B.drill(P, dest, scratch))


@app.command("eval-clerk")
def eval_clerk(cases: Path, min_precision: float = 0.85, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Score the Clerk on a labelled set ({"note","facts"} per line). Needs PALACE_OMLX_URL (and OMLX_API_KEY if set up)."""
    from palace.keeper import evals
    def go(P):
        r = evals.clerk_precision(P.router, evals.load(cases))
        if r["precision"] < min_precision:
            raise PalaceError("EVAL_FAILED", f"Clerk precision {r['precision']} is below {min_precision}.", "the model or prompt must not go live")
        return r
    run(home, json_, go)


@app.command()
def golden(cases: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Parity report on the golden set: recall@10 at open tier vs full tier (the 'clearance loss')."""
    from palace.core.scope import Backing, Passport
    from palace.keeper import golden as G
    run(home, json_, lambda P: G.report(P, cases, Passport(agent="golden-open", backing=Backing.CLOUD, rooms=frozenset({"*"}))))


@app.command("import-claude")
def import_claude(home: HOME = DEFAULT_HOME, days: int = 62, projects: Annotated[Path, typer.Option(help="Claude Code projects folder")] = Path.home() / ".claude" / "projects", json_: JSON = False):
    """Import Claude Code session history from the last N days through the normal scrubbing pipeline (unmapped folders stay private)."""
    import time

    from palace.core.scope import Clearance, Passport
    from palace.keeper import sessions
    from palace.keeper import transcripts as T
    def go(P):
        obs = Passport(agent="observer", rooms=frozenset({"*"}), read=Clearance(level="none"))
        cutoff, n_s, n_e = time.time() - days * 86400, 0, 0
        for f in sorted(projects.glob("*/*.jsonl")):
            if f.stat().st_mtime < cutoff:
                continue
            sid, cwd, evs = T.transcript_events(f)
            evs = [e for e in evs if (e.get("t") or cutoff) >= cutoff]
            if sid and evs:
                for i in range(0, len(evs), 500):
                    r = sessions.observe(P, obs, sid, "claude-code", cwd, evs[i:i + 500])
                    n_e += r["accepted"]
                n_s += 1
        return {"sessions": n_s, "events": n_e}
    run(home, json_, go)


@app.command("import-sessions")
def import_sessions(harness: str, path: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Capture another harness's transcript (codex, gemini). Cursor/OpenCode: use palace_checkpoint."""
    from palace.core.scope import Clearance, Passport
    from palace.keeper import adapters, sessions
    if harness in adapters.NO_FILES:
        typer.echo(adapters.NO_FILES[harness])
        raise typer.Exit(0)
    if harness not in adapters.PARSERS:
        typer.echo(f"Unknown harness. Known: {', '.join([*adapters.PARSERS, *adapters.NO_FILES])}", err=True)
        raise typer.Exit(2)
    def go(P):
        obs = Passport(agent="observer", rooms=frozenset({"*"}), read=Clearance(level="none"))
        files = [path] if path.is_file() else sorted(path.rglob("*.json*"))
        n = 0
        for f in files:
            sid, cwd, evs = adapters.PARSERS[harness](f)
            if sid and evs:
                n += sessions.observe(P, obs, sid, harness, cwd, evs)["accepted"]
        return {"files": len(files), "events": n}
    run(home, json_, go)


bus_app = typer.Typer(help="Agent bus (A2A).", no_args_is_help=True)
app.add_typer(bus_app, name="bus")


@bus_app.command("register")
def bus_register(name: str, passport: str, endpoint: Annotated[str, typer.Option(help="A2A endpoint URL; empty = mailbox")] = "", topic: Annotated[list[str] | None, typer.Option()] = None,
                 card: Annotated[Path | None, typer.Option(help="Agent Card JSON file")] = None, home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    from palace.keeper import bus as B
    run(home, json_, lambda P: B.register(P, P.gate.stepup(code) if code else None, name, passport, json.loads(card.read_text()) if card else None, endpoint or None, topic or []))


@app.command()
def seal(text: str, room: str = "Private", home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    """Encrypt a note to your age key here, then store only the ciphertext. The daemon can never read it."""
    from palace.keeper import sealed
    rcpt = sealed.keygen()
    run(home, json_, lambda P: sealed.store(P, P.gate.stepup(code) if code else None, sealed.encrypt(text.splitlines()[0][:60], text, rcpt), room))


@app.command()
def unseal(id: str, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Decrypt a sealed note with the age key kept in ~/.palace-owner."""
    from palace.keeper import sealed
    run(home, json_, lambda P: sealed.decrypt(P, id))


@app.command()
def dream(home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Run the Dreamer and Curator once (they only propose; you decide on the Needs-you page)."""
    from palace.keeper import review
    run(home, json_, lambda P: {"proposed": review.dream(P), **review.curate(P), "you_model": bool(review.you_model(P))})


@app.command("eval-promote")
def eval_promote(role: str, version: str, prompt_file: Path, cases: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Promote a new prompt only if its score does not drop (clerk role)."""
    from palace.keeper import evalgate, evals
    def go(P):
        cs = evals.load(cases)
        return evalgate.promote(P, role, version, prompt_file.read_text(), lambda pr: evals.clerk_precision(P.router, cs, pr)["precision"])
    run(home, json_, go)


@app.command("eval-rollback")
def eval_rollback(role: str, home: HOME = DEFAULT_HOME, json_: JSON = False):
    from palace.keeper import evalgate
    run(home, json_, lambda P: evalgate.rollback(P, role))


@app.command("export-passport")
def export_passport(dest: Path, home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    """Export the whole vault as one portable Palace Passport file (plaintext; step-up)."""
    from palace.keeper import passport as PP
    run(home, json_, lambda P: PP.export_passport(P, P.gate.stepup(code) if code else None, dest))


@app.command("import-passport")
def import_passport(src: Path, to: Path, json_: JSON = False):
    """Unpack a Palace Passport into an empty home (checksums verified). Then: palace rebuild --home <to>."""
    from palace.keeper import passport as PP
    try:
        _out({"home": str(PP.import_passport(src, to))}, json_)
    except PalaceError as e:
        _fail(e, json_)


@app.command("export-adapter")
def export_adapter(name: str, dest: Path, home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    """Write memories in another product's format: mem0, zep, hindsight, letta (plaintext; step-up)."""
    from palace.keeper import passport as PP
    run(home, json_, lambda P: PP.export_adapter(P, P.gate.stepup(code) if code else None, name, dest))


@app.command("import-adapter")
def import_adapter(name: str, src: Path, home: HOME = DEFAULT_HOME, json_: JSON = False):
    """Import another product's memories (mem0, zep, hindsight, letta, chatgpt, claude). They land PRIVATE."""
    from palace.core.scope import Clearance, Passport
    from palace.keeper import passport as PP
    run(home, json_, lambda P: PP.import_adapter(P, Passport(agent="obsidian-sync", rooms=frozenset({"*"}), read=Clearance(level="none")), name, src))


tun = typer.Typer(help="OAuth tunnel (open tier only).", no_args_is_help=True)
app.add_typer(tun, name="tunnel")


@tun.command("client-add")
def tunnel_client_add(name: str, passport: str, home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    """Register a remote client. Its passport must be open-tier and cloud-backed. The secret is shown once."""
    from palace.server import tunnel as T
    run(home, json_, lambda P: T.add_client(P, P.gate.stepup(code) if code else None, name, passport))


@tun.command("serve")
def tunnel_serve(home: HOME = DEFAULT_HOME, port: int = 7720, public_base: str = "https://palace.example"):
    """Run the tunnel app on loopback; point Tailscale Funnel or a Cloudflare Tunnel here (never at the daemon)."""
    import uvicorn

    from palace.server.tunnel import create_tunnel
    P = _palace(home, embed=False)
    try:
        uvicorn.run(create_tunnel(P, public_base), host="127.0.0.1", port=port, log_level="warning")
    finally:
        P.close()


@app.command()
def egress(state_dir: Path = Path.home() / ".palace-egress", port: int = 7730, daily_calls: int = 200):
    """Run the egress proxy: the ONLY process with internet. Keys come from ANTHROPIC_API_KEY / OPENAI_API_KEY / TELEGRAM_BOT_TOKEN in THIS process's
    environment, never the daemon's. Secret: <state-dir>/secret (created, 0600). Kill switch: create <state-dir>/KILL."""
    import secrets as sec

    import uvicorn

    from palace.egress.app import create_egress
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    sf = state_dir / "secret"
    if not sf.exists():
        sf.write_text(sec.token_urlsafe(32))
        sf.chmod(0o600)
    keys = {"api.anthropic.com": os.environ.get("ANTHROPIC_API_KEY", ""), "api.openai.com": os.environ.get("OPENAI_API_KEY", ""), "api.telegram.org": os.environ.get("TELEGRAM_BOT_TOKEN", "")}
    uvicorn.run(create_egress(sf.read_text(), keys, state_dir, daily_calls=daily_calls), host="127.0.0.1", port=port, log_level="warning")


@app.command("you-card")
def you_card(file: Path, home: HOME = DEFAULT_HOME, code: str = "", json_: JSON = False):
    """Set the shared You-card that cloud agents may read (owner-written)."""
    def go(P):
        P.gate.require_stepup(P.gate.stepup(code) if code else None)
        P.vault.write_atomic("you-card.md", file.read_bytes())
        return {"you_card": "saved"}
    run(home, json_, go)


@app.command("mcp")
def mcp_shim(agent: str = typer.Option(..., "--agent"), url: str = "http://127.0.0.1:7710/mcp"):
    """stdio MCP shim for clients that need stdio: forwards to the daemon (open tier). Lazy imports only."""
    import urllib.request
    tok = os.environ.get("PALACE_TOKEN") or (Path.home() / ".palace" / "tokens" / agent).read_text().strip() if (Path.home() / ".palace" / "tokens" / agent).exists() or os.environ.get("PALACE_TOKEN") else ""
    for line in sys.stdin:
        if not line.strip():
            continue
        req = urllib.request.Request(url, data=line.encode(), headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                                                                       "Authorization": f"Bearer {tok}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read().decode().strip()
        except Exception as e:
            body = json.dumps({"jsonrpc": "2.0", "id": json.loads(line).get("id"), "error": {"code": -32000, "message": f"Palace is not reachable: {type(e).__name__}"}})
        if body:
            sys.stdout.write(body + "\n")
            sys.stdout.flush()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
