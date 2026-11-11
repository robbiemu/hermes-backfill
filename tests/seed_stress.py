"""Stress fixture: N sessions (default 600) of realistic shape, through Hermes's SessionDB API.

Each session has 4-12 turns; every third turn makes a tool call; one session in ten is a conversation that
Hermes compressed into three segments (each continuation starts with a summary and a copy of the last turn).
Every session states one preference Holographic can extract. Usage: python seed_stress.py [N]
"""
import json
import random
import sqlite3
import sys
import time

from agent.context_compressor import SUMMARY_PREFIX
import os as _os
if not _os.environ.get("HERMES_HOME") or _os.path.realpath(_os.environ["HERMES_HOME"]) == _os.path.realpath(_os.path.expanduser("~/.hermes")):
    raise SystemExit("Refusing: this writes FAKE sessions. Set HERMES_HOME to a throwaway folder, never your real ~/.hermes.")
from hermes_state import SessionDB

N = int(sys.argv[1]) if len(sys.argv) > 1 else 600
rng = random.Random(42)
db = SessionDB()
start = time.time() - 400 * 86400
FILLER = ("Can you explain how {x} works?", "Summarise the trade-offs of {x}.", "Write a short example using {x}.")
TOPICS = ["SQLite indexes", "Rust lifetimes", "HTTP caching", "Git rebase", "Docker volumes", "Python asyncio"]


def turn(sid, n, ts, prefer=None):
    user = prefer or rng.choice(FILLER).format(x=rng.choice(TOPICS)) + f" (#{n})"
    db.append_message(sid, "user", user, timestamp=ts)
    if n % 3 == 0:
        call = {"id": f"c{n}", "type": "function", "function": {"name": "todo", "arguments": '{"todos": []}'}}
        db.append_message(sid, "assistant", "", tool_calls=[call], timestamp=ts + 1)
        db.append_message(sid, "tool", json.dumps({"ok": True, "items": list(range(20))}), tool_name="todo",
                          tool_call_id=f"c{n}", timestamp=ts + 2)
    db.append_message(sid, "assistant", "Here is a detailed answer. " * rng.randint(5, 40), timestamp=ts + 3)
    return user


ids = []
for i in range(N):
    sid, ts = f"stress-{i:04d}", start + i * 3600
    db.create_session(sid, source=rng.choice(["cli", "telegram", "discord"]))
    ids.append((sid, ts))
    turns = rng.randint(4, 12)
    last = None
    for n in range(turns):
        last = turn(sid, n, ts + n * 60, prefer=f"I prefer option {i} for setting {i}." if n == 1 else None)
    if i % 10 == 0:  # compressed into two more segments
        parent = sid
        for seg in (1, 2):
            child = f"{sid}-c{seg}"
            db.end_session(parent, "compression")
            db.create_session(child, source="cli", parent_session_id=parent)
            ids.append((child, ts + seg * 1000))
            db.append_message(child, "user", SUMMARY_PREFIX + "\nSummary.", _compressed_summary=True,
                              timestamp=ts + seg * 1000)
            db.append_message(child, "user", last, timestamp=ts + seg * 1000 + 1)  # copied tail turn
            db.append_message(child, "assistant", "Here is a detailed answer.", timestamp=ts + seg * 1000 + 2)
            for n in range(3):
                last = turn(child, 100 + seg * 10 + n, ts + seg * 1000 + 10 + n * 60)
            parent = child

con = sqlite3.connect(db.db_path)
con.executemany("UPDATE sessions SET started_at = ? WHERE id = ?", [(ts, sid) for sid, ts in ids])
con.commit()
print(f"seeded {N} conversations ({len(ids)} sessions)")
