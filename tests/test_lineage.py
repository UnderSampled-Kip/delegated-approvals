"""Ownership across a context compression: the coordinator that delegated keeps its asks when its conversation is
compressed into a new session, through the core's storage interface (a read-only handle on this profile's store), and
an unrelated conversation never gains them."""
import pytest

from delegation_approval_review import review

PARENT, TIP, OTHER = "20261127_010000_aaaaaa", "20261127_020000_bbbbbb", "20261127_030000_cccccc"


@pytest.fixture
def lineage(tmp_path, monkeypatch):
    """A profile store with PARENT compressed into TIP, and an unrelated OTHER, seeded through the storage interface."""
    from persistence.conversation.messages import NewMessage
    from persistence.conversation.sessions import NewSession
    from persistence_assembly import open_persistence, profile_scope

    def session(store, sid, text, **fields):
        store.sessions.create(NewSession(session_id=sid, source="matrix", **fields))
        store.messages.append(sid, NewMessage.from_live({"role": "user", "content": text}))

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    with open_persistence(profile_scope(home=tmp_path)) as store:
        session(store, PARENT, "old turn")
        store.sessions.end(PARENT, "compression")
        session(store, TIP, "live turn", parent_session_id=PARENT)
        session(store, OTHER, "another conversation")
        assert store.lineage.resolve_resume_target(PARENT) == TIP, "fixture must produce a live tip"


def _ask(owner: str) -> review._Ask:
    return review._Ask(request_id="0123abcd", route="route", delegation_id="d1", session_key="agent:main:matrix:dm",
                       generation=1, mode="coordinator", command="python3 fetch.py", description="", goal="",
                       parent_session_id=owner)


def test_the_lineage_tip_is_read_through_the_storage_interface(lineage):
    assert review._lineage_tip(PARENT) == TIP
    assert review._lineage_tip(OTHER) == OTHER


def test_a_compressed_coordinator_still_owns_its_ask(lineage):
    assert review.Reviewer._owns(_ask(PARENT), TIP)
    assert review.Reviewer._owns(_ask(PARENT), PARENT)


def test_an_unrelated_conversation_never_owns_the_ask(lineage):
    assert not review.Reviewer._owns(_ask(PARENT), OTHER)
    assert not review.Reviewer._owns(_ask(OTHER), TIP)
    assert not review.Reviewer._owns(_ask(""), TIP)
