from palace.core.scope import Clearance, Passport

p = Passport(agent="a")
p.read = Clearance(level="restricted", flags=frozenset({"private"}))  # must fail: passports are frozen
