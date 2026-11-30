# Delegated Approvals

A Hermes Agent plugin that keeps a **background** `delegate_task` child's permission asks answerable after the parent
turn has returned. The operator chooses who answers them: the human (the default) or the coordinating agent that
dispatched the child.

The plugin ID is `delegated-approvals`. It provides the tool `delegation_review` and the commands `/bg-approve` and
`/bg-deny`. Earlier copies used the ID `delegation-approval-review`; see [Migrating](#migrating-from-delegation-approval-review).

## Why the authority is delegated
A parent turn registers its approval notifier on the session key and drops it when the turn ends. A background child
that outlives the turn then has nobody to ask, so its ask can only time out. This plugin gives each background unit its
own approval route for as long as its work lasts, and puts the ask in front of whoever the operator chose.

The operator, not the child, decides who may answer, and the authority handed over is deliberately narrow:
- **`human` (default):** only the human answers. No model is involved.
- **`coordinator`:** the operator delegates the decision to the agent that dispatched the work. It knows the task the
  user gave it, so it can judge an ask in that context. It can:
  - `approve` exactly one operation;
  - `deny` it;
  - `refer` it to the human.
- **What nobody gains:**
  - The coordinator cannot widen an approval: a wider scope on the route still grants one operation.
  - The coordinator cannot approve an operation it was not shown in full.
  - The coordinator can never review its own asks.
  - A delegated child, at any depth, can never review anything.
  - Nothing is approved automatically.
  - Silence, a timeout, `/stop`, an undeliverable ask or an unloaded plugin all end as a denial.
  - The plugin adds no permissions or grants of its own. The queue, waiter, timeout and exact-`request_id` resolution
    are the host's own approval broker (`tools.approval`).

## Requires the UnderSampled-Kip Hermes fork
This plugin needs host APIs that upstream Hermes Agent does not have yet. Use the fork's `main`:
<https://github.com/UnderSampled-Kip/hermes-agent> (tested at `2b6d65a8f73dce6e71bb0468f4dc0eb2059a30bc`). It provides:
- the `background_delegation_start` / `background_delegation_end` hooks, with `_end` held for a parked child;
- the `approval_context` route variable, honoured by the terminal guard and the native-runtime resolver;
- `register_command(..., busy_safe=True)`, so commands work while a turn is running;
- `PluginContext.present_approval`, the native card for an already-pending request;
- `inject_message(external=True)`;
- `tools.delegate_worker.root_session`;
- the storage interface, used read-only to follow a conversation across context compression.

On a core without these hooks the plugin logs one warning and does nothing.

## Install
```bash
hermes plugins install --enable https://github.com/UnderSampled-Kip/delegated-approvals.git
```
- This is an unpinned install that follows this repository's `main`.
- Add `-p <profile>` for another profile.
- It installs as `plugins/delegated-approvals`, and its configuration uses that ID.

## Configuration (`plugins.entries.delegated-approvals`)
```yaml
plugins:
  enabled: [delegated-approvals]
  entries:
    delegated-approvals:
      allow_gateway_injection: true   # coordinator mode only: lets the plugin reach the originating session's model
      settings:
        mode: human                    # human (default, also for any other value) | coordinator
```

## Usage
### `human` mode
- The host presents the exact pending request in the originating chat (`ctx.present_approval`, bound to the session the
  unit was dispatched from). No model turn is involved.
- Surfaces with native approval prompts (Matrix reactions, buttons) show their own card. It offers only approve-once or
  deny for that request id. Other surfaces get a typed-text card.
- The human answers with `/bg-approve <request id>` or `/bg-deny <request id> [reason]`. These also work while the
  parent turn is still running.
- If the card cannot be delivered, the child is denied at once and nothing stays pending. A failed native send is never
  retried as text.
- In this mode `delegation_review` refuses. `allow_gateway_injection` is not needed.

### `coordinator` mode
- The originating session's model gets the exact request id, its `generation`, and the child's request as one escaped,
  size-bounded data block.
- It answers with `delegation_review(action="approve"|"deny"|"refer", request_id=..., generation=...)`.
  `action="list"` shows the conversation's pending requests.
- A running turn takes the notice as non-user text (`inject_message(external=True)`), so a coordinator in a long turn
  can answer in time. With no running turn, it becomes a turn in the session's durable queue.
- `approve` allows this one operation, and is refused when the operation was too long to show in full.
- `refer` presents the same request to the human through the host, as a native card where supported.
  - It is reported `referred` only once that card was delivered.
  - Otherwise it is reported `refer_failed`; the request stays pending and nothing is granted.
  - The human resolves that exact request.

### In both modes
- **Nested workers:** a worker's own background worker is reviewed by the conversation at the top of that line, by the
  same chat's human or coordinator. A worker never reviews.
- **Asks after a final:** an ask from a parked worker's native background work goes the same way. The route lasts
  until the worker's child closes; a waiter still open then ends as a denial.
- **Who may call the tool** is decided from host-bound data only, never from tool arguments: the bound session key, the
  `session_id` the agent loop passes to the ordinary dispatcher, the unit's approval route, and the delegated-child
  marker. These are rejected without effect:
  - another chat, or another conversation (including the same chat after `/new`);
  - a wrong `generation`;
  - an expired or already-answered request.
- **Compression:** a conversation compressed into a new session keeps its asks. Ownership follows the compression
  lineage through a read-only handle on the profile's store.
- **The coordinator's own asks** never use this route. They go to the human through the turn's normal notifier.
- **Unload, disable or reload** revokes every route this instance owns. Waiters end as denials, later asks are not
  delivered, and nothing can be decided afterwards.
- **Human replies** name the request id, in full or as a unique prefix of at least 8 characters. A bare reply answers
  only when exactly one request is pending; with several, it lists them and answers none.
- The stock `/approve` is untouched.

## Migrating from `delegation-approval-review`
Copies installed under the old ID do not migrate by themselves, and nothing is carried over for you:
- **No automatic update:** `hermes plugins update` and the gateway's auto-update refuse a change of installed name
  ("The updated plugin changed its installed name; reinstall it explicitly"). The old copy keeps running at its last
  commit.
- **Never install alongside:** do not install `delegated-approvals` next to the old copy. Both would load, and both
  would register `delegation_review`, the background-delegation hooks and `/bg-approve` / `/bg-deny`.
- **Settings are deleted:** `hermes plugins remove` deletes the old ID's `plugins.entries` settings, so read them
  first.

Once per profile (add `-p <profile>`), preferably with the gateway stopped. Pending background asks are process-local
and are denied on a restart anyway.
```bash
hermes config get plugins.entries.delegation-approval-review.settings.mode
hermes config get plugins.entries.delegation-approval-review.allow_gateway_injection
hermes plugins remove delegation-approval-review
hermes plugins install --enable https://github.com/UnderSampled-Kip/delegated-approvals.git
hermes config set plugins.entries.delegated-approvals.settings.mode <the mode you read>
hermes config set plugins.entries.delegated-approvals.allow_gateway_injection true   # only if it was set: coordinator mode
```
If you skip the last two commands, the plugin runs in the default `human` mode, without model injection: no
authority is granted that you did not set again.

## Tests
From this checkout, with a Hermes interpreter, a fork core checkout, and a
[codex-runtime](https://github.com/UnderSampled-Kip/codex-runtime) checkout (the tests use its session test doubles):
```bash
HERMES_CORE_WORKTREE=<hermes-agent checkout> HERMES_CODEX_RUNTIME=<codex-runtime checkout> \
  <hermes venv>/bin/python -m pytest -c tests/pytest.ini --rootdir=. tests
```
- Without the variables, both checkouts are expected next to this one, as `../hermes-agent` and `../codex-runtime`.
- `tests/test_real_host.py` runs against a real `PluginManager`, the ordinary tool dispatcher,
  `ctx.post_message` -> an adapter `send` (a capturing adapter), and `manager.unload`.
- There are no live Matrix or Telegram runs, no real Codex process and no live gateway scheduler.

## Limits
- Coordinator mode reaches the model with `ctx.inject_message`, where success means *scheduled*, not delivered or acted
  on. If it never runs, the ask waits out `approvals.timeout` and is denied. Human mode and referrals are
  host-delivered and checked.
- `external=True` joins a running turn only on the gateway keyed path. A TUI- or CLI-hosted session still gets a queued
  turn.
- Child text is escaped and bounded in the model notice and shown as data on the card. That reduces persuasion risk
  without removing it, and it is not a security boundary. No authority comes from child text.
- State is process-local, like background delegation itself: a gateway restart drops pending asks, and they are denied.
