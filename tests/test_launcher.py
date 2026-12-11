"""The authors-assistant launcher."""

import abogen.webui.launcher as launcher


def test_nothing_running_on_a_closed_port():
    assert launcher._already_running("http://127.0.0.1:9/editor/") is False


def test_opens_the_browser_when_already_running(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(launcher, "_already_running", lambda url: True)
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)

    launcher.main(["--port", "8899"])

    assert opened == ["http://127.0.0.1:8899/editor/"]
    assert "already running" in capsys.readouterr().out


def test_no_browser_flag(monkeypatch):
    opened = []
    monkeypatch.setattr(launcher, "_already_running", lambda url: True)
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
    launcher.main(["--no-browser", "--host", "0.0.0.0"])
    assert opened == []
