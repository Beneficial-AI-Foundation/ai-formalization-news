"""Recording in the hourly job, and test fixtures from a recording (phase 0c-2 of #18, D57).

The exit statuses of `--record`, what a recording that fails leaves in the data folder, the step's
script (`.github/scripts/recording.sh`, with a stand-in for Python and for real, offline), the
workflow's steps, and the fixture exporter (`python -m news.record export`)."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import traceback
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

import anthropic
import httpx2
import pytest
import yaml

from news import claude, fetch, net, record, util
from news import run as run_module
from news.config import CONFIG_PATH, KINDS, ROOT, load_config
from news.keywords import compile_keywords
from news.store import dump_json
from news.util import iso

from .conftest import FIXTURES, NOW, fixture_path, parse_fixture
from .test_record_replay import (  # noqa: F401 (fixtures used by name)
    COOKIE,
    ClaudeApi,
    PLANTED,
    REAL_SLEEP,
    Sources,
    files,
    fixture,
    feed_server,
    fresh_clock,
    network,
    no_staging,
    quick_git,
    write_config,
    xena_quoting,
)
from .test_record_replay import record_run as record_bundle
from .test_review_fixes import _atom

SCRIPT = ROOT / ".github" / "scripts" / "recording.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "update.yml"
LATER = NOW + timedelta(hours=7)  # every source used here is due again


@pytest.fixture
def real_sleep(monkeypatch):
    """`subprocess.run` with a timeout polls with `time.sleep` when a child closes its output a
    moment before it exits; conftest forbids that sleep, so tests of a child process allow it."""
    monkeypatch.setattr(time, "sleep", REAL_SLEEP)


def shell_test(test):
    """A test of the step's script: needs bash and coreutils' `timeout`, and runs child processes."""
    needs = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("timeout")), reason="needs bash and timeout")
    return needs(pytest.mark.usefixtures("real_sleep")(test))


def quiet(line: str) -> None:
    pass


@pytest.fixture(autouse=True)
def committed_is_checkout(monkeypatch):
    """The exporter binds sources to config/sources.yaml as committed (git's HEAD); here, the
    checkout's file, so the tests also run where the checkout has no git history. The real
    reading has its own test."""
    monkeypatch.setattr(record, "_committed_config", CONFIG_PATH.read_bytes)


def seeded(tmp_path: Path, network, config: Path) -> Path:
    """A data folder after one plain run at NOW: archive months, seen.json, and http_cache.json
    with Xena's and GitHub's validators."""
    data = tmp_path / "seed"
    plain_run(data, network, config, now=NOW)
    assert json.loads((data / "http_cache.json").read_text())["validators"]
    return data


def plain_run(folder: Path, network, config: Path, now=LATER, answer=None) -> None:
    with pytest.MonkeyPatch.context() as m:
        fresh_clock(m)
        network.answer = answer or Sources(xena_failures=0)
        run_module.run(load_config(config), data_dir=folder, now=now, use_claude=False, log=quiet)


def recorded_main(tmp_path: Path, network, config: Path, data: Path, answer=None) -> int:
    """`python -m news.run --record ... --no-claude` at LATER, with a fresh fake clock."""
    with pytest.MonkeyPatch.context() as m:
        fresh_clock(m)
        m.setattr(record, "utcnow", lambda: LATER)
        network.answer = answer or Sources(xena_failures=0)
        return run_module.main(["--record", str(tmp_path / "bundle"), "--no-claude", "--config", str(config),
                                "--data-dir", str(data)])


def copies(tmp_path: Path, network, config: Path) -> tuple[Path, Path]:
    """Two copies of the same seeded data folder: one for the recorded run, one for a plain run."""
    seed = seeded(tmp_path, network, config)
    return shutil.copytree(seed, tmp_path / "data"), shutil.copytree(seed, tmp_path / "plain")


def echoing(marker: str):
    """Sources' replies with `marker` in an extra reply header."""
    sources = Sources(xena_failures=0)

    def answer(request):
        step = sources(request)
        if isinstance(step, tuple):
            return step[0], {**step[1], "X-Echo": marker}, step[2]
        return step

    return answer


# ---------- the exit statuses of a recorded run ----------

@pytest.mark.parametrize("case", ["folder exists", "no staging folder"])
def test_a_recording_refused_before_the_run_starts_exits_3(tmp_path, monkeypatch, network, capsys, case):
    """The folder is taken, or no staging folder can be made: the run never starts, so it wrote
    nothing, and the step runs again without recording."""
    config, data = write_config(tmp_path, "xena"), tmp_path / "data"
    if case == "folder exists":
        (tmp_path / "bundle").mkdir()
    else:
        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(record.tempfile, "mkdtemp", full)
    assert recorded_main(tmp_path, network, config, data) == record.RERUN_WITHOUT_RECORDING == 3
    err = capsys.readouterr().err
    assert "[record] the run did not start, so it wrote no file" in err
    assert not data.exists() and network.sent == []


def test_an_address_for_claude_that_holds_a_key_stops_neither_the_run_nor_its_recording(tmp_path, monkeypatch, network,
                                                                                        capsys):
    """The run goes on without it, and what is recorded, shown and searched never had it (D74)."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.invalid/?key=planted-key")
    config, data = write_config(tmp_path, "xena"), tmp_path / "data"
    assert recorded_main(tmp_path, network, config, data) == 0
    shown = capsys.readouterr()
    assert "ANTHROPIC_BASE_URL is not used" in shown.out and "planted" not in shown.out + shown.err
    assert json.loads((tmp_path / "bundle" / "bundle.json").read_text())["settings"]["ANTHROPIC_BASE_URL"] is None


HOOKS = ["check", "sleep", "body", "refuse", "body limit", "free space crossed"]


@pytest.mark.parametrize("hook", HOOKS)
def test_a_recorder_failure_during_the_run_stops_only_the_recording(tmp_path, monkeypatch, network, capsys, hook):
    """The recorder fails during the run: building a checkpoint's event (at `http.attempt`) or a
    wait's, storing a body (after 14 s of slow writes), a request with authentication from
    ~/.netrc, the bodies' size limit, or a body write that starts above the free-space floor but
    would cross it. The recording stops there: bodies/ and the snapshot of the data are removed at
    once, before/schema stays for the run, every later call passes through with the clocks as they
    were (the recorder's time still left out), and the run writes the same files as a plain run,
    meta.json's elapsed time included (exit 4, no bundle)."""
    config = write_config(tmp_path, "xena", "lean4-releases", "tao-blog")
    data, plain = copies(tmp_path, network, config)
    if hook == "refuse":  # for both runs, as on a developer's machine
        home = tmp_path / "home"
        home.mkdir()
        (home / ".netrc").write_text("machine xenaproject.wordpress.com login reader password planted-netrc-pass-0123\n")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.delenv("NETRC")
    real_convert, real_put, real_stop, fired, stops = record._json_value, record._Bodies.put, record.Recorder.stop, [], []

    def convert(value):  # one failure, in the recorder's own method named by `hook`
        if not fired and sys._getframe(1).f_code.co_name == hook and (hook == "sleep" or set(value) == {"url"}):
            fired.append(hook)
            raise ValueError("planted")
        return real_convert(value)

    def put(self, body):  # a slow disk: the time goes to the recorder, never to the run's clock
        util.session()._clock.advance(7)
        if body == b"":  # Xena's 304, after GitHub's reply was stored
            fired.append(hook)
            raise OSError(28, "No space left on device")
        return real_put(self, body)

    def stop(self, error):
        real_stop(self, error)
        stops.append((self.bodies.folder.exists(), (self.folder / "before" / "data").exists(),
                      (self.folder / "before" / "schema").exists()))

    monkeypatch.setattr(record.Recorder, "stop", stop)
    if hook in ("check", "sleep"):
        monkeypatch.setattr(record, "_json_value", convert)
    elif hook == "body":
        monkeypatch.setattr(record._Bodies, "put", put)
    elif hook == "body limit":
        monkeypatch.setattr(record, "BODY_LIMIT", 1000)
    elif hook == "free space crossed":  # room for the snapshot's files, not for GitHub's 188 KB reply
        monkeypatch.setattr(record, "_free_space", lambda folder: record.FREE_SPACE + 100_000)
    assert recorded_main(tmp_path, network, config, data) == record.WRITTEN_WITHOUT_RECORDING == 4
    err = capsys.readouterr().err
    assert "[record] the recording stopped during the run: " in err and "planted-netrc-pass" not in err
    assert stops == [(False, False, True)] and (fired or hook in ("refuse", "body limit", "free space crossed"))
    assert not (tmp_path / "bundle").exists() and no_staging(tmp_path)
    monkeypatch.setattr(record, "_json_value", real_convert)
    plain_run(plain, network, config)
    assert files(data) == files(plain)


def test_a_recorder_failure_at_a_claude_exchange_sends_it_once_and_publishes(tmp_path, monkeypatch, network, capsys):
    """Through the hourly path (`--record`, Claude on, a fake provider): storing Claude's answer
    fails, the recording stops, and the run goes on with that answer. The judging request is sent
    once, and the files are those of a plain run given the same answers (exit 4)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    config = write_config(tmp_path, "xena")
    plain_api, api = ClaudeApi(), ClaudeApi()
    real_client = claude.make_client
    with monkeypatch.context() as m:
        fresh_clock(m)
        network.answer = Sources(xena_failures=0)
        m.setattr(claude, "make_client", lambda route, **kwargs: real_client(
            route, http_client=claude.HttpClient(transport=httpx2.MockTransport(plain_api)), **kwargs))
        run_module.run(load_config(config), data_dir=tmp_path / "plain", now=LATER, log=quiet)
    real_put, real_record, failed = record._Bodies.put, record.record_run, []

    def put(self, body):
        if b'"role": "assistant"' in body and not failed:
            failed.append(True)
            raise OSError(28, "No space left on device")
        return real_put(self, body)

    monkeypatch.setattr(record._Bodies, "put", put)
    monkeypatch.setattr(record, "record_run", lambda *a, **k: real_record(*a, claude_transport=httpx2.MockTransport(api),
                                                                           **k))
    with monkeypatch.context() as m:
        fresh_clock(m)
        m.setattr(record, "utcnow", lambda: LATER)
        network.answer = Sources(xena_failures=0)
        assert run_module.main(["--record", str(tmp_path / "bundle"), "--config", str(config),
                                "--data-dir", str(tmp_path / "data")]) == 4
    judging = [r for r in api.sent if json.loads(r.content)["system"] != claude.MATCH_PROMPT]
    assert failed and len(judging) == 1 and len(api.sent) == len(plain_api.sent)
    assert files(tmp_path / "data") == files(tmp_path / "plain")
    assert json.loads((tmp_path / "data" / "meta.json").read_text())["claude"]["judged"] > 0
    assert any(i.get("summary") for i in json.loads((tmp_path / "data" / "news.json").read_text())["items"])
    assert not (tmp_path / "bundle").exists() and no_staging(tmp_path)


def test_a_credential_found_only_in_a_reply_header_keeps_the_files(tmp_path, monkeypatch, network, capsys):
    """The final search finds a credential (one the run does not use: Claude is off) in the
    bundle, in a reply header only: the run's own files hold none, so they are kept, the same as
    a plain run's, meta.json included, and only the bundle is missing (exit 4)."""
    config = write_config(tmp_path, "xena", "lean4-releases", "tao-blog")
    data, plain = copies(tmp_path, network, config)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "planted-marker-0123")
    assert recorded_main(tmp_path, network, config, data, echoing("planted-marker-0123")) == 4
    err = capsys.readouterr().err
    assert "the recording held a credential and was not kept: ANTHROPIC_AUTH_TOKEN in events.jsonl" in err
    assert "[record] the run finished and wrote its files; only its recording was not kept" in err
    assert "planted-marker" not in err and not (tmp_path / "bundle").exists() and no_staging(tmp_path)
    plain_run(plain, network, config, answer=echoing("planted-marker-0123"))
    assert files(data) == files(plain)


@pytest.mark.parametrize("stopped", [False, True])
def test_a_credential_carried_into_the_runs_files_fails_the_step(tmp_path, monkeypatch, network, capsys, stopped):
    """A feed's link holds a credential, and a warning in meta.json quotes it: the files must not be
    committed, cached or deployed, so the command exits with 1, naming the file, never the value.
    The same when the recording had already stopped (here, at its size limit), so no bundle was
    searched."""
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "planted-marker-0123")
    stops, real_stop = [], record.Recorder.stop
    monkeypatch.setattr(record.Recorder, "stop", lambda self, error: (stops.append(error), real_stop(self, error)))
    if stopped:
        monkeypatch.setattr(record, "BODY_LIMIT", 0)
    config = write_config(tmp_path, "xena")
    answer = Sources(xena_failures=0, xena_body=xena_quoting("planted-marker-0123"))
    assert recorded_main(tmp_path, network, config, tmp_path / "data", answer) == 1
    out, err = capsys.readouterr()
    assert bool(stops) == stopped
    assert "[record] a credential or a cookie value is in the run's files, which must not be published: " \
           "ANTHROPIC_AUTH_TOKEN in meta.json" in err
    assert out == "[record] the run's log is not shown, as it can quote what the files hold\n"  # its warning does
    assert "planted-marker" not in err and not (tmp_path / "bundle").exists() and no_staging(tmp_path)
    assert b"planted-marker-0123" in (tmp_path / "data" / "meta.json").read_bytes()


@pytest.mark.parametrize("stopped", [False, True])
def test_a_cookie_value_carried_into_the_runs_files_fails_the_step(tmp_path, monkeypatch, network, capsys, stopped):
    """Xena sets a cookie and echoes its value in a link, which a warning in meta.json quotes: the
    search of the run's files looks for the cookie values the run saw as well (C2-F-1), also for one
    set after the recording had stopped (here, at the first body, of the source before; D62)."""
    if stopped:
        monkeypatch.setattr(record, "BODY_LIMIT", 0)
    answer = Sources(xena_failures=0, xena_body=xena_quoting(COOKIE))
    config = write_config(tmp_path, "lean4-releases", "xena")
    assert recorded_main(tmp_path, network, config, tmp_path / "data", answer) == 1
    assert [urlsplit(r.url).hostname for r in network.sent] == ["api.github.com", "xenaproject.wordpress.com"]
    out, err = capsys.readouterr()
    assert "must not be published: a cookie value in meta.json" in err and COOKIE not in out + err


def test_a_cookie_value_that_cannot_be_kept_fails_the_step(tmp_path, monkeypatch, network, capsys):
    """The search of the run's files would then miss it: they must not be published either (exit 1)."""
    def broken(*args):
        raise ValueError("no")

    monkeypatch.setattr(record, "_cookie_values", broken)
    assert recorded_main(tmp_path, network, write_config(tmp_path, "xena"), tmp_path / "data") == 1
    assert "could not be searched for every cookie value the run saw" in capsys.readouterr().err


def test_claudes_cookies_are_kept_once_the_recording_has_stopped(tmp_path):
    """Each reply's, also of a redirect, which is not followed (D62, D74)."""
    def answer(request):
        if request.url.path == "/first":
            return httpx2.Response(307, headers={"location": "https://api.example.org/last", "set-cookie": f"a={COOKIE}"})
        return httpx2.Response(200, headers={"set-cookie": "b=another-cookie-value"})

    recorder = record.Recorder(tmp_path / "b", claude_transport=httpx2.MockTransport(answer))
    recorder.stop(OSError("full"))
    with recorder.claude_http_client() as client:
        assert [client.post(f"https://api.example.org/{p}", json={}).status_code for p in ("first", "other")] == [307, 200]
    assert recorder.cookie_values == {COOKIE, "another-cookie-value"} and recorder.events == []


# ---------- the job's public log, however a run ends (issue #51) ----------

HIDDEN_COOKIE = "[log] a line is not shown, as it holds a cookie value"


def main_of(tmp_path: Path, network, config: Path, recorded: bool) -> int:
    """`python -m news.run --no-claude`, with or without `--record`, on a new data folder."""
    if recorded:
        return recorded_main(tmp_path, network, config, tmp_path / "data")
    with pytest.MonkeyPatch.context() as m:
        fresh_clock(m)
        network.answer = Sources(xena_failures=0)
        return run_module.main(["--no-claude", "--config", str(config), "--data-dir", str(tmp_path / "data")])


@pytest.mark.parametrize("recorded", [True, False])
def test_a_parsers_traceback_does_not_show_a_cookie_value(tmp_path, monkeypatch, network, capsys, recorded):
    """A parser's error quotes the cookie Xena set. The run goes on and its files are clean, so its
    log is shown: with the traceback as Python writes it, less the line that quotes."""
    def broken(items, validator):
        raise ValueError(f"cannot read {COOKIE!r}\nwith the pattern \\d+")

    monkeypatch.setattr(fetch, "prepare_items", broken)
    assert main_of(tmp_path, network, write_config(tmp_path, "xena"), recorded) == 0
    out, err = capsys.readouterr()
    assert COOKIE not in out + err and out.count(HIDDEN_COOKIE) == 1
    assert "[error] xena: unexpected error while reading the reply\nTraceback (most recent call last):\n" in out
    assert ", in broken\n" in out and "\nwith the pattern \\d+\n" in out and "\n[done] " in out


@pytest.mark.parametrize("text", ["pla'nted\\mark\u00e9r", 'tag="x" val=abc\'def12345'])
def test_a_parsers_traceback_does_not_show_an_unusual_credential(tmp_path, monkeypatch, network, capsys, text):
    """One that Python writes with backslashes when an error quotes the text around it."""
    def broken(items, validator):
        raise ValueError(f"cannot read {text!r}")

    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", text.removeprefix('tag="x" val='))
    monkeypatch.setattr(fetch, "prepare_items", broken)
    assert main_of(tmp_path, network, write_config(tmp_path, "xena"), recorded=False) == 0
    out, err = capsys.readouterr()
    assert "cannot read" not in (out + err).replace('f"cannot read {text!r}"', "")
    assert out.count("[log] a line is not shown, as it holds ANTHROPIC_AUTH_TOKEN") == 1


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("recorded", [True, False])
def test_a_run_that_stops_does_not_show_a_cookie_value(tmp_path, monkeypatch, network, capsys, recorded, interrupted):
    """The run logs the cookie Xena set, and then stops with an error that quotes it, or is
    interrupted while it handles that error: neither the log nor the traceback shows the value."""
    def stopping(archive, validator, cfg, synonyms, log):
        log(f"[build] {COOKIE}")
        try:
            raise ValueError(f"no such topic: {COOKIE}")
        except ValueError:
            if interrupted:
                raise KeyboardInterrupt
            raise

    monkeypatch.setattr(run_module.build, "build_outputs", stopping)
    assert main_of(tmp_path, network, write_config(tmp_path, "xena"), recorded) == 1
    out, err = capsys.readouterr()
    assert COOKIE not in out + err
    assert "[ok] xena: HTTP 200" in out and out.count(HIDDEN_COOKIE) == 1
    assert ", in stopping\n" in err and err.count(HIDDEN_COOKIE) == 1
    assert ("\nKeyboardInterrupt\n" in err) == interrupted
    assert err.endswith(f"\n[log] the run stopped with {'KeyboardInterrupt' if interrupted else 'ValueError'}\n")


def test_a_recording_that_fails_too_adds_nothing_to_the_runs_error(tmp_path, monkeypatch, network):
    """Python would print the second error after the search, as the context of the run's own."""
    def broken(*args, **kwargs):
        raise ValueError("the run's own error")

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(run_module.build, "build_outputs", broken)
    monkeypatch.setattr(record, "_write_bundle", full)
    with pytest.raises(ValueError, match="the run's own error") as caught:
        recorded_main(tmp_path, network, write_config(tmp_path, "xena"), tmp_path / "data")
    assert "No space left" not in "".join(traceback.format_exception(caught.value))


def quoted_in_a_warning(value: str) -> str:
    return util.writable(repr(value))


@pytest.mark.parametrize("quoted_as", [str, repr, json.dumps, quote, quoted_in_a_warning])
def test_a_log_line_is_searched_for_a_credential_in_each_form(monkeypatch, quoted_as):
    value = "pla'nted\\mark\u00e9r"
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", value)
    text = f"first\nno such key: {quoted_as(value)}\nlast"
    assert record.shown_log(text, None) == \
        "first\n[log] a line is not shown, as it holds ANTHROPIC_AUTH_TOKEN\nlast"


def test_a_log_that_cannot_be_searched_is_not_shown(tmp_path, monkeypatch, network, capsys):
    """A reply's cookie values could not be kept: the run without a recording goes on, nothing it
    logs from then on is shown, and its files must not be published (exit 1)."""
    def broken(*args):
        raise ValueError("no")

    monkeypatch.setattr(record, "_cookie_values", broken)
    assert main_of(tmp_path, network, write_config(tmp_path, "xena"), recorded=False) == 1
    assert set(capsys.readouterr().out.splitlines()) == {
        "[log] not shown: it could not be searched for every cookie value the run saw"}
    assert (tmp_path / "data" / "news.json").exists()


def test_the_files_of_a_run_without_a_recording_are_searched_too(tmp_path, monkeypatch, network, capsys):
    """A cookie value in them: they must not be published (exit 1), as after a recorded run."""
    fresh_clock(monkeypatch)
    network.answer = Sources(xena_failures=0, xena_body=xena_quoting(COOKIE))
    assert run_module.main(["--no-claude", "--config", str(write_config(tmp_path, "xena")),
                            "--data-dir", str(tmp_path / "data")]) == 1
    out, err = capsys.readouterr()
    assert "must not be published: a cookie value in meta.json" in err and COOKIE not in out + err


def test_a_search_of_the_runs_files_that_cannot_finish_fails_the_step(tmp_path, monkeypatch, network, capsys):
    """The run's files cannot be read for the search: they must not be published either (exit 1)."""
    def unreadable(*args, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(record, "published_secrets", unreadable)
    assert recorded_main(tmp_path, network, write_config(tmp_path, "xena"), tmp_path / "data") == 1
    assert "[record] the run's files could not be searched for credentials (PermissionError: Permission denied), so " \
           "they must not be published" in capsys.readouterr().err
    assert not (tmp_path / "bundle").exists() and no_staging(tmp_path)


def test_an_error_escaping_while_the_run_runs_is_not_run_again(tmp_path, monkeypatch, network, capsys):
    """Something escapes a recorder hook after live work (here, a source was asked): whether the
    run wrote its files is unknown, and a second run could ask Claude again, so the command exits
    with 1 (the step's script then makes no second call: test_the_step_runs_again_...)."""
    def escaping(cfg, **kwargs):
        util.checkpoint("run.start")
        net.HttpClient({}).get("https://xenaproject.wordpress.com/feed/")
        raise record.RecordingFailed("escaped")

    monkeypatch.setattr(record.run_module, "run", escaping)
    assert recorded_main(tmp_path, network, write_config(tmp_path, "xena"), tmp_path / "data") == 1
    assert "whether it wrote its files is unknown (completion unknown)" in capsys.readouterr().err
    assert len(network.sent) == 1 and not (tmp_path / "bundle").exists() and no_staging(tmp_path)


def test_a_snapshot_that_would_cross_the_free_space_floor_refuses_the_recording(tmp_path, monkeypatch, network, capsys):
    """A run with no source to fetch writes no body, only the snapshot of its data and inputs,
    and that is checked too: here the first file would cross the floor, so the recording is
    refused before the run starts (exit 3) and nothing is written."""
    monkeypatch.setattr(record, "_free_space", lambda folder: record.FREE_SPACE + 10)
    assert recorded_main(tmp_path, network, write_config(tmp_path), tmp_path / "data") == 3
    assert "would leave less than 1073741824 bytes free" in capsys.readouterr().err
    assert not (tmp_path / "data").exists() and not (tmp_path / "bundle").exists() and no_staging(tmp_path)


def test_a_second_run_after_a_refused_recording_would_replace_meta_json(tmp_path, monkeypatch, network):
    """Why the step does not run again after exit 4. A second run on the files the first wrote
    loses and repeats nothing: seen.json and the HTTP cache's validators belong to the archive
    they were written with, the sources fetched an instant ago are not due, and the items stay as
    they are. But its meta.json, which the site shows, describes that second run (two sources
    skipped) instead of the run that fetched."""
    config = write_config(tmp_path, "xena", "lean4-releases", "tao-blog")
    data = shutil.copytree(seeded(tmp_path, network, config), tmp_path / "data")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "planted-marker-0123")
    assert recorded_main(tmp_path, network, config, data, echoing("planted-marker-0123")) == 4
    first = files(data)
    plain_run(data, network, config, now=LATER + timedelta(minutes=2), answer=echoing("planted-marker-0123"))
    second = files(data)
    assert {k: v for k, v in second.items() if k not in ("meta.json", "http_cache.json")} == \
        {k: v for k, v in first.items() if k not in ("meta.json", "http_cache.json")}
    cache = [json.loads(f["http_cache.json"]) for f in (first, second)]
    assert cache[0]["validators"] == cache[1]["validators"]
    statuses = [{s["id"]: s["status"] for s in json.loads(f["meta.json"])["sources"]} for f in (first, second)]
    assert statuses[0] == {"xena": "not_modified", "lean4-releases": "ok", "tao-blog": "error"}
    assert statuses[1] == {"xena": "skipped", "lean4-releases": "skipped", "tao-blog": "error"}


def test_the_runs_own_error_ends_a_recorded_run_as_it_ends_a_plain_one(tmp_path, monkeypatch, network, capsys):
    """A damaged archive stops the run with its own error, recorded or not (exit 1, so the step
    fails as before), even when the unfinished recording cannot be kept either."""
    config = write_config(tmp_path, "xena")
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    (data / "archive" / "2026-11.json").write_text("{")
    common = ["--no-claude", "--config", str(config), "--data-dir", str(data)]
    with pytest.raises(Exception) as plain:
        run_module.main(common)
    with pytest.raises(type(plain.value)) as recorded:
        run_module.main(["--record", str(tmp_path / "b"), *common])
    assert str(recorded.value) == str(plain.value)
    assert (tmp_path / "b" / "bundle.json").exists() and not (tmp_path / "b" / record.COMPLETE).exists()

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(record, "_write_bundle", full)
    with pytest.raises(type(plain.value)) as both:
        run_module.main(["--record", str(tmp_path / "c"), *common])
    assert str(both.value) == str(plain.value)
    assert "unfinished recording was not kept either: OSError: No space left on device" in capsys.readouterr().err
    assert not (tmp_path / "c").exists() and network.sent == []


def test_a_recording_that_fails_writing_its_files_after_the_run_exits_4(tmp_path, monkeypatch, network, capsys):
    config = write_config(tmp_path, "xena")

    def full(folder):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(record, "_write_complete", full)
    assert recorded_main(tmp_path, network, config, tmp_path / "data") == 4
    assert "OSError: No space left on device" in capsys.readouterr().err
    assert (tmp_path / "data" / "news.json").exists() and not (tmp_path / "bundle").exists()


@pytest.mark.parametrize("case", ["missing", "malformed"])
def test_a_config_that_cannot_be_read_exits_2_when_recorded(tmp_path, network, capsys, case):
    """Not a recording failure: a plain run could not start either, so the step does not run
    again."""
    config = tmp_path / "sources.yaml"
    if case == "malformed":
        config.write_text("sources: [\n")
    assert run_module.main(["--record", str(tmp_path / "b"), "--config", str(config),
                            "--data-dir", str(tmp_path / "data")]) == 2
    err = capsys.readouterr().err
    assert ("[record] the config cannot be read (FileNotFoundError)" if case == "missing" else
            "[record] the config does not load") in err
    assert not (tmp_path / "b").exists() and not (tmp_path / "data").exists() and no_staging(tmp_path)


def test_a_linked_archive_is_refused_and_nothing_is_written(tmp_path, network, capsys):
    """A link in the data folder is not a recording failure: a plain run would write through it,
    leaving seen.json ahead of the archive. It is checked before the recording's own folder (taken
    here too), so the command exits with 2, the step does not run again, and the folder the link
    points to and seen.json stay as they were."""
    config, data, outside = write_config(tmp_path, "xena"), tmp_path / "data", tmp_path / "outside"
    data.mkdir()
    outside.mkdir()
    (tmp_path / "bundle").mkdir()
    (data / "archive").symlink_to(outside, target_is_directory=True)
    (data / "seen.json").write_text("{}\n")
    assert recorded_main(tmp_path, network, config, data) == 2
    assert "[record] the data folder's archive is a link or not a regular file" in capsys.readouterr().err
    assert files(outside) == {} and (data / "seen.json").read_text() == "{}\n" and network.sent == []
    assert list((tmp_path / "bundle").iterdir()) == [] and no_staging(tmp_path)


# ---------- the step's script ----------

STUB = """#!/usr/bin/env bash
# Stands in for Python: logs its arguments, says STUB_SAY on both streams, exits with the next
# status in STUB_STATUSES, and with status 0 and STUB_COMPLETE set, makes the folder after
# --record a complete bundle.
printf '%s\\n' "$*" >> "$STUB_LOG"
printf 'TMPDIR=%s\\n' "${TMPDIR:-}" >> "$STUB_LOG.env"
if [ -n "${STUB_SAY:-}" ]; then echo "$STUB_SAY"; echo "$STUB_SAY" >&2; fi
status=$(head -n 1 "$STUB_STATUSES")
tail -n +2 "$STUB_STATUSES" > "$STUB_STATUSES.next" && mv "$STUB_STATUSES.next" "$STUB_STATUSES"
if [ -n "${STUB_SLEEP:-}" ]; then exec sleep "$STUB_SLEEP"; fi
if [ "$status" = 0 ] && [ -n "${STUB_COMPLETE:-}" ]; then
  prev=""
  for a in "$@"; do
    if [ "$prev" = --record ]; then mkdir -p "$a" && echo '{}' > "$a/complete.json"; fi
    prev=$a
  done
fi
exit "$status"
"""


def script(tmp_path: Path, *args: str, statuses=(0,), **env: str) -> tuple[subprocess.CompletedProcess, list[str], str]:
    """Run the step's script with the stand-in for Python; return the result, the stand-in's
    calls, and what the script wrote to $GITHUB_OUTPUT."""
    stub = tmp_path / "python-stub"
    stub.write_text(STUB)
    stub.chmod(0o755)
    log, queue, output = tmp_path / "calls.log", tmp_path / "statuses", tmp_path / "github-output"
    for p in (log, output):
        p.write_text("")
    queue.write_text("".join(f"{s}\n" for s in statuses))
    full = {"PATH": os.environ["PATH"], "PYTHON": str(stub), "STUB_LOG": str(log), "STUB_STATUSES": str(queue),
            "GITHUB_OUTPUT": str(output), **env}
    result = subprocess.run([str(SCRIPT), *args], cwd=ROOT, env=full, capture_output=True, text=True, timeout=60)
    return result, log.read_text().splitlines(), output.read_text()


@shell_test
@pytest.mark.parametrize("statuses,status,second", [
    ((0,), 0, False),     # recorded
    ((3, 0), 0, True),    # the recording was refused before the run started: run again without it
    ((3, 1), 1, True),    # ... and that run fails: the step fails with its status
    ((4,), 0, False),     # the run wrote its files, its bundle was not kept: go on, no second run
    ((1,), 1, False),     # the run's own error, or a credential in the run's files
    ((2,), 2, False),     # refused inputs (a config, a link in the data), or a usage error
    ((5,), 5, False),     # any other status is the run's own too
])
def test_the_step_runs_again_without_recording_only_after_exit_3(tmp_path, statuses, status, second):
    data, bundle = str(tmp_path / "data"), str(tmp_path / "bundle")
    result, calls, output = script(tmp_path, "run", data, bundle, "--no-claude", statuses=statuses, STUB_COMPLETE="1")
    assert result.returncode == status
    assert calls[0] == f"-m news.run --data-dir {data} --record {bundle} --no-claude"
    assert calls[1:] == ([f"-m news.run --data-dir {data} --no-claude"] if second else [])
    assert output == ("bundle=complete\n" if statuses == (0,) else "")
    warned = {3: "::warning::The recording was refused before the run started",
              4: "::warning::The run wrote its files, but its recording was not kept"}.get(statuses[0])
    assert (warned in result.stdout) if warned else "::warning::" not in result.stdout


@shell_test
def test_the_step_names_a_bundle_only_when_it_is_complete(tmp_path):
    result, calls, output = script(tmp_path, "run", str(tmp_path / "data"), str(tmp_path / "bundle"))
    assert result.returncode == 0 and len(calls) == 1 and output == ""
    assert "holds no complete recording; nothing will be replayed" in result.stdout


@shell_test
def test_a_step_output_that_cannot_be_written_fails_nothing(tmp_path):
    """The update succeeded: only the replay is lost (C-F-11)."""
    (tmp_path / "output-folder").mkdir()
    result, calls, _ = script(tmp_path, "run", str(tmp_path / "data"), str(tmp_path / "bundle"), STUB_COMPLETE="1",
                              GITHUB_OUTPUT=str(tmp_path / "output-folder"))
    assert result.returncode == 0 and len(calls) == 1
    assert "::warning::Could not write the step output bundle; the recording will not be replayed." in result.stdout


@shell_test
@pytest.mark.parametrize("status,line", [
    (0, "Replay: every file matches the recording."),
    (1, "::warning::Replay: the run differs from its recording (exit 1)."),
    (2, "::warning::Replay: the recording could not be copied or replayed (exit 2)."),
])
def test_the_replay_step_replays_a_copy_and_prints_one_fixed_line(tmp_path, status, line):
    """The replay's own output, which a difference can fill with a path from a reply, goes to a
    file in the copy; the step prints one fixed line and ends with the replay's status."""
    bundle = tmp_path / "work" / "bundle"
    bundle.mkdir(parents=True)
    for name, text in (("complete.json", "{}"), ("bundle.json", "{}")):
        (bundle / name).write_text(text)
    result, calls, output = script(tmp_path, "replay", str(bundle), statuses=(status,), STUB_SAY="PLANTED-SENTINEL")
    assert result.returncode == status and output == "" and len(calls) == 1
    flag, copy = calls[0].split()[2:]
    assert flag == "--replay" and "--diagnostics" not in calls[0]
    copy = Path(copy)
    assert copy.name == "bundle" and copy.parent.parent == bundle.parent and copy.parent.name.startswith("news-replay.")
    assert files(copy) == files(bundle) and sorted(p.name for p in bundle.iterdir()) == ["bundle.json", "complete.json"]
    assert result.stdout == line + "\n" and result.stderr == ""
    assert (copy.parent / "replay.log").read_text() == "PLANTED-SENTINEL\nPLANTED-SENTINEL\n"
    assert (tmp_path / "calls.log.env").read_text() == f"TMPDIR={copy.parent}\n"  # the replay's own temporary files


@shell_test
@pytest.mark.parametrize("ago,replayed", [(0, True), (33 * 60, False)])
def test_the_replay_step_skips_itself_when_the_job_has_too_little_time_left(tmp_path, ago, replayed):
    """A deploy that ended late, here 33 minutes into the job's 35, leaves too little time for the
    replay's limit and its kill grace: the step skips it with a fixed line (C2-F-12)."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "complete.json").write_text("{}")
    result, calls, _ = script(tmp_path, "replay", str(bundle), JOB_STARTED=str(int(time.time()) - ago),
                              JOB_MINUTES="35")
    assert result.returncode == 0 and len(calls) == (1 if replayed else 0)
    if not replayed:
        assert result.stdout == "Replay: skipped, too little of the job's time is left.\n"


@shell_test
@pytest.mark.parametrize("fake", ["exit 1", 'echo "$NOT_A_FOLDER"'])
def test_a_replay_scratch_folder_that_cannot_be_made_is_reported_as_such(tmp_path, fake):
    """mktemp fails, or gives a folder where the log cannot be opened: one fixed line, exit 2, and
    the interpreter is never called (C2-F-15)."""
    bin_dir, bundle = tmp_path / "bin", tmp_path / "bundle"
    bin_dir.mkdir()
    (bin_dir / "mktemp").write_text(f"#!/usr/bin/env bash\n{fake}\n")
    (bin_dir / "mktemp").chmod(0o755)
    (tmp_path / "a-file").write_text("")
    bundle.mkdir()
    (bundle / "complete.json").write_text("{}")
    result, calls, _ = script(tmp_path, "replay", str(bundle), PATH=f"{bin_dir}:{os.environ['PATH']}",
                              NOT_A_FOLDER=str(tmp_path / "a-file"))
    assert result.returncode == 2 and calls == []
    assert result.stdout == "::warning::Replay: the recording could not be copied or replayed (exit 2).\n"


@shell_test
def test_the_replay_step_skips_an_unfinished_bundle(tmp_path):
    (tmp_path / "bundle").mkdir()
    (tmp_path / "bundle" / "bundle.json").write_text("{}")
    result, calls, _ = script(tmp_path, "replay", str(tmp_path / "bundle"))
    assert result.returncode == 0 and calls == [] and "nothing to replay" in result.stdout
    result, calls, _ = script(tmp_path, "replay", str(tmp_path / "no-such-bundle"))
    assert result.returncode == 0 and calls == []


@shell_test
def test_the_replay_step_keeps_to_its_time_limit(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "complete.json").write_text("{}")
    start = time.monotonic()
    result, calls, _ = script(tmp_path, "replay", str(bundle), REPLAY_SECONDS="1", STUB_SLEEP="30")
    assert result.returncode == 124 and len(calls) == 1 and time.monotonic() - start < 20
    assert result.stdout == "::warning::Replay: it did not finish within 1 s (exit 124).\n"


def offline_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """The environment for a real, offline run of the script: no credentials or Claude settings
    from this machine, no ~/.netrc, and every HTTP request sent to a closed local port."""
    env = {k: v for k, v in os.environ.items()
           if k not in (*record.CREDENTIALS, *record.SETTINGS, "USE_CLAUDE", "GITHUB_OUTPUT")}
    closed = "http://127.0.0.1:9"
    env.update(PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1", NETRC=str(tmp_path / "no-netrc"), HTTP_PROXY=closed,
               HTTPS_PROXY=closed, http_proxy=closed, https_proxy=closed, NO_PROXY="", no_proxy="",
               GITHUB_OUTPUT=str(tmp_path / "github-output"), **extra)
    return env


@shell_test
def test_the_step_for_real(tmp_path):
    """The script with Python itself, offline (no source switched on, Claude off): a recorded run
    and its replay; a taken folder (exit 3), run again without recording; a credential found in
    the bundle only (exit 4), which keeps the files; one also in the run's meta.json (exit 1), and
    a linked archive (exit 2), each of which fails the step without a second run."""
    config = write_config(tmp_path)

    def run(*args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(SCRIPT), *args], cwd=ROOT, env=offline_env(tmp_path, **extra),
                              capture_output=True, text=True, timeout=300)

    output = tmp_path / "github-output"
    output.write_text("")
    result = run("run", str(tmp_path / "d1"), str(tmp_path / "b1"), "--no-claude", "--config", str(config))
    assert result.returncode == 0 and output.read_text() == "bundle=complete\n", result.stderr
    assert (tmp_path / "b1" / record.COMPLETE).exists() and (tmp_path / "d1" / "news.json").exists()
    replayed = run("replay", str(tmp_path / "b1"))
    assert replayed.returncode == 0 and replayed.stdout == "Replay: every file matches the recording.\n", replayed.stderr
    assert "files match the recording" in next(tmp_path.glob("news-replay.*/replay.log")).read_text()
    assert not (tmp_path / "b1" / "replay").exists()

    output.write_text("")
    (tmp_path / "b2").mkdir()
    result = run("run", str(tmp_path / "d2"), str(tmp_path / "b2"), "--no-claude", "--config", str(config))
    assert result.returncode == 0 and output.read_text() == "" and "already exists" in result.stderr
    assert "run is repeated without recording" in result.stdout and (tmp_path / "d2" / "news.json").exists()
    assert list((tmp_path / "b2").iterdir()) == []

    result = run("run", str(tmp_path / "d3"), str(tmp_path / "b3"), "--no-claude", "--config", str(config),
                 ANTHROPIC_AUTH_TOKEN="exclude_title_starts")
    assert result.returncode == 0 and output.read_text() == "", result.stderr
    assert "ANTHROPIC_AUTH_TOKEN in before/config/sources.yaml" in result.stderr
    assert "its recording was not kept" in result.stdout
    assert (tmp_path / "d3" / "news.json").exists() and not (tmp_path / "b3").exists()

    result = run("run", str(tmp_path / "d4"), str(tmp_path / "b4"), "--no-claude", "--config", str(config),
                 ANTHROPIC_AUTH_TOKEN="items_in_hidden")  # a key of meta.json
    assert result.returncode == 1 and "ANTHROPIC_AUTH_TOKEN in meta.json" in result.stderr
    assert "::warning::" not in result.stdout and not (tmp_path / "b4").exists()

    (tmp_path / "d5").mkdir()
    (tmp_path / "b5").mkdir()  # a taken folder too: the data's link is found first
    (tmp_path / "outside").mkdir()
    (tmp_path / "d5" / "archive").symlink_to(tmp_path / "outside", target_is_directory=True)
    (tmp_path / "d5" / "seen.json").write_text("{}\n")
    result = run("run", str(tmp_path / "d5"), str(tmp_path / "b5"), "--no-claude", "--config", str(config))
    assert result.returncode == 2 and "archive is a link" in result.stderr and "::warning::" not in result.stdout
    assert list((tmp_path / "outside").iterdir()) == [] and sorted(p.name for p in (tmp_path / "d5").iterdir()) == \
        ["archive", "seen.json"] and (tmp_path / "d5" / "seen.json").read_text() == "{}\n"


# ---------- the workflow ----------

def workflow_steps() -> tuple[dict, list[dict]]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = doc["jobs"]["update"]
    return job, job["steps"]


def test_the_workflow_records_into_the_runners_temporary_folder():
    job, steps = workflow_steps()
    update = next(s for s in steps if s.get("name") == "Fetch, filter and write data")
    assert update["id"] == "update"
    assert update["run"] == '.github/scripts/recording.sh run data-branch "$RUNNER_TEMP/news-recording"'
    assert {"ZULIP_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN"} <= set(update["env"])
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "--diagnostics" not in text and "upload-artifact@" not in text and text.count("news-recording") == 2
    assert [s["with"]["path"] for s in steps if "upload-pages-artifact" in s.get("uses", "")] == ["_site"]
    assert stat.S_IMODE(SCRIPT.stat().st_mode) & 0o111 == 0o111
    assert steps[0] == {"name": "Note when the job started", "run": 'echo "JOB_STARTED=$(date +%s)" >> "$GITHUB_ENV"'}


def test_the_replay_step_comes_last_with_no_secrets():
    job, steps = workflow_steps()
    names = [s.get("name") for s in steps]
    replay = steps[-1]
    assert replay["name"] == "Replay the recording"
    for earlier in ("Commit data if it changed", "Save HTTP cache", "Deploy to GitHub Pages (last try)"):
        assert names.index(earlier) < len(steps) - 1
    assert replay["if"] == "steps.update.outputs.bundle == 'complete'"
    assert replay["continue-on-error"] is True
    assert replay["run"] == '.github/scripts/recording.sh replay "$RUNNER_TEMP/news-recording"'
    assert replay["env"] == {"JOB_MINUTES": job["timeout-minutes"]} and "with" not in replay and "uses" not in replay


def test_the_job_limit_holds_the_worst_case():
    """An estimate: setup 2 minutes, one run (RUN_SECONDS; a recording refused before the run
    starts adds only a second start), commit, cache and site build 3, each deploy try a minute and
    the waits between them, and the replay step's limit fit within the job's limit; the replay's
    own deadline, which covers the copy too, ends before its step's (C-F-9). The estimate bounds
    nothing, so the replay also skips itself when the job's time runs short (C2-F-12)."""
    job, steps = workflow_steps()
    waits = sum(int(re.fullmatch(r"sleep (\d+)", s["run"]).group(1)) for s in steps if s.get("run", "").startswith("sleep"))
    tries = sum(1 for s in steps if s.get("uses", "").startswith("actions/deploy-pages@"))
    replay = steps[-1]["timeout-minutes"]
    budget = 2 + math.ceil(run_module.RUN_SECONDS / 60) + 3 + tries + waits / 60 + replay
    assert (waits, tries, replay) == (420, 3, 5) and budget == 29 <= job["timeout-minutes"] == 35
    text = SCRIPT.read_text(encoding="utf-8")
    seconds = int(re.search(r"seconds=\$\{REPLAY_SECONDS:-(\d+)\}", text).group(1))
    kill = int(re.search(r"timeout --kill-after=(\d+) \"\$seconds\" bash -c 'cp -R -p", text).group(1))
    assert seconds + kill < replay * 60


# ---------- fixtures from a recording ----------

def bundle_for_export(tmp_path: Path, monkeypatch, network, *sources: str, answer=None,
                      **urls: str) -> tuple[Path, Path]:
    """A recorded run, Claude off, of `sources`, with the Zulip pair set (Zulip is asked with
    Basic authentication) and GitHub asked without a token; returns the bundle and its config."""
    for name in ("ZULIP_EMAIL", "ZULIP_API_KEY"):
        monkeypatch.setenv(name, PLANTED[name])
    network.answer = answer or Sources()
    config = write_config(tmp_path, *sources, urls=urls)
    folder, _, _ = record_bundle(tmp_path, config, no_claude=True)
    return folder, config


EVERY = ("xena", "arxiv-api", "hackernews", "lean-zulip", "lean4-releases", "tao-blog")


def test_the_export_writes_the_first_reply_of_each_public_source(tmp_path, monkeypatch, network, clock):
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, *EVERY)
    out, logs = tmp_path / "exported", []
    entries = record.export_fixtures(folder, out, log=logs.append)
    assert sorted(p.name for p in out.iterdir()) == ["arxiv-api.xml", "hackernews.json", "lean4-releases.json",
                                                     "manifest.json", "xena.xml"]
    assert (out / "xena.xml").read_bytes() == fixture("xena.xml")  # after a 503
    assert (out / "arxiv-api.xml").read_bytes() == _atom(100, 0)  # the first page, not the second
    for name in ("hackernews.json", "lean4-releases.json"):
        assert (out / name).read_bytes() == fixture(name)
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["files"] == entries and manifest["recorded"] == iso(NOW) and manifest["format"] == 1
    by = {e["source"]: e for e in entries}
    assert [e["source"] for e in entries] == ["arxiv-api", "lean4-releases", "hackernews", "xena"]  # config order
    assert set(by["xena"]) == {"source", "kind", "file", "url", "attempt", "attempts", "status", "content_type",
                               "size", "sha256"}
    assert (by["xena"]["attempt"], by["xena"]["attempts"], by["xena"]["status"]) == (2, 2, 200)
    assert (by["arxiv-api"]["attempt"], by["arxiv-api"]["attempts"]) == (1, 2) and "start=0" in by["arxiv-api"]["url"]
    assert by["hackernews"]["attempt"] == 1 < by["hackernews"]["attempts"] and "query=Lean+4" in by["hackernews"]["url"]
    assert by["lean4-releases"]["file"] == "lean4-releases.json" and by["xena"]["kind"] == "feed"
    assert all(e["sha256"] == record._sha256((out / e["file"]).read_bytes()) for e in entries)
    keywords = compile_keywords(load_config().keywords)
    for e in entries:  # each file is a fixture its source's parser reads
        assert isinstance(parse_fixture(load_config().source(e["source"]), (out / e["file"]).read_bytes(), NOW,
                                        keywords), list)
    assert "[export] left out: lean-zulip is a Zulip source, and Zulip fixtures stay synthetic" in logs
    assert "[export] left out: tao-blog was not read in the run (its report says error)" in logs
    assert stat.S_IMODE(out.stat().st_mode) == 0o700 and no_staging(tmp_path)
    assert record.find_secrets(out) == []


def test_the_export_writes_no_request_header_cookie_or_credential(tmp_path, monkeypatch, network, clock):
    """Only reply bodies and the manifest: an address keeps the names of parameters that suggest a
    credential but not their values, and no fragment; no request header, no other reply header,
    no cookie. (The address is committed here, so only the manifest's own scrubbing is tested.)"""
    folder, config = bundle_for_export(tmp_path, monkeypatch, network, "xena", "lean4-releases",
                                       answer=echoing("planted-header-value"),
                                       xena="https://xenaproject.wordpress.com/feed/?token=planted-query-token&format=rss")
    monkeypatch.setattr(record, "_committed_config", config.read_bytes)
    out = tmp_path / "exported"
    record.export_fixtures(folder, out, log=quiet)
    written = b"".join(files(out).values())
    sent = [v.encode() for line in (folder / "events.jsonl").read_text().splitlines()
            for v in json.loads(line).get("request", {}).get("headers", {}).values()]
    assert sent and not [v for v in sent if v in written]
    for planted in (b"planted-query-token", b"planted-header-value", COOKIE.encode(), b"<removed>; Path"):
        assert planted not in written
    entry = next(e for e in json.loads((out / "manifest.json").read_text())["files"] if e["source"] == "xena")
    assert entry["url"] == "https://xenaproject.wordpress.com/feed/?token=<removed>&format=rss"
    assert record._scrubbed_url("https://a.org/p?q=lean&api_key=k1&Session-Id=s1&x=1#sig=z") == \
        "https://a.org/p?q=lean&api_key=<removed>&Session-Id=<removed>&x=1"


def test_a_source_whose_address_is_not_committed_is_not_exported(tmp_path, monkeypatch, network, clock):
    """Xena asked at an address with a subscription code (a parameter name the manifest's
    scrubbing does not know), which its reply echoes in a self-link: the address is not the one
    in the committed config, so no file holds it (C-F-2, C-F-3)."""
    sources = Sources(xena_failures=0, xena_body=fixture("xena.xml").replace(
        b'href="https://xenaproject.wordpress.com/feed/"',
        b'href="https://xenaproject.wordpress.com/feed/?code=planted-subscription-code"'))
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "xena", "lean4-releases", answer=sources,
                                  xena="https://xenaproject.wordpress.com/feed/?code=planted-subscription-code")
    out, logs = tmp_path / "exported", []
    record.export_fixtures(folder, out, log=logs.append)
    assert sorted(p.name for p in out.iterdir()) == ["lean4-releases.json", "manifest.json"]
    assert b"planted-subscription-code" not in b"".join(files(out).values())
    assert "[export] left out: xena is not in the committed config/sources.yaml with the same settings (and keywords, " \
           "for a search)" in logs


@pytest.mark.usefixtures("cookies_kept")
def test_a_source_asked_with_a_run_set_cookie_is_exported(tmp_path, monkeypatch, feed_server, clock):
    """A cookie one feed set goes with the next request to the same host (a server on this
    machine). The run's jar started empty, so the server set that cookie in this run; the source
    is exported, and the search finds no cookie value in its file (Jin's ruling after round 1).
    The addresses are committed here, so only the cookie rule is tested."""
    config = write_config(tmp_path, "xena", "lean-blog", urls={"lean-blog": f"{feed_server}/a",
                                                               "xena": f"{feed_server}/b"})
    folder, _, _ = record_bundle(tmp_path, config, no_claude=True)
    assert [e["request"]["cookie"] for e in map(json.loads, (folder / "events.jsonl").read_text().splitlines())
            if e["event"] == "http"] == [False, True]
    monkeypatch.setattr(record, "_committed_config", config.read_bytes)
    record.export_fixtures(folder, tmp_path / "exported", log=quiet)
    assert sorted(p.name for p in (tmp_path / "exported").iterdir()) == ["lean-blog.xml", "manifest.json", "xena.xml"]
    assert record.find_secrets(tmp_path / "exported", {COOKIE}) == []
    assert COOKIE.encode() not in b"".join(files(tmp_path / "exported").values())


@pytest.mark.parametrize("case", ["redirect to another host", "redirect on the same host", "not read"])
def test_a_source_that_may_hold_private_or_unparsed_text_is_not_exported(tmp_path, monkeypatch, network, clock, case):
    """Refused: a source whose first reply came after a redirect, to another host or on the same
    host to a new address (such as a signed one, which the body can echo), or whose reply the run
    could not read (Hugging Face answering `[null]`)."""
    sources = Sources(xena_failures=0)
    source, words = {"redirect to another host": ("xena", "came after a redirect"),
                     "redirect on the same host": ("xena", "came after a redirect"),
                     "not read": ("hf-daily-papers", r"was not read in the run \(its report says error\)")}[case]

    def answer(request):
        host, path = urlsplit(request.url).hostname, urlsplit(request.url).path
        if case == "redirect to another host" and host == "xenaproject.wordpress.com":
            return 301, {"Location": "https://elsewhere.example.org/feed/"}, b""
        if case == "redirect on the same host" and path == "/feed/":
            return 302, {"Location": "https://xenaproject.wordpress.com/signed/?sig=planted-signature"}, b""
        if host == "elsewhere.example.org" or path == "/signed/":
            return 200, {}, fixture("xena.xml")
        if host == "huggingface.co":
            return 200, {}, b"[null]"  # a row the parser cannot read
        return sources(request)

    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "lean4-releases", "xena", source, answer=answer)
    logs = []
    record.export_fixtures(folder, tmp_path / "exported", log=logs.append)
    assert f"{source}." not in " ".join(p.name for p in (tmp_path / "exported").iterdir())
    assert any(re.fullmatch(rf"\[export\] left out: {source} {words}.*", line) for line in logs), logs
    with pytest.raises(record.BundleError, match=rf"refused: {source} {words}"):
        record.export_fixtures(folder, tmp_path / "again", [source], log=quiet)
    assert not (tmp_path / "again").exists()


def test_a_recording_with_an_authenticated_source_request_exports_nothing(tmp_path, monkeypatch, network, clock):
    """GitHub asked with a token: a cookie its reply set could go with any later request of the
    shared session, and a hop's authentication is not recorded, so nothing in the recording is
    exported (C2-F-4). Zulip's own authentication does not count: Zulip is never exported."""
    monkeypatch.setenv("GITHUB_TOKEN", PLANTED["GITHUB_TOKEN"])
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "lean-zulip", "xena", "lean4-releases")
    for sources in (None, ["xena"]):
        with pytest.raises(record.BundleError, match=r"refused: requests of lean4-releases carried authentication"):
            record.export_fixtures(folder, tmp_path / "exported", sources, log=quiet)
    assert not (tmp_path / "exported").exists()
    monkeypatch.delenv("GITHUB_TOKEN")
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "lean-zulip", "xena")  # Zulip asked with Basic
    record.export_fixtures(folder, tmp_path / "exported", log=quiet)
    assert sorted(p.name for p in (tmp_path / "exported").iterdir()) == ["manifest.json", "xena.xml"]


@pytest.mark.parametrize("change", ["repo", "arXiv query", "first keyword"])
def test_a_source_with_any_setting_other_than_committed_is_not_exported(tmp_path, monkeypatch, network, clock, change):
    """Only one setting differs from the committed config, one that changes the request: GitHub's
    repository, arXiv's query, or the first keyword Hacker News searches for (C2-F-3)."""
    source, old, new = {"repo": ("lean4-releases", "repo: leanprover/lean4", "repo: agda/agda"),
                        "arXiv query": ("arxiv-api", "abs:Mathlib", "abs:PrivateTopic"),
                        "first keyword": ("hackernews", "\n  - Lean 4\n", "\n  - Lean 5\n")}[change]
    config = write_config(tmp_path, source)
    text = config.read_text(encoding="utf-8")
    assert text.count(old) == 1
    config.write_text(text.replace(old, new), encoding="utf-8")
    network.answer = Sources()
    folder, _, _ = record_bundle(tmp_path, config, no_claude=True)
    with pytest.raises(record.BundleError, match=rf"refused: {source} is not in the committed config/sources.yaml "
                                                 r"with the same settings"):
        record.export_fixtures(folder, tmp_path / "exported", [source], log=quiet)
    assert not (tmp_path / "exported").exists()


def test_a_github_repository_search_exports_only_a_search_reply(tmp_path, monkeypatch, network, clock):
    """GitHub answers the repository search with 203 and a README lookup with 200: the source is
    read (`ok`), but a README is never exported as its fixture (C2-F-13)."""
    found = json.loads(fixture("lab-lean-repos.json"))
    for item in found["items"]:
        item["description"] = ""  # so the source looks up READMEs
    sources = Sources()

    def answer(request):
        url = urlsplit(request.url)
        if url.path == "/search/repositories":
            return 203, {}, json.dumps(found).encode()
        if url.path.endswith("/readme"):
            return 200, {}, b"# A repository\n\nWhat it holds."
        return sources(request)

    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "lab-lean-repos", "xena", answer=answer)
    paths = [json.loads(line)["request"]["url"] for line in (folder / "events.jsonl").read_text().splitlines()
             if json.loads(line)["event"] == "http"]
    assert any(p.endswith("/readme") for p in paths)
    with pytest.raises(record.BundleError, match="refused: lab-lean-repos has no reply of 200 with a body in the "
                                                 "recording from GitHub's repository search"):
        record.export_fixtures(folder, tmp_path / "exported", ["lab-lean-repos"], log=quiet)


def test_an_export_that_would_hold_a_credential_keeps_nothing(tmp_path, monkeypatch, network, clock):
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "xena")
    monkeypatch.setenv("GITHUB_TOKEN", "xenaproject")  # a credential that appears in Xena's reply
    with pytest.raises(record.BundleError, match="the export held a credential and was not kept: .*GITHUB_TOKEN in "
                                                 "xena.xml") as e:
        record.export_fixtures(folder, tmp_path / "exported", log=quiet)
    assert "xenaproject" not in str(e.value).split(": ", 1)[1].replace("GITHUB_TOKEN in", "")
    assert not (tmp_path / "exported").exists() and no_staging(tmp_path)


def test_the_export_refuses_and_writes_nothing(tmp_path, monkeypatch, network, clock):
    """Refused: an output folder in the code checkout (tests/fixtures included), in or around the
    bundle, inside a data folder (one holding seen.json or meta.json, its archive empty or not
    there yet), or that exists; a source named `manifest`, a Zulip source, one off the allowlist,
    not in the recording's config, or not read in the run; an unfinished bundle."""
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "xena", "lean-zulip", "tao-blog")
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "mine.txt").write_text("mine")
    data = tmp_path / "news-data-copy"
    (data / "archive").mkdir(parents=True)
    (data / "seen.json").write_text("{}\n")
    refusals = [
        (FIXTURES / "exported", None, "refused: .* overlaps"),
        (ROOT / "exported", None, "refused: .* overlaps"),
        (folder / "exported", None, "refused: .* overlaps"),
        (data / "archive", None, "refused: .* is inside a data folder"),
        (data / "archive" / "new", None, "refused: .* is inside a data folder"),
        (tmp_path / "taken", None, "already exists"),
        (tmp_path / "new", ["manifest"], "refused: manifest has the name of the export's manifest"),
        (tmp_path / "new", ["lean-zulip"], "refused: lean-zulip is a Zulip source, and Zulip fixtures stay synthetic"),
        (tmp_path / "new", ["xena", "no-such-source"], "refused: no-such-source is not in the recording's config"),
        (tmp_path / "new", ["tao-blog"], r"refused: tao-blog was not read in the run \(its report says error\)"),
    ]
    for out, sources, words in refusals:
        with pytest.raises(record.BundleError, match=words):
            record.export_fixtures(folder, out, sources, log=quiet)
    assert not (FIXTURES / "exported").exists() and not (ROOT / "exported").exists()
    assert not (folder / "exported").exists() and not (tmp_path / "new").exists()
    assert files(data) == {"seen.json": b"{}\n"} and list((data / "archive").iterdir()) == []
    assert files(tmp_path / "taken") == {"mine.txt": b"mine"} and no_staging(tmp_path)
    monkeypatch.delitem(record.EXPORT_KINDS, "feed")
    with pytest.raises(record.BundleError, match="refused: xena is of kind feed, which is not on the export allowlist"):
        record.export_fixtures(folder, tmp_path / "new", ["xena"], log=quiet)
    with pytest.raises(record.BundleError, match="no source in the recording can be exported"):
        record.export_fixtures(folder, tmp_path / "new", log=quiet)
    monkeypatch.undo()
    unfinished = shutil.copytree(folder, tmp_path / "unfinished")
    (unfinished / record.COMPLETE).unlink()
    with pytest.raises(record.BundleError, match="complete.json is missing"):
        record.export_fixtures(unfinished, tmp_path / "new", log=quiet)
    assert not (tmp_path / "new").exists()


GIT_CHECKOUT = (ROOT / ".git").exists() and shutil.which("git") is not None


@pytest.mark.skipif(not GIT_CHECKOUT, reason="the code is not a git checkout here")
def test_the_committed_config_is_read_from_git(monkeypatch, real_sleep, tmp_path):
    monkeypatch.undo()  # the real `_committed_config`, not the autouse stand-in
    monkeypatch.setattr(time, "sleep", REAL_SLEEP)
    committed = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:config/sources.yaml"], capture_output=True,
                               check=True).stdout
    assert record._committed_config() == committed
    monkeypatch.setattr(record, "ROOT", tmp_path)  # not a git checkout
    with pytest.raises(record.BundleError, match="the committed config/sources.yaml cannot be read"):
        record._committed_config()


def test_every_source_kind_is_exported_or_never_exported():
    """A new kind must be put on one side; each kind's extension is the one tests/fixtures uses."""
    assert set(record.EXPORT_KINDS) | set(record.NEVER_EXPORTED) == set(KINDS)
    assert not set(record.EXPORT_KINDS) & set(record.NEVER_EXPORTED) and record.NEVER_EXPORTED == ("zulip",)
    checked = 0
    for source in load_config().sources:
        if source.kind in record.EXPORT_KINDS:
            try:
                path = fixture_path(source.id)
            except FileNotFoundError:
                continue
            assert path.suffix == "." + record.EXPORT_KINDS[source.kind], source.id
            checked += 1
    assert checked > 20


def test_the_export_command_line(tmp_path, monkeypatch, network, clock, capsys, real_sleep):
    """In-process and as `python -m news.record`. The command run apart reads the committed config
    from git, so where the code is not a git checkout it refuses instead."""
    folder, _ = bundle_for_export(tmp_path, monkeypatch, network, "xena", "lean-zulip")
    assert record.main(["export", str(folder), "--out", str(tmp_path / "o")]) == 0
    assert "[export] 1 fixtures and manifest.json written to " in capsys.readouterr().out
    assert record.main(["export", str(folder), "--out", str(tmp_path / "o")]) == 2
    assert "already exists" in capsys.readouterr().err
    env = {k: v for k, v in os.environ.items() if k not in record.CREDENTIALS}
    found = subprocess.run([sys.executable, "-B", "-m", "news.record", "export", str(folder), "--out",
                            str(tmp_path / "p"), "--source", "lean-zulip"], cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=120)
    refused = "Zulip fixtures stay synthetic" if GIT_CHECKOUT else "the committed config/sources.yaml cannot be read"
    assert found.returncode == 2 and refused in found.stderr and not (tmp_path / "p").exists()
    found = subprocess.run([sys.executable, "-B", "-m", "news.record", "export", str(folder), "--out",
                            str(tmp_path / "p"), "--source", "xena"], cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=120)
    if GIT_CHECKOUT:
        assert found.returncode == 0, found.stderr
        assert sorted(p.name for p in (tmp_path / "p").iterdir()) == ["manifest.json", "xena.xml"]
    else:
        assert found.returncode == 2 and "the committed config/sources.yaml cannot be read" in found.stderr
    (tmp_path / "a-file").write_text("")
    assert record.main(["export", str(folder), "--out", str(tmp_path / "a-file" / "o")]) == 2  # C2-F-14
    assert "cannot be made" in capsys.readouterr().err
    meta_entry = json.loads((folder / "produced.json").read_text())["files"]["meta.json"]
    meta = json.loads((folder / "bodies" / meta_entry["sha256"]).read_bytes())
    meta["sources"] = 3
    body = dump_json(meta).encode()
    (folder / "bodies" / record._sha256(body)).write_bytes(body)
    produced = json.loads((folder / "produced.json").read_text())
    produced["files"]["meta.json"] = {"size": len(body), "sha256": record._sha256(body)}
    (folder / "produced.json").write_text(json.dumps(produced, indent=1) + "\n")
    record._write_complete(folder)
    assert record.main(["export", str(folder), "--out", str(tmp_path / "q")]) == 2
    assert "the recorded meta.json: its source reports are malformed" in capsys.readouterr().err
    assert not (tmp_path / "q").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_code_inside_another_repository_reads_no_committed_config(monkeypatch, real_sleep, tmp_path):
    """A copy of the code nested in another git repository is not a checkout of its own: git would
    find the outer repository's HEAD, so nothing is read (C2-F-6)."""
    monkeypatch.undo()  # the real `_committed_config`, not the autouse stand-in
    monkeypatch.setattr(time, "sleep", REAL_SLEEP)
    subprocess.run(["git", "init", "--quiet", str(tmp_path / "outer")], check=True)
    (tmp_path / "outer" / "copy").mkdir()
    monkeypatch.setattr(record, "ROOT", tmp_path / "outer" / "copy")
    with pytest.raises(record.BundleError, match="is not a git checkout of its own"):
        record._committed_config()
