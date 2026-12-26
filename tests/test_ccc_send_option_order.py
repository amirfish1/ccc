"""`ccc send ID --queue "msg"` works with the option before or after the text."""

import importlib.machinery
import importlib.util
from pathlib import Path
from unittest import mock

import pytest


def _load_ccc_cli():
    ccc_path = Path(__file__).resolve().parent.parent / "ccc"
    loader = importlib.machinery.SourceFileLoader("ccc_cli_option_order", str(ccc_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ccc = _load_ccc_cli()


def _parse(command, *argv):
    with mock.patch.object(ccc, "_register_antigravity_session"), \
         mock.patch.object(ccc, f"cmd_{command}", return_value=0) as cmd:
        assert ccc.main([command, *argv]) == 0
    return cmd.call_args.args[0]


@pytest.mark.parametrize("argv", [
    ("sid", "--queue", "a long message", "- more"),
    ("--queue", "sid", "a long message", "- more"),
    ("sid", "a long message", "--queue", "- more"),
    ("sid", "a long message", "- more", "--queue"),
])
def test_send_takes_text_on_either_side_of_an_option(argv):
    args = _parse("send", *argv)
    assert (args.target, args.text, args.queue) == ("sid", ["a long message", "- more"], True)


def test_ask_takes_text_after_an_option():
    args = _parse("ask", "sid", "--timeout", "5", "a question")
    assert (args.target, args.text, args.timeout) == ("sid", ["a question"], 5.0)


@pytest.mark.parametrize("argv", [
    ("send", "sid", "--quue", "msg"),
    ("doctor", "stray"),
])
def test_unknown_arguments_still_fail(argv):
    with mock.patch.object(ccc, "_register_antigravity_session"), pytest.raises(SystemExit) as exc:
        ccc.main(list(argv))
    assert exc.value.code == 2
