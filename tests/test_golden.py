import json

from palace.core.scope import PRIVATE, Passport
from palace.keeper import golden
from tests.conftest import mk


def test_golden_report_shows_clearance_loss(P, local, tmp_path):
    P.retain(mk("s"), "The router lives in keeper router py.", room="R", source_id="notes/router.md")
    P.retain(local, "My salary negotiation plan for spring.", room="R", source_id="notes/salary.md")
    f = tmp_path / "g.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in [
        {"query": "router", "relevant": ["notes/router.md"], "split": "dev"},
        {"query": "salary negotiation", "relevant": ["notes/salary.md"], "split": "held"}]))
    r = golden.report(P, f, mk("open"))
    assert r["dev"]["open_recall@10"] == 1.0 and r["held"]["open_recall@10"] == 0.0 and r["held"]["full_recall@10"] == 1.0
    assert r["all"]["clearance_loss_pts"] == 50.0
    _ = (PRIVATE, Passport)
