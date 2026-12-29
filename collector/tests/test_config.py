"""Config.from_env: ROUTER_KNOWN_HOSTS turns host key checking on only for a real file."""

from __future__ import annotations

import logging

import pytest

from netmon_collector import config
from netmon_collector.config import Config


@pytest.fixture(autouse=True)
def router(monkeypatch):
    monkeypatch.setenv("ROUTER_HOST", "192.0.2.1")
    monkeypatch.delenv("ROUTER_KNOWN_HOSTS", raising=False)


def test_known_hosts_file_is_passed_through(monkeypatch, tmp_path, caplog):
    kh = tmp_path / "known_hosts"
    kh.write_text("192.0.2.1 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPlaceholderPlaceholderPlaceholderPlace\n")
    monkeypatch.setenv("ROUTER_KNOWN_HOSTS", str(kh))
    with caplog.at_level(logging.WARNING):
        cfg = Config.from_env()
    assert cfg.known_hosts == str(kh)
    assert "not verified" not in caplog.text


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_known_hosts_that_is_not_a_file_turns_checking_off(monkeypatch, tmp_path, caplog, kind):
    kh = tmp_path / "known_hosts"
    if kind == "directory":
        kh.mkdir()  # what Docker leaves behind for a missing bind-mount source
    monkeypatch.setenv("ROUTER_KNOWN_HOSTS", str(kh))
    with caplog.at_level(logging.WARNING):
        cfg = Config.from_env()
    assert cfg.known_hosts is None
    assert "is not a file" in caplog.text and "not verified" in caplog.text


def test_unset_uses_the_default_path(monkeypatch, tmp_path):
    kh = tmp_path / "known_hosts"
    kh.write_text("")
    monkeypatch.setattr(config, "DEFAULT_KNOWN_HOSTS", str(kh))
    assert Config.from_env().known_hosts == str(kh)
    kh.unlink()
    assert Config.from_env().known_hosts is None


def test_empty_turns_checking_off(monkeypatch, tmp_path, caplog):
    kh = tmp_path / "known_hosts"
    kh.write_text("")
    monkeypatch.setattr(config, "DEFAULT_KNOWN_HOSTS", str(kh))
    monkeypatch.setenv("ROUTER_KNOWN_HOSTS", "")
    with caplog.at_level(logging.WARNING):
        assert Config.from_env().known_hosts is None
    assert "not verified" in caplog.text
