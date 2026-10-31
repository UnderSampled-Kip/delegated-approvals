# delegation-approval-review (development plugin, not installed)

Keeps a **background** `delegate_task` child's permission asks (Codex/native-runtime exec, patch and sandbox-permission
asks, and the Hermes terminal guard) answerable after the parent turn returns, and lets the operator choose who answers.
Stock `delegate_task` stays the executor; Advanced Delegation's `model_map` stays the router. No agent_link links, rooms,
profiles, subscriptions, polling or notifier of its own: the queue, waiter, timeout and exact-`request_id` resolution are
the host's `tools.approval` broker.

## Setting (`plugins.entries.delegation-approval-review`)
```yaml
plugins:
  enabled: [delegation-approval-review]
  entries:
    delegation-approval-review:
      allow_gateway_injection: true   # coordinator mode only: reaches the originating session's model
      settings:
        mode: human                    # human (default, also for any other value) | coordinator
```
- `human`: the host presents the exact pending request in the originating chat (`ctx.present_approval`, bound to the session
  the unit was dispatched from; no model turn involved). Surfaces with native approval prompts (Matrix reactions, buttons) show
  their own card offering only approve-once / deny for that request id; others get the typed-text card. The human can also
  answer `/bg-approve <request id>` or `/bg-deny <request id> [reason]`, also while the parent turn is still running
  (`busy_safe` command). If the card cannot be delivered (adapter refusal, failed native send, no live gateway, unknown
  conversation) the child is denied at once and nothing stays pending; a native send is never retried as text. `delegation_review` refuses.
  Needs no `allow_gateway_injection`.
- `coordinator`: the originating session's model gets the exact request id, `generation` and the child's request as one
  escaped, size-bounded data block, and may `delegation_review(action=approve|deny|refer, request_id, generation)`. A running turn
  takes it as non-user text (`inject_message(external=True)`, which is `send(external=True)` past the gateway's own checks), so a
  coordinator in a long turn can answer in time. With no running turn it is a turn in the session's durable FIFO, as before.
  `approve` = this one operation, and is refused when the operation was too long to show in full. `refer` presents the same request
  to the human through the host (native card where supported); it is only reported `referred` once that was delivered (otherwise `refer_failed`, still
  pending, nothing granted). The human resolves that exact request.
- A worker's own background worker is reviewed by the conversation at the top of that line, the same chat's human or coordinator:
  a worker never reviews.
- An ask after a final (a parked worker's native background work) goes the same way: the route lasts until the worker's child
  closes, and a waiter still open then ends fail-closed.
- Who may call the tool is decided from host-bound data only: the bound session key, the `session_id` the agent loop passes to the
  ordinary dispatcher, the unit's approval route and the delegated-child marker. A delegated child (route bound or delegated-child
  context) can never review. Foreign chat / other conversation (incl. the same chat after `/new`) / wrong generation / expired /
  already-answered requests are rejected without effect. Compression rotation is followed through already-open session stores.
- The coordinator's own requests never use this route (they ride the turn's stock notifier to the human).
- Unload / disable / reload (`ctx.on_unload`) revokes every route this instance owns: waiters end fail-closed, later asks are not
  delivered, nothing can be decided afterwards.
- Human replies name the request id (full or unique >=8-char prefix). A bare reply answers only when exactly one is pending;
  with several it lists them and answers none. Stock `/approve` (FIFO on the session key) is untouched.

## Needs from core (the worker stack: lands together with it)
`background_delegation_start/_end` hooks, with `_end` held for a parked child, + the `approval_context` route variable honoured by
the terminal guard and the native-runtime resolver; `register_command(..., busy_safe=True)` (mid-turn plugin command dispatch);
the route's human-wait accounted to the session key; `PluginContext.present_approval` (native card for an already-pending request);
`inject_message(external=True)` and `tools.delegate_worker.root_session`. On a core without the hooks the plugin logs one warning
and does nothing.

## Run tests
```
cd delegation-approval-review
HERMES_CORE_WORKTREE=<core clone> HERMES_CODEX_RUNTIME=<codex-runtime clone> \
  <hermes .venv>/bin/python -m pytest -c tests/pytest.ini tests
```

## Limits
- Coordinator mode reaches the model with `ctx.inject_message`: success means *scheduled*, not delivered or acted on. If it never
  runs the ask waits out `approvals.timeout` and is denied. (Human mode and referrals are host-delivered and checked.)
- `external=True` joins a running turn only on the gateway keyed path. A TUI- or CLI-hosted session still gets a queued turn.
- Child text is escaped and bounded in the model notice and shown as data on the card; that reduces, not removes, persuasion
  risk. No authority comes from it. It is not a security boundary.
- Process-local, like background delegation itself: a gateway restart drops pending asks (they are denied).
- Run against a real `PluginManager`, the ordinary tool dispatcher, `ctx.post_message` -> adapter `send` (a capturing adapter), and
  `manager.unload` (tests/test_real_host.py). No live Matrix/Telegram, no real Codex process, no live gateway scheduler.
