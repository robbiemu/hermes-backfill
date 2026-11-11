"""Test fixture: a compressed long session, an explicit /branch, and tool calls, in Hermes's own storage shapes.

Shapes follow Hermes's tests (tests/hermes_state/test_hermes_state.py, TestGetMessagesAncestors):
- compression: the parent ends with end_reason 'compression'; the child (parent_session_id set) starts with a
  summary message and a clone of the parent's last turn (same timestamp and text), then new turns;
- /branch: a child with model_config {"_branched_from": parent} that owns a copy of the parent's transcript.

Six distinct user turns exist. Two more are copies (the rotation's tail clone, the branch's copied turn), so a
correct import sends 6 turns. Run with HERMES_HOME pointing at a throwaway home.
"""
import json
import sqlite3
import time

from agent.context_compressor import SUMMARY_PREFIX
import os as _os
if not _os.environ.get("HERMES_HOME") or _os.path.realpath(_os.environ["HERMES_HOME"]) == _os.path.realpath(_os.path.expanduser("~/.hermes")):
    raise SystemExit("Refusing: this writes FAKE sessions. Set HERMES_HOME to a throwaway folder, never your real ~/.hermes.")
from hermes_state import SessionDB

DAY = 86400
T0 = time.time() - 50 * DAY
db = SessionDB()


def turn(sid, user, reply, ts, tool=None):
    db.append_message(sid, "user", user, timestamp=ts)
    if tool:  # a real tool round trip: assistant tool call, tool result, then the visible answer
        call = {"id": "call_1", "type": "function", "function": {"name": "todo", "arguments": json.dumps(tool)}}
        db.append_message(sid, "assistant", "", tool_calls=[call], timestamp=ts + 1)
        db.append_message(sid, "tool", json.dumps({"ok": True}), tool_name="todo", tool_call_id="call_1",
                          timestamp=ts + 2)
    db.append_message(sid, "assistant", reply, timestamp=ts + 3)


# root of the compressed conversation
db.create_session("trip-root", source="cli")
turn("trip-root", "I prefer window seats on planes.", "Window seats, noted.", T0)
turn("trip-root", "Add a todo to book the Lisbon flights.", "Added a todo to book the flights.", T0 + 60,
     tool={"todos": [{"content": "Book Lisbon flights", "status": "pending"}]})
turn("trip-root", "I always travel with only carry-on luggage.", "Carry-on only, got it.", T0 + 120)
db.end_session("trip-root", "compression")

# first continuation: summary, the cloned tail turn, then a new turn
db.create_session("trip-c1", source="cli", parent_session_id="trip-root")
db.append_message("trip-c1", "user", SUMMARY_PREFIX + "\nThe user is planning a Lisbon trip.",
                  _compressed_summary=True, timestamp=T0 + 130)
turn("trip-c1", "I always travel with only carry-on luggage.", "Carry-on only, got it.", T0 + 120)  # clone
turn("trip-c1", "I am allergic to peanuts, remember that for restaurants.", "No peanuts, noted.", T0 + 200)
db.end_session("trip-c1", "compression")

# second continuation
db.create_session("trip-c2", source="cli", parent_session_id="trip-c1")
db.append_message("trip-c2", "user", SUMMARY_PREFIX + "\nLisbon trip, carry-on only, peanut allergy.",
                  _compressed_summary=True, timestamp=T0 + 300)
turn("trip-c2", "We decided to stay in Alfama.", "Alfama it is.", T0 + 360)

# an explicit /branch of the root: a copy of the first turn, then its own turn
db.create_session("fork-1", source="cli", parent_session_id="trip-root",
                  model_config={"_branched_from": "trip-root"})
turn("fork-1", "I prefer window seats on planes.", "Window seats, noted.", T0)  # copied
turn("fork-1", "For short flights I prefer aisle seats.", "Aisle seats for short flights.", T0 + 400)

# fixture only: back-date started_at so the sessions are older than any live session
con = sqlite3.connect(db.db_path)
for n, sid in enumerate(["trip-root", "trip-c1", "trip-c2", "fork-1"]):
    con.execute("UPDATE sessions SET started_at = ? WHERE id = ?", (T0 + n * 100, sid))
con.commit()
print("seeded compressed chain trip-root -> trip-c1 -> trip-c2, branch fork-1")
