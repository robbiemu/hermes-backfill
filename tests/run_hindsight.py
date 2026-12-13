"""Exercise the real Hermes manager and Hindsight writer with no service or LLM.

Run with a Hermes interpreter that has Hindsight's client installed:
    python -I -B tests/run_hindsight.py /path/to/hermes-agent /path/to/hindsight
"""
import argparse
import hashlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
from contextlib import redirect_stdout, redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch


class State(dict):
    set = dict.__setitem__


class Rejected(Exception):
    status = 403


def exercise(home):
    import backfill
    from hermes_state import SessionDB
    from plugins.memory import import_provider_module

    db = SessionDB()
    db.create_session("sample", "matrix")
    db.append_message("sample", "user", "I prefer tea.")
    db.append_message("sample", "assistant", "Noted.")
    db.end_session("sample", "user_exit")
    db.close()
    history = home / "state.db"
    before = hashlib.sha256(history.read_bytes()).digest()

    module = import_provider_module("hindsight")
    parser = argparse.ArgumentParser()
    backfill._setup_cli(parser)
    args = parser.parse_args(["--yes", "--limit", "1"])
    # The version result is cached per endpoint and credential. Isolate each case.
    cases = [
        ("no version", None, [None], 0, 1),
        ("append available", "1.0.0", [None], 0, 1),
        ("permanent failure after fallback", None, [Rejected()], 1, 0),
        ("rejection mentions retrying", "1.0.0", [Rejected("client was retrying")], 1, 0),
        ("retry succeeds at shutdown", "1.0.0", [TimeoutError(), None], 0, 1),
        ("retry still pending", "1.0.0", [TimeoutError(), TimeoutError()], 1, 0),
        ("retry rejected at shutdown", "1.0.0", [TimeoutError(), Rejected("client was retrying")], 1, 0),
    ]
    failed = []
    for label, version, outcomes, expected_rc, expected_saved in cases:
        backfill._CTX = SimpleNamespace(state=State())
        with (patch.dict(module._append_capability_cache, clear=True),
              patch.object(module, "_fetch_hindsight_api_version", return_value=version),
              patch.object(module.HindsightMemoryProvider, "_retain_batch", side_effect=outcomes) as retain,
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            rc = backfill._handle_cli(args)
            calls = retain.call_count
            saved = len(backfill._imported("hindsight"))
            hashes = len(backfill._sent_turns("hindsight"))
            with redirect_stdout(io.StringIO()) as preview:
                preview_rc = backfill._handle_cli(parser.parse_args(["--dry-run"]))
            skipped = "Nothing to import." in preview.getvalue()
            if saved:
                # Repeat the actual command with the same state, checking for duplicate writes.
                repeat_rc = backfill._handle_cli(args)
                assert repeat_rc == 0 and retain.call_count == calls
        passed = (rc, calls, saved, hashes, preview_rc, skipped) == (
            expected_rc, len(outcomes), expected_saved, expected_saved, 0, bool(expected_saved))
        print("PASS" if passed else "FAIL", label,
              f"exit={rc} attempts={calls} sessions={saved} hashes={hashes} skipped={skipped}")
        if not passed:
            failed.append(label)
    assert hashlib.sha256(history.read_bytes()).digest() == before, "history changed"
    print("PASS state.db unchanged")
    if failed:
        raise SystemExit("Failed cases: " + ", ".join(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hermes", type=Path)
    parser.add_argument("hindsight", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        plugins = home / "plugins"
        (plugins / "backfill").mkdir(parents=True)
        for name in ("__init__.py", "engine.py"):
            shutil.copyfile(Path(__file__).resolve().parents[1] / name, plugins / "backfill" / name)
        shutil.copytree(args.hindsight, plugins / "hindsight", ignore=shutil.ignore_patterns(".git", "__pycache__"))
        (home / "config.yaml").write_text("memory:\n  provider: hindsight\n")
        (home / "hindsight").mkdir()
        (home / "hindsight/config.json").write_text(
            '{"mode":"local_external","api_url":"https://example.invalid","retain_async":false}')
        sys.path[:0] = [str(args.hermes.resolve()), str(plugins)]
        env = {"HERMES_HOME": str(home), "HOME": str(home), "HERMES_DISABLE_LAZY_INSTALLS": "1", "UV_OFFLINE": "1"}
        with (patch.dict(os.environ, env, clear=True),
              patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")) as connect):
            exercise(home)
            connect.assert_not_called()


if __name__ == "__main__":
    main()
