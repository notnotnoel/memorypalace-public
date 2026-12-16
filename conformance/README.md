# palace-conformance
Black-box suite: boots (or is pointed at) a Palace daemon and checks retain/recall/brief/open, budgets, leak tests L2/L3/L10/L11/L13/L14,
forget -> rebuild -> restore, the A2A bus (clearance, hop limit, topics), the open-tier-only tunnel, and that the vault is readable by the
spec-only reader (`contracts/vault/reader.py`, standard library only). Run: `uv run pytest conformance`.
