"""Selectable review of a background child's permission asks, over the real async-delegation lifetime.

Real: tools.async_delegation dispatch/worker/finalize/interrupt_for_session, the approval broker (queue, waiter,
timeout, exact request_id resolution), resolve_approval_callback, CodexAppServerSession's request handler, the plugin's
hook/tool/command handlers. Faked: the Codex process (FakeClient), the plugin host's hook dispatch (a map to the
plugin's own callbacks), ctx.inject_message (a recorder for the coordinator wake) and the human presentation (a recorder
for the card). The real host seams for those, the real tool dispatcher and unload are in test_real_host.py.
"""
import contextvars
import json
import threading
import time
from types import SimpleNamespace

import pytest

import delegation_approval_review as dar
from delegation_approval_review.review import Reviewer
from agent.transports import native_approval as cpa
from core_codex_session_fakes import FakeClient, make_session
from tools import approval, approval_context
from tools import async_delegation as ad

KEY = "agent:main:matrix:group:!room:example.org"
OTHER_KEY = "agent:main:matrix:group:!other:example.org"
ORIGIN = SimpleNamespace(session_id="sess-origin", _delegate_depth=0)


class Rig:
    def __init__(self, monkeypatch):
        self.mode, self.wakes, self.inject_ok = "human", [], True
        self.cards, self.present_ok = [], True
        self.rev = Reviewer(get_mode=lambda: self.mode, inject=self._inject, present=self._present)
        import hermes_cli.lifecycle as lifecycle
        table = {"background_delegation_start": self.rev.on_start, "background_delegation_end": self.rev.on_end}
        monkeypatch.setattr(lifecycle, "invoke_hook", lambda name, **kw: [table[name](**kw)] if name in table else [])

    def _inject(self, text, session_key=None, external=False):
        self.external = external
        self.wakes.append((session_key, text))
        return self.inject_ok

    def _present(self, text, ask, note):
        if self.present_ok:
            self.cards.append((ask.session_key, text))
        return self.present_ok, "" if self.present_ok else "chat refused it"

    def wait(self, predicate, timeout=8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def ask(self, n=1, key=KEY):
        assert self.wait(lambda: len(self.rev._pending(key)) >= n), "no ask reached the broker"
        return self.rev._pending(key)

    def review(self, action, ask, *, agent=ORIGIN, key=KEY, **extra):
        token = approval_context.set_current_session_key(key)
        try:
            args = {"action": action, "request_id": ask.request_id, "generation": ask.generation, **extra}
            return json.loads(self.rev.tool(args, session_id=agent.session_id))
        finally:
            approval_context.reset_current_session_key(token)

    def human(self, verb, text, key=KEY):
        return self.rev.command(verb)(text, session_key=key)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    approval._gateway_queues.clear()
    approval._gateway_notify_cbs.clear()
    ad._reset_for_tests()
    monkeypatch.setattr(approval_context, "_no_user_can_answer", lambda: False)
    monkeypatch.setattr(approval_context, "_is_gateway_approval_context", lambda: True)
    monkeypatch.setattr(approval_context, "_get_approval_timeout", lambda: 30)
    token = approval_context.set_current_session_key(KEY)
    yield
    approval_context.reset_current_session_key(token)
    deadline = time.monotonic() + 3.0
    while ad.active_count() and time.monotonic() < deadline:
        time.sleep(0.02)
    ad._reset_for_tests()
    approval._gateway_queues.clear()
    approval._gateway_notify_cbs.clear()


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


class ParentTurn:
    """The parent turn's notifier on the session key, torn down exactly as run_turn_runner's finally does."""

    def __init__(self, key=KEY):
        self.key, self.notified = key, []
        approval.register_gateway_notify(key, self.notified.append)

    def end(self):
        approval.unregister_gateway_notify(self.key)


def child(client, ready, results, *, command="python3 fetch.py", seen=None):
    """What await_child does for a Codex child: the ask runs on a pool worker holding the subagent placeholder, in a copy of
    the dispatching context, after the parent turn is over."""
    from tools.daemon_pool import DaemonThreadPoolExecutor
    from tools.delegate_tool_child_run import _get_subagent_approval_callback, set_approval_callback

    def run():
        ready.wait(10)
        pool = DaemonThreadPoolExecutor(max_workers=1, initializer=set_approval_callback,
                                        initargs=(_get_subagent_approval_callback(),))

        def ask():
            if seen is not None:
                seen.append(threading.get_ident())
            session = make_session(client, approval_callback=cpa.resolve_approval_callback())
            session.ensure_started()
            session._handle_server_request({"id": "exec-1", "method": "item/commandExecution/requestApproval", "params": {
                "threadId": session._thread_id, "turnId": "turn-live", "command": command, "cwd": "/work",
                "reason": "needs network"}})
        pool.submit(contextvars.copy_context().run, ask).result(timeout=30)
        results.append(list(client.responses))
        return {"status": "completed", "summary": "child done"}
    return run


def dispatch(runner, key=KEY, parent="sess-origin", **kw):
    handle = ad.dispatch_async_delegation(
        goal="fetch the page", context=None, toolsets=None, role="leaf", model="m", session_key=key,
        parent_session_id=parent, runner=runner, max_async_children=3, **kw)
    assert handle["status"] == "dispatched"
    return handle["delegation_id"]


def launch(rig, *, mode="human", command="python3 fetch.py", key=KEY, parent="sess-origin", **kw):
    rig.mode = mode
    turn, client, ready, results = ParentTurn(key), FakeClient(), threading.Event(), []
    delegation_id = dispatch(child(client, ready, results, command=command), key=key, parent=parent, **kw)
    turn.end()  # the parent returned; the child is still working
    ready.set()
    return SimpleNamespace(delegation_id=delegation_id, results=results, turn=turn)


def settled(rig, unit):
    return rig.wait(lambda: bool(unit.results))


# ── HUMAN mode (default) ───────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("verb,wire", [("approve", "accept"), ("deny", "decline")])
def test_human_mode_ask_after_parent_returned_reaches_origin_and_only_the_human_answers(rig, verb, wire):
    unit = launch(rig)
    (ask,) = rig.ask()
    assert [k for k, _ in rig.cards] == [KEY] and rig.wakes == []  # the card is the presentation: no model turn
    assert ask.request_id in rig.cards[0][1] and f"/bg-approve {ask.request_id}" in rig.cards[0][1]
    assert "delegation_review" not in rig.cards[0][1]  # the model is not offered a way to answer
    refused = rig.review("approve", ask)
    assert refused["status"] == "rejected" and refused["reason"] == "human_mode"
    assert rig.rev._pending(KEY) == [ask]  # the refusal changed nothing
    out = rig.human(verb, ask.request_id)
    assert ask.request_id in out
    assert settled(rig, unit) and unit.results == [[("exec-1", {"decision": wire})]]


def test_default_and_unrecognised_mode_is_human(rig):
    rig.mode = " Coordinator "
    assert rig.rev.mode() == "coordinator"
    rig.mode = "yolo"
    assert rig.rev.mode() == "human"
    rig.mode = None
    assert rig.rev.mode() == "human"


# ── COORDINATOR mode ───────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("action,wire", [("approve", "accept"), ("deny", "decline")])
def test_coordinator_mode_wakes_the_coordinator_who_answers_exactly_once(rig, action, wire):
    unit = launch(rig, mode="coordinator")
    (ask,) = rig.ask()
    text = rig.wakes[0][1]
    assert "delegation_review" in text and f"generation={ask.generation}" in text and ask.request_id in text
    out = rig.review(action, ask)
    assert out["status"] == "resolved" and out["choice"] == ("once" if action == "approve" else "deny")
    assert out["still_pending"] == []
    assert settled(rig, unit) and unit.results == [[("exec-1", {"decision": wire})]]
    assert rig.review("approve", ask)["status"] == "not_pending"  # the grant cannot be replayed


def test_referral_does_not_approve_and_the_human_resolves_the_same_request(rig):
    unit = launch(rig, mode="coordinator")
    (ask,) = rig.ask()
    out = rig.review("refer", ask, reason="the user never mentioned network access")
    assert out["status"] == "referred" and out["pending"] is True
    assert "referred this to you" in rig.cards[-1][1] and "never mentioned network" in rig.cards[-1][1]
    assert ask.request_id in rig.cards[-1][1] and len(rig.wakes) == 1  # shown by the host, not relayed by a model
    time.sleep(0.2)
    assert not unit.results and rig.rev._pending(KEY)[0].request_id == ask.request_id  # still blocked, not granted
    assert rig.review("approve", ask)["status"] == "referred"  # the coordinator cannot take it back
    assert rig.human("approve", ask.request_id[:10])
    assert settled(rig, unit) and unit.results == [[("exec-1", {"decision": "accept"})]]


def test_a_mode_switch_to_human_takes_pending_asks_away_from_the_coordinator(rig):
    unit = launch(rig, mode="coordinator")
    (ask,) = rig.ask()
    rig.mode = "human"
    assert rig.review("approve", ask)["reason"] == "human_mode"
    assert not unit.results
    rig.human("deny", ask.request_id)
    assert settled(rig, unit)


# ── identity: self, foreign, stale ─────────────────────────────────────────────────────────────────────────
def test_the_requesting_child_cannot_review_its_own_request(rig):
    """The child's tool call runs in its unit's context (route bound by the start hook): it is never the coordinator,
    whatever session key or conversation it claims."""
    from tools.daemon_pool import DaemonThreadPoolExecutor
    from tools.delegate_tool_child_run import _get_subagent_approval_callback, set_approval_callback
    rig.mode, seen, client = "coordinator", {}, FakeClient()

    def runner():
        pool = DaemonThreadPoolExecutor(max_workers=1, initializer=set_approval_callback,
                                        initargs=(_get_subagent_approval_callback(),))

        def ask():
            session = make_session(client, approval_callback=cpa.resolve_approval_callback())
            session.ensure_started()
            session._handle_server_request({"id": "exec-1", "method": "item/commandExecution/requestApproval", "params": {
                "threadId": session._thread_id, "turnId": "t", "command": "x", "cwd": "/w", "reason": "r"}})
        future = pool.submit(contextvars.copy_context().run, ask)
        (pending,) = rig.ask()
        seen["self"] = json.loads(rig.rev.tool({"action": "approve", "request_id": pending.request_id,
                                                "generation": pending.generation}, session_id=ORIGIN.session_id))
        seen["list"] = json.loads(rig.rev.tool({"action": "list"}, session_id=ORIGIN.session_id))
        rig.human("deny", pending.request_id)
        future.result(timeout=10)
        return {"status": "completed", "summary": "x"}
    dispatch(runner)
    assert rig.wait(lambda: "list" in seen, 15)
    assert seen["self"]["reason"] == "not_coordinator" and seen["list"]["reason"] == "not_coordinator"


def test_a_delegated_depth_caller_is_not_a_coordinator(rig):
    unit = launch(rig, mode="coordinator")
    (ask,) = rig.ask()
    from agent.delegation_context import delegated_child_context
    with delegated_child_context("sess-child"):
        assert rig.review("approve", ask)["reason"] == "not_coordinator"
    assert not unit.results
    rig.review("deny", ask)


def test_foreign_and_stale_reviews_are_rejected_and_change_nothing(rig):
    unit = launch(rig, mode="coordinator")
    (ask,) = rig.ask()
    assert rig.review("approve", ask, key=OTHER_KEY)["status"] == "not_pending"  # another chat
    assert rig.review("approve", ask, agent=SimpleNamespace(session_id="sess-other", _delegate_depth=0))["status"] == "not_pending"
    assert rig.review("approve", ask, agent=SimpleNamespace(session_id="", _delegate_depth=0))["status"] == "not_pending"
    stale = SimpleNamespace(request_id=ask.request_id, generation=ask.generation + 1)
    assert rig.review("approve", stale)["status"] == "stale"
    assert rig.review("approve", SimpleNamespace(request_id="0" * 32, generation=ask.generation))["status"] == "not_pending"
    assert rig.review("approve", SimpleNamespace(request_id="", generation=1))["status"] == "not_pending"
    time.sleep(0.2)
    assert not unit.results and rig.rev._pending(KEY)  # every attempt left the ask blocked
    assert rig.review("deny", ask)["status"] == "resolved"


def test_human_answers_are_scoped_to_their_own_chat_and_never_fall_back_to_the_oldest(rig):
    first = launch(rig)
    (a1,) = rig.ask()
    second = launch(rig, command="curl other")
    a1, a2 = rig.ask(2)
    assert "No pending background request matches" in rig.human("approve", a1.request_id, key=OTHER_KEY)
    assert "No background subagent request is waiting" in rig.human("approve", "", key=OTHER_KEY)
    bare = rig.human("approve", "")
    assert "Name the request" in bare and a1.request_id in bare and a2.request_id in bare
    assert not first.results and not second.results  # a bare reply answered neither
    assert "No pending background request matches" in rig.human("approve", "f" * 12)
    rig.human("approve", a2.request_id)  # the newer one, named: exactly that one
    assert settled(rig, second) and second.results == [[("exec-1", {"decision": "accept"})]]
    time.sleep(0.2)
    assert not first.results
    rig.human("deny", a1.request_id)
    assert settled(rig, first) and first.results == [[("exec-1", {"decision": "decline"})]]


def test_roots_own_ask_goes_to_the_human_never_to_the_plugin(rig):
    """The coordinator's own request rides the turn's stock notifier on the session key; the plugin never sees it."""
    rig.mode = "coordinator"
    turn = ParentTurn()
    turn.notified.clear()
    approval.register_gateway_notify(KEY, lambda data: (turn.notified.append(data),
                                                        approval.resolve_gateway_approval(KEY, "once")))
    try:
        assert cpa.gateway_approval_prompt("root cmd", "root reason") == "once"
        assert len(turn.notified) == 1 and rig.wakes == []
    finally:
        turn.end()


# ── one operation only ─────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("typed", ["session", "always"])
def test_a_typed_wider_scope_on_the_route_still_grants_one_operation(rig, typed):
    unit = launch(rig)
    (ask,) = rig.ask()
    assert approval.resolve_gateway_approval(ask.route, typed, request_id=ask.request_id)  # e.g. the stock text path
    assert settled(rig, unit) and unit.results == [[("exec-1", {"decision": "accept"})]]


# ── lifetime: stop, expiry, finish, delivery failure, unattended ───────────────────────────────────────────
def test_stop_withdraws_the_pending_ask_as_a_denial_and_nothing_can_answer_it_afterwards(rig):
    from tools.interrupt import set_interrupt
    asking = []
    rig.mode, client, ready, results = "coordinator", FakeClient(), threading.Event(), []
    delegation_id = dispatch(child(client, ready, results, seen=asking), interrupt_fn=lambda: [set_interrupt(True, t) for t in asking])
    ready.set()
    (ask,) = rig.ask()
    assert asking and ad.interrupt_for_session(session_key=KEY) == 1
    try:
        assert rig.wait(lambda: bool(results), 10)
    finally:
        for tid in asking:  # the flag is per thread id; a later test's pool thread must not inherit it
            set_interrupt(False, tid)
    assert results == [[("exec-1", {"decision": "decline"})]]
    assert rig.review("approve", ask)["status"] == "not_pending"
    assert "No pending background request matches" in rig.human("approve", ask.request_id)
    assert "No background subagent request is waiting" in rig.human("approve", "")
    assert rig.rev._routes == {} and rig.rev._asks == {}
    assert approval.list_gateway_approvals(ask.route) == []


def test_an_unanswered_ask_expires_as_a_denial_and_is_not_grantable_afterwards(rig, monkeypatch):
    monkeypatch.setattr(approval_context, "_get_approval_timeout", lambda: 1)
    unit = launch(rig, mode="coordinator")
    (ask,) = rig.ask()
    assert rig.wait(lambda: bool(unit.results), 10)
    assert unit.results == [[("exec-1", {"decision": "decline"})]]
    assert rig.review("approve", ask)["status"] in ("not_pending", "already_resolved")
    assert "No pending background request matches" in rig.human("approve", ask.request_id)


def test_finishing_withdraws_the_route(rig):
    unit = launch(rig)
    (ask,) = rig.ask()
    rig.human("approve", ask.request_id)
    assert settled(rig, unit)
    assert rig.wait(lambda: ad.active_count() == 0)
    assert rig.rev._routes == {} and ask.route not in approval._gateway_notify_cbs


@pytest.mark.parametrize("mode", ["human", "coordinator"])
def test_an_undelivered_ask_fails_the_child_closed_instead_of_idling(rig, mode):
    rig.inject_ok = rig.present_ok = False
    unit = launch(rig, mode=mode)
    assert settled(rig, unit)
    assert unit.results == [[("exec-1", {"decision": "decline"})]]
    assert rig.rev._asks == {}


def test_no_route_where_nobody_can_answer(rig, monkeypatch):
    monkeypatch.setattr(approval_context, "_is_gateway_approval_context", lambda: False)
    monkeypatch.setattr(approval_context, "_no_user_can_answer", lambda: True)
    out = []
    dispatch(lambda: (out.append(cpa.resolve_approval_callback()), {"status": "completed", "summary": "x"})[1])
    assert rig.wait(lambda: out)
    assert out == [None] and rig.wakes == [] and rig.rev._routes == {}


# ── registration ───────────────────────────────────────────────────────────────────────────────────────────
def test_register_adds_only_the_two_hooks_one_tool_and_the_two_human_commands(monkeypatch):
    seen = {"hooks": [], "tools": [], "commands": [], "unload": []}
    ctx = SimpleNamespace(
        post_message=lambda text: None, on_unload=lambda cb: seen["unload"].append(cb),
        get_config=lambda key, default=None: default, inject_message=lambda *a, **k: True,
        register_hook=lambda name, fn: seen["hooks"].append(name),
        register_tool=lambda **kw: seen["tools"].append(kw["name"]),
        register_command=lambda name, fn, **kw: seen["commands"].append(name))
    dar.register(ctx)
    assert seen == {"hooks": ["background_delegation_start", "background_delegation_end"],
                    "tools": ["delegation_review"], "commands": ["bg-approve", "bg-deny"], "unload": [seen["unload"][0]]}
    assert len(seen["unload"]) == 1


# ── on the worker stack: send, a parked child, workers of workers ─────────────────────────────────────────────────────
def test_a_coordinator_ask_is_offered_to_the_running_turn_before_it_waits_for_a_new_one(rig):
    launch(rig, mode="coordinator")
    rig.ask()
    assert rig.external is True and rig.wakes


def test_a_human_ask_involves_no_model_at_all(rig):
    launch(rig)
    rig.ask()
    assert not rig.wakes and rig.cards


def dispatch_worker(runner):
    return ad.dispatch_async_delegation_batch(
        goals=["fetch the page"], context=None, toolsets=None, role="leaf", model="m", session_key=KEY,
        parent_session_id=ORIGIN.session_id, runner=runner, max_async_children=3, worker_ids=["w-1"])["delegation_id"]


class _ParkedWorker:
    """A final parked this worker's child: its native work still runs, under the scope of the turn that launched it."""

    def __init__(self, monkeypatch):
        from agent.transports.native_host_scope import capture_host_scope
        from tools import delegate_worker
        self.child, self.delegate_worker = SimpleNamespace(_subagent_id="w-1", _delegate_worker_id="w-1"), delegate_worker
        self.capture, self.scope = capture_host_scope, {}
        monkeypatch.setitem(delegate_worker._parked, "w-1", SimpleNamespace(child=self.child))

    def runner(self):
        from tools.delegate_mail import WorkerLease
        self.scope.update(turn=self.capture(cpa.resolve_approval_callback(), None), lease=WorkerLease(self.child))
        return {"status": "completed", "summary": "final, work still running"}

    def ask(self, results):
        from agent.transports.native_host_scope import ask_as_scope, work_owner
        self.scope["turn"].settled = True
        owner = work_owner(self.scope["turn"], self.scope["lease"])
        thread = threading.Thread(target=lambda: results.append(ask_as_scope(owner, "python3 late.py", "after the final")))
        thread.start()
        return thread

    def close(self):
        del self.delegate_worker._parked["w-1"]
        self.child._delegate_closed = True
        self.delegate_worker.child_closed(self.child)


@pytest.mark.parametrize("action,choice", [("approve", "once"), ("deny", "deny")])
def test_an_ask_after_a_final_is_answered_while_the_worker_stays_parked(rig, monkeypatch, action, choice):
    rig.mode, worker, results = "coordinator", _ParkedWorker(monkeypatch), []
    dispatch_worker(worker.runner)
    assert rig.wait(lambda: not ad.active_count()) and worker.scope
    thread = worker.ask(results)
    (ask,) = rig.ask()
    assert rig.review(action, ask)["status"] == "resolved"
    thread.join(10)
    assert results == [choice]
    worker.close()


def test_the_route_ends_with_the_parked_child_and_a_waiting_ask_ends_closed(rig, monkeypatch):
    rig.mode, worker, results = "coordinator", _ParkedWorker(monkeypatch), []
    dispatch_worker(worker.runner)
    assert rig.wait(lambda: not ad.active_count())
    thread = worker.ask(results)
    rig.ask()
    worker.close()
    thread.join(10)
    assert results == ["unavailable"] and rig.rev._pending(KEY) == [] and not rig.rev._routes


def test_a_workers_own_worker_is_reviewed_by_the_conversation_at_the_top(rig, monkeypatch):
    """The stack lifted the depth rule: the unit's parent is then a worker, which can never review, so the ask is the
    root conversation's. The chat's human answers it either way."""
    from tools import delegate_worker
    monkeypatch.setattr(delegate_worker, "root_session", lambda session: ORIGIN.session_id)
    launch(rig, mode="coordinator", parent="sess-a-worker")
    (ask,) = rig.ask()
    assert rig.review("approve", ask)["status"] == "resolved"
