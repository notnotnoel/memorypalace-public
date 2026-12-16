from palace.keeper.recall import load_for

load_for("claude-code", None, [], 0.0)  # must fail: replies are built from a Passport and a ReadPool, never strings
