"""Generate the Python and TypeScript SDKs from contracts/openapi.json (R3-03). Run: uv run python scripts/gen_sdk.py"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = json.loads((ROOT / "contracts" / "openapi.json").read_text())
ops = []
for path, methods in spec["paths"].items():
    for m, o in methods.items():
        if not o.get("operationId") or path.startswith("/a2a") or path.startswith("/.well-known"):
            continue
        body = None
        rb = o.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
        if "$ref" in rb:
            body = spec["components"]["schemas"][rb["$ref"].split("/")[-1]]
        ops.append((o["operationId"].replace("-", "_"), m.upper(), path, body))

PY = ['"""MemoryPalace Python SDK. Generated from contracts/openapi.json: do not edit by hand."""', "from typing import Any", "", "import httpx", "", "",
      "class PalaceError(Exception):", "    def __init__(self, status: int, body: Any):", "        super().__init__(f\"{status}: {body}\")", "        self.status, self.body = status, body", "", "",
      "class Palace:", "    def __init__(self, base_url: str = \"http://127.0.0.1:7710\", token: str = \"\", transport: httpx.BaseTransport | None = None, timeout: float = 30.0):",
      "        self._c = httpx.Client(base_url=base_url, headers={\"Authorization\": f\"Bearer {token}\"}, transport=transport, timeout=timeout)", "",
      "    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:",
      "        r = self._c.request(method, path, json=body)", "        if r.status_code >= 400:", "            raise PalaceError(r.status_code, r.json() if r.headers.get('content-type', '').startswith('application/json') else r.text)",
      "        return r.json()", ""]
TS = ["// MemoryPalace TypeScript SDK. Generated from contracts/openapi.json: do not edit by hand.", "export class PalaceError extends Error {",
      "  status: number; body: unknown;", "  constructor(status: number, body: unknown) { super(`${status}: ${JSON.stringify(body)}`); this.status = status; this.body = body; }", "}", "",
      "export class Palace {", "  baseUrl: string; token: string;", "  constructor(baseUrl = 'http://127.0.0.1:7710', token = '') { this.baseUrl = baseUrl; this.token = token; }",
      "  private async call(method: string, path: string, body?: unknown): Promise<any> {",
      "    const r = await fetch(this.baseUrl + path, { method, headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${this.token}` }, body: body === undefined ? undefined : JSON.stringify(body) });",
      "    const t = await r.text(); let j: unknown = t; try { j = JSON.parse(t); } catch {}", "    if (!r.ok) throw new PalaceError(r.status, j);", "    return j;", "  }"]
for name, m, path, body in ops:
    props = list((body or {}).get("properties", {}))
    req = set((body or {}).get("required", []))
    if body is not None:
        sig = ", ".join([f"{p}: Any" for p in props if p in req] + [f"{p}: Any = None" for p in props if p not in req])
        PY += [f"    def {name}(self, {sig}) -> Any:", f"        \"\"\"{m} {path}\"\"\"", "        body = {k: v for k, v in {" + ", ".join(f"{p!r}: {p}" for p in props) + "}.items() if v is not None}",
               f"        return self._call({m!r}, {path!r}, body)", ""]
        TS += [f"  {name}(args: {{ " + "; ".join(f"{p}{'' if p in req else '?'}: any" for p in props) + f" }}): Promise<any> {{ return this.call('{m}', '{path}', args); }}"]
    else:
        PY += [f"    def {name}(self) -> Any:", f"        \"\"\"{m} {path}\"\"\"", f"        return self._call({m!r}, {path!r})", ""]
        TS += [f"  {name}(): Promise<any> {{ return this.call('{m}', '{path}'); }}"]
TS += ["}", ""]
(ROOT / "sdk" / "python" / "palace_sdk").mkdir(parents=True, exist_ok=True)
(ROOT / "sdk" / "python" / "palace_sdk" / "__init__.py").write_text("\n".join(PY) + "\n")
(ROOT / "sdk" / "python" / "pyproject.toml").write_text('[project]\nname = "palace-sdk"\nversion = "1.0.0"\ndependencies = ["httpx"]\nrequires-python = ">=3.10"\n\n[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n')
(ROOT / "sdk" / "typescript").mkdir(parents=True, exist_ok=True)
(ROOT / "sdk" / "typescript" / "palace.ts").write_text("\n".join(TS))
(ROOT / "sdk" / "typescript" / "package.json").write_text(json.dumps({"name": "@palace/sdk", "version": "1.0.0", "type": "module", "main": "palace.ts"}, indent=2))
print(f"generated {len(ops)} operations")
