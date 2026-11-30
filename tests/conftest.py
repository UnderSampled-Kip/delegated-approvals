"""Load this checkout as ``delegation_approval_review`` and run it against the core worktree that carries the hooks.

Run with the Hermes interpreter, from this directory:
``HERMES_CORE_WORKTREE=<core> <hermes-venv>/bin/python -m pytest -p no:cacheprovider tests``.
"""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE = Path(os.environ.get("HERMES_CORE_WORKTREE", ROOT.parent / "hermes-agent"))
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))


def _load_package():
    if "delegation_approval_review" in sys.modules:
        return
    spec = importlib.util.spec_from_file_location(
        "delegation_approval_review", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["delegation_approval_review"] = module
    spec.loader.exec_module(module)


_load_package()


def _load_codex_fakes():
    """The Codex plugin's session test doubles (FakeClient, make_session), loaded by path: ``tests`` here is this plugin's."""
    name = "core_codex_session_fakes"
    if name not in sys.modules:
        tests = Path(os.environ.get("HERMES_CODEX_RUNTIME", CORE.parent / "codex-runtime")) / "tests"
        sys.path.insert(0, str(tests))
        spec = importlib.util.spec_from_file_location(name, tests / "test_codex_app_server_session.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)


_load_codex_fakes()


@pytest.fixture(autouse=True)
def _isolated_hermes_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
