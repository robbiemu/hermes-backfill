"""Test fixture: write fake past chat sessions into the sandbox state.db.

Uses Hermes's own SessionDB API. started_at is back-dated with one SQL UPDATE (fixture only) so
--since/--until can be tested. Run with HERMES_HOME pointing at the sandbox.
"""
import sqlite3
import time
import os as _os
if not _os.environ.get("HERMES_HOME") or _os.path.realpath(_os.environ["HERMES_HOME"]) == _os.path.realpath(_os.path.expanduser("~/.hermes")):
    raise SystemExit("Refusing: this writes FAKE sessions. Set HERMES_HOME to a throwaway folder, never your real ~/.hermes.")
from hermes_state import SessionDB

DAY = 86400
NOW = time.time()

SESSIONS = [
    # (id, source, days_ago, [(user, assistant), ...])
    ("past-001", "cli", 120, [
        ("Hi! I use Neovim for all my coding, please give examples for it.", "Got it, Neovim examples from now on."),
        ("My favorite language is Rust.", "Rust it is."),
    ]),
    ("past-002", "telegram", 95, [
        ("I always take the train to work, so plan commute times around trains.", "Noted, I'll plan around train times."),
        ("I prefer metric units in every answer.", "Metric units from now on."),
    ]),
    ("past-003", "cli", 70, [
        ("For the Atlas project we decided to use PostgreSQL instead of MySQL.", "Understood: Atlas uses PostgreSQL."),
        ("The project uses Docker Compose for local development.", "Docker Compose for local dev, noted."),
    ]),
    ("past-004", "telegram", 45, [
        ("Я предпочитаю короткие ответы без лишних деталей.", "Хорошо, буду отвечать коротко."),
        ("Мы решили выпускать релизы каждую пятницу.", "Понял: релизы по пятницам."),
    ]),
    ("past-005", "cli", 30, [
        ("我喜欢用Python写数据分析脚本。", "好的，数据分析脚本用Python。"),
        ("I never drink coffee after 2pm, remind me to switch to tea.", "I'll suggest tea after 2pm."),
    ]),
    ("past-006", "cli", 12, [
        ("What's the weather like?", "I can't check the weather without a tool."),  # nothing to extract
        ("I usually wake up at 6am and plan my day before 7.", "Morning planning before 7, got it."),
    ]),
    # A cron run: Backfill must skip it by default.
    ("cron-001", "cron", 20, [
        ("I prefer cron jobs to be silent.", "Cron output: nightly backup done."),
    ]),
]


def main() -> None:
    db = SessionDB()
    for sid, source, days_ago, turns in SESSIONS:
        db.create_session(sid, source)
        for user, assistant in turns:
            db.append_message(sid, "user", user)
            db.append_message(sid, "assistant", assistant)
            db.end_session(sid, "user_exit")
    path = db.db_path
    db.close()
    # fixture only: back-date the sessions so --since/--until can be tested
    con = sqlite3.connect(str(path))
    for sid, _, days_ago, _ in SESSIONS:
        con.execute("UPDATE sessions SET started_at=?, ended_at=? WHERE id=?",
                    (NOW - days_ago * DAY, NOW - days_ago * DAY + 600, sid))
    con.commit()
    con.close()
    print(f"seeded {len(SESSIONS)} sessions into {path}")


if __name__ == "__main__":
    main()
