# MemoryPalace vault spec, schema 1

A vault is a folder. Files are the truth; indexes are disposable. Any language can read it with this page alone.

```
manifest.json                 {"schema": 1, ...}
events/YYYY-MM.jsonl          one JSON object per line, ordered by "seq" (global, gap-free, from 1). METADATA ONLY.
events/bulk/<import>.jsonl    same format, bulk imports
bodies/<ulid>                 UTF-8 text of a "retain" event (immutable)
records/<type>/<ulid>.md      front matter + body (immutable). Front matter lines are `key: <json value>`; body follows the second `---`
attention/YYYY-MM.jsonl       {"t": unix, "id": ulid, "w": weight} or {"t":..,"id":..,"r":1}  (no content)
attention/snapshot-YYYY-MM.json   {id: [half_life_days, t_ref_unix]}
sessions/raw/<sid>.jsonl.zst  scrubbed session events (zstd frames, concatenated); sessions/raw/<sid>.meta.json
forget.ledger                 `<hmac>\t<date>` lines. A forgotten id never reappears. Never deleted.
imports/ledger.jsonl          {"source","ulid","hash"} | {"source","suppressed":true}
charters/<wing>/<room>.md     room charter (front matter: room, scope)
```

## Event line
`seq, schema, ulid, type, recorded, scope{flags[],rooms[]}, room, author, idem, body_hash, ...type fields`.
Readers must keep and skip unknown event types (minor versions), and fail only on a malformed line.

| type | effect |
|---|---|
| retain | creates item `ulid` (kind = `rtype`, default `event`) with text from `bodies/<ulid>`; `meta` may hold `basis` and `key` |
| record_written | creates item `ulid` (kind = `rtype`) from `records/<rtype>/<ulid>.md`; `sources` lists input ids |
| status_changed | sets `status` of `target` (merges `meta`) |
| moved | files `target` in another `room`; its scope stays |
| scope_added | adds restrictions to `target` (`add`) |
| declassified | replaces scope of `target` with `new_scope`; item is frozen |
| outcome | `targets[]`, `result` used/helped/rejected/wrong |
| forgotten | removes `targets[]` |
| observed_batch | a session batch was spooled (`session`, `n`) |

## Scope
`flags` ⊆ {local_only, private, work, sealed}. **Open tier** = no flags. `rooms` = rooms a reader must hold. Restrictions only ever add up; removal is a `declassified` event.

## Attention
A = 2^(-(now - t_ref)/h). Use with weight w: A1 = A0 + w(1-A0); h = min(730, h(1 + w(1-A0))); t_ref = now - h·log2(1/A1). Rejection: h = max(1, 0.7h).
