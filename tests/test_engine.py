"""Offline tests for the import engine (no Hermes needed): python tests/test_engine.py"""
import logging
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import engine  # noqa: E402


class FakeManager:
    """Stands in for MemoryManager. Logs a provider warning while handling one chosen session, as Hermes does
    when a provider's sync_turn raises (MemoryManager logs and swallows it)."""

    def __init__(self, fail_session=None):
        self.fail_session, self.synced, self.switched = fail_session, [], []

    def on_session_switch(self, session_id, reset=False):
        self.switched.append(session_id)

    def sync_all(self, user, assistant, session_id="", messages=None):
        self.synced.append(session_id)
        if session_id == self.fail_session:
            logging.getLogger("agent.memory_manager").warning("Memory provider 'fake' sync_turn failed: boom")

    def on_session_end(self, messages):
        pass

    def flush_pending(self, timeout):
        return True


def plan_of(*ids):
    turn = engine.Turn("I prefer tea.", "Noted.", [])
    return engine.Plan("fake", [engine.SessionPlan(i, "cli", 0.0, [turn], []) for i in ids])


def test_clean_import_marks_every_session():
    marked = []
    with engine.ProviderWarnings("fake") as w:
        result = engine.run_import(plan_of("a", "b"), FakeManager(), lambda s: marked.append(s.session_id), warnings=w)
    assert marked == ["a", "b"] and not result.stopped_early


def test_provider_warning_stops_before_marking_that_session():
    marked = []
    with engine.ProviderWarnings("fake") as w:
        result = engine.run_import(plan_of("a", "b", "c"), FakeManager(fail_session="b"),
                                   lambda s: marked.append(s.session_id), warnings=w)
    assert marked == ["a"], marked
    assert result.stopped_early and "boom" in result.reason


def test_retry_warnings_are_not_failures():
    marked = []
    with engine.ProviderWarnings("fake") as w:
        logging.getLogger("_hermes_user_memory.fake__source_1").warning(
            "Fake retain failed (attempt 1), will resend it with the next retain: timeout")
        assert not w.records
        engine.run_import(plan_of("a"), FakeManager(), lambda s: marked.append(s.session_id), warnings=w)
    assert marked == ["a"]


def test_unrelated_warnings_are_ignored():
    marked = []
    with engine.ProviderWarnings("fake") as w:
        logging.getLogger("hermes_cli.plugins").warning("some other plugin failed to load")
        assert not w.records
        engine.run_import(plan_of("a"), FakeManager(), lambda s: marked.append(s.session_id), warnings=w)
    assert marked == ["a"]


def test_only_hindsight_append_probe_warning_is_exempt():
    notice = "Hindsight API reports version None. Falling back to per-process document_id"
    logger = logging.getLogger("_hermes_user_memory.hindsight__source_1")

    def _check_api_supports_update_mode_append():
        logger.warning(notice)
        logger.error(notice)
        logger.warning("Another warning from the version probe")
        logging.getLogger("agent.memory_manager").warning(notice)

    with engine.ProviderWarnings("hindsight") as warnings:
        _check_api_supports_update_mode_append()
        logger.warning(notice)  # identical text from a different operation
    assert warnings.records == [notice, "Another warning from the version probe", notice, notice]


class QueuedProvider:
    """A provider with its own write queue (like Hindsight) that reports whether it drained in time."""
    name = "queued"

    def __init__(self, drains):
        self.drains, self.calls = drains, 0

    def _wait_for_retains_drained(self, timeout):
        self.calls += 1
        return self.drains


def test_waits_for_provider_queue_before_marking():
    manager, marked = FakeManager(), []
    manager.providers = [QueuedProvider(drains=True)]
    engine.run_import(plan_of("a", "b"), manager, lambda s: marked.append(s.session_id))
    assert marked == ["a", "b"] and manager.providers[0].calls == 2


def test_drained_sessions_are_confirmed_and_others_are_not():
    manager = FakeManager()
    manager.providers = [QueuedProvider(drains=True)]
    result = engine.run_import(plan_of("a", "b"), manager, lambda s: None)
    assert [s.session_id for s in result.confirmed] == ["a", "b"] and result.unconfirmed == []
    plain = engine.run_import(plan_of("c"), FakeManager(), lambda s: None)  # no drain method: unconfirmed
    assert [s.session_id for s in plain.unconfirmed] == ["c"]


def test_provider_queue_not_drained_is_not_marked():
    manager, marked = FakeManager(), []
    manager.providers = [QueuedProvider(drains=False)]
    result = engine.run_import(plan_of("a", "b"), manager, lambda s: marked.append(s.session_id))
    assert marked == [] and result.stopped_early and "still processing" in result.reason


class Hindsight(QueuedProvider):
    name = "hindsight"
    _retain_async = False

    def __init__(self):
        super().__init__(drains=True)
        self._retain_backlog = ["retry"]
        self._writer_thread = self
        self.running = True

    def is_alive(self):
        return self.running


def test_hindsight_defers_only_the_pending_session_until_shutdown():
    provider = Hindsight()
    manager, marked = FakeManager(), []
    manager.providers = [provider]
    plan = plan_of("a", "b")
    plan.provider = "hindsight"
    result = engine.run_import(plan, manager, marked.append)
    assert not marked and result.stopped_early and manager.synced == ["a"]
    # The writer temporarily empties the backlog before attempting a retry.
    provider._retain_backlog.clear()
    result.finish_retry(manager, 2, marked.append)
    assert not marked
    provider.running = False
    result.finish_retry(manager, 2, marked.append)
    assert marked == result.confirmed == [plan.sessions[0]]
    assert result.stopped_early and result.sessions_done == 1 and "resume" in result.reason


def test_hindsight_cannot_confirm_an_unresolved_or_async_retry():
    provider = Hindsight()
    manager, marked = FakeManager(), []
    manager.providers = [provider]
    plan = plan_of("a")
    plan.provider = "hindsight"
    result = engine.run_import(plan, manager, marked.append)
    provider.running = False
    result.finish_retry(manager, 1, marked.append)
    assert not marked and result.stopped_early
    provider._retain_async = True
    provider._retain_backlog.clear()
    result.finish_retry(manager, 1, marked.append)
    assert not marked and result.stopped_early


def test_session_switch_announces_each_original_session():
    manager = FakeManager()
    engine.run_import(plan_of("past-1", "past-2"), manager, lambda s: None)
    assert manager.switched == ["past-1", "past-2"]


def test_turn_pairing_keeps_final_answer_after_tool_calls():
    messages = [{"role": "user", "content": "Book it"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
                {"role": "tool", "content": "{\"ok\": true}"},
                {"role": "assistant", "content": "Booked."}]
    turns = engine.pair_turns(messages)
    assert [(t.user, t.assistant) for t in turns] == [("Book it", "Booked.")]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
