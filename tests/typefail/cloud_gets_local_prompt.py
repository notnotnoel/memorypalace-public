from palace.core.scope import Restrictions
from palace.keeper.router import HybridRouter
from palace.keeper.typed import build_local

r = HybridRouter(None, None)
p = build_local("sys", "secret", Restrictions(flags=frozenset({"private"})))
r.cloud_only(p)  # must fail: Prompt[LocalOnly] cannot be passed where Prompt[CloudOk] is required (and cloud_only takes only CloudOk)
