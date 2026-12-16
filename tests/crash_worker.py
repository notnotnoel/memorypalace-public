import sys

from palace.core.scope import Backing, Passport
from palace.keeper.service import Palace

P = Palace(sys.argv[1], embed=False)
p = Passport(agent="w", backing=Backing.CLOUD, rooms=frozenset({"*"}))
i = 0
while True:
    a = P.retain(p, f"crash test record {i} " + "x" * 200, room="R")
    print(a["event_id"], flush=True)  # printed only after the durable ack
    i += 1
