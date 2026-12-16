from palace.keeper import evals
from palace.keeper.router import Router
from tests.conftest import Fake

CASES = [{"note": "I installed the print server on the laptop. I enabled the sync service. Lunch was nice.", "facts": ["I installed the print server", "I enabled the sync service"]},
         {"note": "We agreed on tiered pricing for bulk orders. Pricing starts next month.", "facts": ["We agreed on a tiered pricing structure for bulk orders", "The new pricing starts next month"]}]


def test_precision_scoring_and_gate():
    r = evals.clerk_precision(Router(Fake()), CASES)
    assert r["facts"] >= 4 and 0.5 <= r["precision"] <= 1.0
    assert evals.supported("The sync service is enabled", ["I enabled the sync service"]) and not evals.supported("Lunch was nice", ["I enabled the sync service"])


def test_bad_model_output_parks_not_crashes():
    class Junk(Fake):
        def chat(self, *a, **k):
            return "not json at all"
    r = evals.clerk_precision(Router(Junk()), CASES)
    assert r["parked"] == 2 and r["precision"] == 0.0
