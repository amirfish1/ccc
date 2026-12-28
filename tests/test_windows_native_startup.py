"""GH-235: native Windows startup and Antigravity, exercised without Windows."""

import ctypes
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
from unittest import mock

import pytest

import control_plane
import server
from ccc_server import bg_helper, conv_reader, engines, fleet_jobs, gemini, memory_release

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def no_unix_sockets(monkeypatch):
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)


def test_memory_release_survives_windows_cdll(monkeypatch):
    monkeypatch.setattr(memory_release, "_libc_loaded", False)
    monkeypatch.setattr(memory_release, "_libc", None)
    with mock.patch.object(ctypes, "CDLL", side_effect=TypeError("argument of type 'NoneType'")):
        assert memory_release.release_freed_memory() is False
        assert memory_release.cap_allocator_arenas() is False


def test_helpers_are_not_spawned_without_unix_sockets(no_unix_sockets, monkeypatch):
    for name in ("CCC_BG_HELPER", "CCC_LIVE_HELPER", "CCC_CONV_READER",
                 "CCC_BG_HELPER_CHILD", "CCC_CONV_READER_CHILD"):
        monkeypatch.delenv(name, raising=False)
    with mock.patch.object(threading, "Thread") as thread, \
         mock.patch.object(subprocess, "Popen") as popen:
        assert bg_helper.start() is None
        assert conv_reader.start(8090) is None
    thread.assert_not_called()
    popen.assert_not_called()
    assert not bg_helper.live_enabled()
    assert bg_helper.status()["enabled"] is False


def test_worker_request_reports_missing_unix_sockets(no_unix_sockets, tmp_path):
    token = tmp_path / "worker.token"
    token.write_text("test-token")
    client = control_plane.ControlPlaneClient(path=tmp_path / "w.sock", token_file=token)
    reply = client.request("health")
    # available False and not ambiguous is what sends engine calls in-process.
    assert reply["ok"] is False and reply["available"] is False
    assert not reply.get("ambiguous")
    assert "Unix sockets" in reply["error"]
    with mock.patch.object(server.subprocess, "Popen") as popen:
        assert server._start_control_plane_worker()["available"] is False
    popen.assert_not_called()


def test_open_file_limit_is_quiet_without_resource(capsys):
    with mock.patch.dict(sys.modules, {"resource": None}):
        fleet_jobs._raise_open_file_limit()
    assert capsys.readouterr().out == ""


def _run_without_pty(tmp_path, script):
    log_path = tmp_path / "agy.log"
    with mock.patch.object(engines, "pty", None), log_path.open("w") as log_fh:
        proc = engines._antigravity_popen(
            [sys.executable, "-c", script], str(tmp_path), log_fh, log_path)
        code = proc.wait(timeout=20)
    for thread in threading.enumerate():
        if thread.name == "agy-sign-in-hint":
            thread.join(20)
    return code, log_path.read_text()


def test_antigravity_spawns_without_pty(tmp_path):
    code, log = _run_without_pty(
        tmp_path, "import sys; print('stdin', repr(sys.stdin.read())); print('done')")
    assert code == 0
    assert log.splitlines() == ["stdin ''", "done"]


def test_antigravity_does_not_stop_a_reply_mentioning_login(tmp_path):
    code, log = _run_without_pty(
        tmp_path, "import time; print('The error is Authentication required', flush=True); "
        "time.sleep(0.5); print('done')")
    assert code == 0 and log.endswith("done\n")


def test_antigravity_without_pty_says_how_to_sign_in(tmp_path):
    code, log = _run_without_pty(
        tmp_path, "import time; print('Authentication required', flush=True); time.sleep(60)")
    assert code != 0
    assert log.startswith("Authentication required")
    assert "Run `agy` once in a terminal" in log


def _script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def _resolve(monkeypatch, on_path=None, candidates=()):
    monkeypatch.delenv("CCC_ANTIGRAVITY_BIN", raising=False)
    monkeypatch.setattr(gemini.shutil, "which", lambda cmd: (on_path or {}).get(cmd))
    monkeypatch.setattr(gemini._core, "_iter_common_cli_candidates",
                        lambda cmd: [c for c in candidates if c.name == cmd])
    return gemini._resolve_antigravity_bin()


def test_ide_launcher_is_not_the_antigravity_cli(monkeypatch, tmp_path):
    windows = _script(tmp_path / "Antigravity" / "bin" / "antigravity.cmd",
                      '@echo off\nset ELECTRON_RUN_AS_NODE=1\n"%~dp0..\\Antigravity.exe" cli.js %*\n')
    assert _resolve(monkeypatch, {"antigravity": str(windows)})["available"] is False

    app = _script(tmp_path / "Antigravity.app/Contents/Resources/app/bin/antigravity", "#!/bin/sh\n")
    link = tmp_path / "bin" / "antigravity"
    link.parent.mkdir()
    if sys.platform == "win32":
        return  # Creating a macOS launcher symlink may require elevation.
    link.symlink_to(app)
    assert _resolve(monkeypatch, {"antigravity": str(link)}, [link])["available"] is False


def test_real_cli_still_resolves(monkeypatch, tmp_path):
    cli = _script(tmp_path / "bin" / "antigravity", "#!/bin/sh\nexit 0\n")
    assert _resolve(monkeypatch, {"antigravity": str(cli)})["bin"] == str(cli)


def test_windows_install_folder_is_searched(monkeypatch, tmp_path):
    agy = _script(tmp_path / "agy" / "bin" / "agy.exe", "")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(gemini.sys, "platform", "win32")
    assert _resolve(monkeypatch)["bin"] == str(agy)


def _antigravity_status(monkeypatch, home, available=True):
    monkeypatch.setattr(server.Path, "home", lambda: home)
    monkeypatch.setattr(server, "_resolve_antigravity_bin",
                        lambda: {"available": available, "bin": "agy" if available else None})
    clis = server._get_onboarding_status()["clis"]
    return clis["antigravity"], server._doctor_auth_present("antigravity", clis)[0]


def test_keyring_login_is_unchecked_not_missing(monkeypatch, tmp_path):
    status, auth = _antigravity_status(monkeypatch, tmp_path)
    assert status["logged_in"] is False and status["login_unknown"] is True
    assert auth is None

    token = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True)
    token.write_text("{}")
    status, auth = _antigravity_status(monkeypatch, tmp_path)
    assert status["login_unknown"] is False and auth is True

    status, auth = _antigravity_status(monkeypatch, tmp_path / "empty", available=False)
    assert status["login_unknown"] is False and auth is False


def test_install_command_matches_platform(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "sys", mock.Mock(wraps=sys, platform="linux"))
    assert _antigravity_status(monkeypatch, tmp_path)[0]["install_instruction"].startswith("curl ")
    monkeypatch.setattr(server, "sys", mock.Mock(wraps=sys, platform="win32"))
    assert _antigravity_status(monkeypatch, tmp_path)[0]["install_instruction"] == (
        "irm https://antigravity.google/cli/install.ps1 | iex")


@pytest.mark.parametrize("script", ["run.ps1", "scripts/install.ps1"])
def test_powershell_stderr_redirects_run_under_continue(script):
    """PS 5.1: `native 2>$null` under Stop ends the script when stderr has text."""
    text = (REPO_ROOT / script).read_text(encoding="utf-8")
    bodies = re.findall(r"^function [^\n]*\{\n(.*?)^\}", text, re.S | re.M)
    safe = [b for b in bodies if '$ErrorActionPreference = "Continue"' in b]
    assert text.count("2>$null") == sum(b.count("2>$null") for b in safe) > 0
    for body in safe:
        assert body.index('"Continue"') < body.index("2>$null")
