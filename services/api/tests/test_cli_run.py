"""`simkivo-api` without arguments starts the server; anything it does not know must not."""

import sys

import pytest
from simkivo_api import main


@pytest.mark.parametrize("arg,code", [("--help", 0), ("-h", 0), ("serve", 2), ("--port", 2), ("docter", 2)])
def test_unknown_arguments_do_not_start_the_server(monkeypatch, capsys, arg, code):
    monkeypatch.setattr(sys, "argv", ["simkivo-api", arg])
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("the server was started"))
    with pytest.raises(SystemExit) as e:
        main.run()
    out = capsys.readouterr()
    assert e.value.code == code and "usage: simkivo-api" in (out.err if code else out.out)
