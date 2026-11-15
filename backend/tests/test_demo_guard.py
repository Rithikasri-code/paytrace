"""The demo refuses the development database unless explicitly allowed."""

from __future__ import annotations

import pytest

from scripts.demo import _guard

LOOPBACK = "postgresql+psycopg://paytrace:paytrace@127.0.0.1:55432/"


def test_the_demo_refuses_the_development_database():
    with pytest.raises(SystemExit, match="development database 'paytrace'"):
        _guard(LOOPBACK + "paytrace", allow_remote=False)


def test_the_demo_allows_a_throwaway_loopback_database():
    _guard(LOOPBACK + "paytrace_test", allow_remote=False)
    _guard(LOOPBACK + "paytrace_demo", allow_remote=False)


def test_the_demo_can_be_told_to_use_the_development_database():
    _guard(LOOPBACK + "paytrace", allow_remote=False, allow_dev_database=True)


def test_a_remote_host_is_still_refused_without_the_remote_flag():
    with pytest.raises(SystemExit, match="refusing to run against"):
        _guard(
            "postgresql+psycopg://paytrace:paytrace@db.example.com:5432/paytrace_test",
            allow_remote=False,
        )


def test_both_guards_are_checked():
    with pytest.raises(SystemExit, match="development database 'paytrace'"):
        _guard(
            "postgresql+psycopg://paytrace:paytrace@127.0.0.1:55432/paytrace",
            allow_remote=True,
        )
