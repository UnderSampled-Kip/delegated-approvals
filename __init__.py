"""``delegation-approval-review``: selectable review of background delegate_task children's permission asks."""
from __future__ import annotations

import logging

from .review import Reviewer

logger = logging.getLogger(__name__)

SCHEMA = {
    "name": "delegation_review",
    "description": (
        "Review a background subagent's pending permission request (only when the operator enabled coordinator review; "
        "otherwise the user answers and this refuses). action='approve' allows that ONE operation; 'deny' refuses it; "
        "'refer' shows it to the user, who answers. Pass the request_id and generation shown in the notice. 'list' shows "
        "this conversation's pending requests. You cannot review a request you made yourself."),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["approve", "deny", "refer", "list"]},
        "request_id": {"type": "string"}, "generation": {"type": "integer"},
        "reason": {"type": "string", "description": "Optional note: the denial reason, or why you refer it."}},
        "required": ["action"]},
}


def register(ctx) -> None:
    from hermes_cli.plugins import VALID_HOOKS
    if "background_delegation_start" not in VALID_HOOKS:
        logger.warning("delegation-approval-review: this Hermes core has no background_delegation_start/_end hooks "
                       "(see README.md); the plugin does nothing.")
        return

    def present(text: str, session_key: str) -> tuple[bool, str]:
        """Post *text* to the chat the unit was dispatched from. The session is the one captured when the unit was
        dispatched (not whatever the calling thread happens to carry), and the host refuses anything it cannot route."""
        from gateway.session_context import scoped_session_key
        with scoped_session_key(session_key):
            handle = ctx.post_message(text)
        detail = str(handle.result.get("detail") or "")
        return handle.ok, f"{handle.error}{': ' + detail if detail else ''}" if not handle.ok else ""

    reviewer = Reviewer(get_mode=lambda: ctx.get_config("mode", "human"), inject=ctx.inject_message, present=present)
    ctx.on_unload(reviewer.shutdown)
    ctx.register_hook("background_delegation_start", reviewer.on_start)
    ctx.register_hook("background_delegation_end", reviewer.on_end)
    ctx.register_tool(name="delegation_review", toolset="delegation_review", schema=SCHEMA,
                      handler=lambda args, **kw: reviewer.tool(args, **kw), description=SCHEMA["description"], emoji="🧭")
    # busy_safe: the human must be able to answer while the parent turn is still running (a stuck wait is an unanswerable one).
    ctx.register_command("bg-approve", reviewer.command("approve"), description="Allow a background subagent's request once",
                         args_hint="<request id>", busy_safe=True)
    ctx.register_command("bg-deny", reviewer.command("deny"), description="Deny a background subagent's request",
                         args_hint="<request id> [reason]", busy_safe=True)
