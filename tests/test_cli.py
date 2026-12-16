import json

import pyotp
from typer.testing import CliRunner

from palace.cli.main import app

R = CliRunner()


def run(home, *args):
    r = R.invoke(app, [*args, "--home", str(home)] if args[0] not in ("install-harness", "import") else list(args))
    return r


def test_cli_flow(tmp_path):
    h = tmp_path / "h"
    r = R.invoke(app, ["init", "--home", str(h), "--json"])
    secret = json.loads(r.stdout)["totp_secret"]
    code = lambda: pyotp.TOTP(secret).now()
    r = R.invoke(app, ["passport", "add", "claude-code", "--home", str(h), "--json"])
    assert r.exit_code == 0 and json.loads(r.stdout)["token"]
    r = R.invoke(app, ["passport", "add", "bad", "--private", "--home", str(h)])      # cloud + private: refused
    assert r.exit_code == 1
    assert R.invoke(app, ["health", "--home", str(h), "--json"]).exit_code == 0
    assert R.invoke(app, ["verify", "--home", str(h), "--json"]).exit_code == 0
    r = R.invoke(app, ["forget", "01AAAAAAAAAAAAAAAAAAAAAAAA", "--home", str(h), "--json"])   # no step-up
    assert r.exit_code == 3
    r = R.invoke(app, ["forget", "01AAAAAAAAAAAAAAAAAAAAAAAA", "--code", code(), "--home", str(h)])
    assert r.exit_code == 4
    assert R.invoke(app, ["stepup", "--code", "000000", "--home", str(h)]).exit_code == 3
    assert R.invoke(app, ["forget", "--pending", "--home", str(h), "--json"]).exit_code == 0


def test_import_cli_plain_and_signed(tmp_path):
    notes = tmp_path / "vault"
    (notes / "Projects").mkdir(parents=True)
    (notes / "Projects" / "a.md").write_text("# Alpha\nThe alpha project uses uv.")
    (notes / "Journal.md").write_text("private diary entry")
    m = tmp_path / "map.toml"
    m.write_text('[[rule]]\npath = "Projects"\nroom = "Builds/Alpha"\nscope = "shared"\n')
    h = tmp_path / "h"
    r = R.invoke(app, ["import", "map", str(notes), "--map", str(m), "--check", "--plain"])
    assert "2 notes; 1 open (50%)" in r.stdout and "Unsorted [restricted]: 1" in r.stdout and "\x1b[" not in r.stdout
    r = R.invoke(app, ["import", "notes", str(notes), "--map", str(m), "--home", str(h)])
    assert r.exit_code == 1 and "MAP_NOT_SIGNED" in r.stderr                       # unsigned map refused
    assert R.invoke(app, ["import", "map", str(notes), "--map", str(m), "--sign"]).exit_code == 0
    r1 = json.loads(R.invoke(app, ["import", "notes", str(notes), "--map", str(m), "--home", str(h), "--json"]).stdout)
    r2 = json.loads(R.invoke(app, ["import", "notes", str(notes), "--map", str(m), "--home", str(h), "--json"]).stdout)
    assert r1["new"] == 2 and r2["new"] == 0 and r2["unchanged"] == 2               # R0-6: rerun creates 0 new records
    (notes / "Projects" / "a.md").write_text("# Alpha\nNow it also uses ruff.")
    r3 = json.loads(R.invoke(app, ["import", "notes", str(notes), "--map", str(m), "--home", str(h), "--json"]).stdout)
    assert r3["updated"] == 1 and r3["new"] == 0
    assert R.invoke(app, ["verify", "--home", str(h)]).exit_code == 0


def test_init_creates_hook_passports(tmp_path):
    h = tmp_path / "h"
    assert R.invoke(app, ["init", "--home", str(h), "--json"]).exit_code == 0
    stored = (h / "vault/secrets/passports.json").read_text()
    assert '"observer"' in stored and '"claude-code-hook"' in stored
