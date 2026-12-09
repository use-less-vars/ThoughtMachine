"""Tests for ``payload_dump`` -- the opt-in LLM request-body capture.

Covers, per the operator's requirements:

(a) flag OFF creates no file and no directory, over three call shapes, and
    does *no* work at all (no serialization, no hashing, no filesystem);
(b) flag ON writes a parseable envelope with every documented key, a
    ``message_count`` that matches the body and a ``body_sha256`` that matches
    the stored body;
(c) BYTE EQUALITY (load-bearing): what the fake transport receives and what
    the dump stores are the *same* string -- the test serializes the recorded
    transport kwargs independently, with its own inline ``json.dumps``, so it
    would catch the dump storing anything but the body handed to the SDK;
(d) a write failure neither breaks the turn nor stays silent: the call returns
    normally and an ERROR record carrying ``PAYLOAD DUMP FAILED`` is emitted;
(e) two dumps in the same second produce two files, and a lexicographic
    listing is a chronological listing.

The dump is exercised through the real ``OpenAICompatibleProvider`` (fake SDK
clients at the documented seams -- ``client`` for sync, ``_async_client`` for
streaming), so the hook site itself is under test, not just the module.
"""

import asyncio
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from types import SimpleNamespace

from openai.types.chat import ChatCompletion
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.completion_usage import CompletionUsage

from thoughtmachine import payload_dump
from llm_providers.base import ProviderConfig
from llm_providers.openai_compatible import OpenAICompatibleProvider
from thoughtmachine.payload_dump import DISABLED, FAILURE_MARKER, PayloadDump

MODEL = 'gpt-4o-mini'
BASE_URL = 'https://api.example.com/v1'
MESSAGES = [{'role': 'user', 'content': 'read /tmp/x.txt'}]

ENVELOPE_KEYS = {
    'schema',
    'session_id',
    'workspace_id',
    'provider',
    'model',
    'base_url_host',
    'turn',
    'message_count',
    'body_sha256',
    'body',
    'body_is_json',
    'written_at',
}


# ---------------------------------------------------------------------------
# Fake SDK surfaces
# ---------------------------------------------------------------------------

def _completion(content='ok'):
    return ChatCompletion(
        id='resp-1',
        choices=[
            Choice(
                index=0,
                finish_reason='stop',
                message=ChatCompletionMessage(role='assistant', content=content),
            )
        ],
        created=0,
        model=MODEL,
        object='chat.completion',
        usage=CompletionUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


class _FakeSyncCompletions:
    """``client.chat.completions`` stand-in that records every ``create`` call."""

    def __init__(self, response):
        self._response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._response


class FakeSyncClient:
    def __init__(self, response=None):
        self.chat = SimpleNamespace(completions=_FakeSyncCompletions(response or _completion()))
        self.base_url = BASE_URL


class FakeStreamEmpty:
    """Async stream that yields nothing: the streaming hook site still runs."""

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def close(self):
        return None


class _FakeAsyncCompletions:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return FakeStreamEmpty()


class FakeAsyncClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_FakeAsyncCompletions())
        self.base_url = BASE_URL


def _sync_provider(sink, base_url=BASE_URL):
    provider = OpenAICompatibleProvider(
        ProviderConfig(api_key='sk-test', model=MODEL, timeout=5, base_url=base_url, payload_dump=sink)
    )
    client = FakeSyncClient()
    provider.client = client
    return provider, client


def _stream_provider(sink, base_url=BASE_URL):
    provider = OpenAICompatibleProvider(
        ProviderConfig(api_key='sk-test', model=MODEL, timeout=5, base_url=base_url,
                       max_retries=0, payload_dump=sink)
    )
    client = FakeAsyncClient()
    provider._async_client = client
    return provider, client


def _drain(provider):
    async def _run():
        return [event async for event in provider.stream_completion(messages=MESSAGES)]

    return asyncio.run(_run())


def _dump_files(root):
    found = []
    for dirpath, _dirnames, filenames in os.walk(str(root)):
        for name in filenames:
            found.append(os.path.join(dirpath, name))
    return sorted(found)


def _read_envelope(path):
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


def _live_sink(tmp_path, session_id='sess-1', workspace_id='ws-1'):
    return PayloadDump(
        enabled=True,
        workspace_root=str(tmp_path),
        session_id=session_id,
        workspace_id=workspace_id,
    )


class _NoWork(BaseException):
    """Escape hatch: ``dump()`` swallows ``Exception``, so a bug must not be one."""


# ---------------------------------------------------------------------------
# (a) flag OFF creates nothing, and does no work
# ---------------------------------------------------------------------------

def _off_sink(tmp_path):
    """The sink a caller gets for the same workspace with the flag unset."""
    config = SimpleNamespace(provider_config={}, workspace_path=str(tmp_path))
    return PayloadDump.for_agent(config, SimpleNamespace(session_id='sess-1', workspace_id='ws-1'))


def test_flag_off_creates_nothing_sync(tmp_path):
    sink = _off_sink(tmp_path)
    assert sink is DISABLED and sink.enabled is False
    provider, client = _sync_provider(sink)
    provider.chat_completion(messages=MESSAGES, tools=None)
    assert len(client.chat.completions.calls) == 1, 'the request must still go out'
    assert _dump_files(tmp_path) == []
    assert not (tmp_path / '.thoughtmachine').exists()


def test_flag_off_creates_nothing_stream(tmp_path):
    sink = _off_sink(tmp_path)
    provider, client = _stream_provider(sink)
    _drain(provider)
    assert len(client.chat.completions.calls) == 1, 'the request must still go out'
    assert _dump_files(tmp_path) == []
    assert not (tmp_path / '.thoughtmachine').exists()


def test_flag_off_creates_nothing_direct(tmp_path):
    sink = _off_sink(tmp_path)
    sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL, body={'messages': MESSAGES})
    assert _dump_files(tmp_path) == []
    assert not (tmp_path / '.thoughtmachine').exists()


def test_flag_off_does_no_work(tmp_path, monkeypatch):
    """Not merely 'no file': serialization, hashing and FS access never happen."""
    def _boom(*_args, **_kwargs):
        raise _NoWork('disabled dump did work')

    monkeypatch.setattr(payload_dump, '_serialize_body', _boom)
    monkeypatch.setattr(payload_dump, 'os', SimpleNamespace(**{
        name: _boom for name in ('makedirs', 'open', 'replace', 'unlink', 'chmod', 'close')
    }))
    monkeypatch.setattr(payload_dump, 'hashlib', SimpleNamespace(sha256=_boom))

    sink = _off_sink(tmp_path)
    provider, _client = _sync_provider(sink)
    provider.chat_completion(messages=MESSAGES, tools=None)
    stream_provider, _client2 = _stream_provider(sink)
    _drain(stream_provider)
    sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL, body={'messages': MESSAGES})
    assert _dump_files(tmp_path) == []


# ---------------------------------------------------------------------------
# (b) flag ON: envelope is complete and self-consistent
# ---------------------------------------------------------------------------

def test_flag_on_envelope_complete(tmp_path):
    sink = _live_sink(tmp_path)
    body = {'model': MODEL, 'messages': MESSAGES, 'temperature': 0.2}
    sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL, body=body, turn=3)

    files = _dump_files(tmp_path)
    assert len(files) == 1
    envelope = _read_envelope(files[0])

    assert set(envelope) == ENVELOPE_KEYS
    assert envelope['schema'] == 1
    assert envelope['session_id'] == 'sess-1'
    assert envelope['workspace_id'] == 'ws-1'
    assert envelope['provider'] == 'openai_compatible'
    assert envelope['model'] == MODEL
    # Host only: no scheme, no path.
    assert envelope['base_url_host'] == 'api.example.com'
    assert envelope['turn'] == 3
    assert envelope['message_count'] == len(MESSAGES)
    assert envelope['body_is_json'] is True
    assert isinstance(envelope['written_at'], str) and envelope['written_at']
    # body_sha256 is the digest of the stored body, byte for byte.
    assert envelope['body_sha256'] == hashlib.sha256(
        envelope['body'].encode('utf-8')
    ).hexdigest()
    assert json.loads(envelope['body']) == body


def test_non_json_body_stored_as_string_and_flagged(tmp_path):
    sink = _live_sink(tmp_path)
    circular = {}
    circular['self'] = circular  # json.dumps raises on this
    sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL, body=circular)

    envelope = _read_envelope(_dump_files(tmp_path)[0])
    assert envelope['body_is_json'] is False
    assert isinstance(envelope['body'], str) and envelope['body']
    assert envelope['body_sha256'] == hashlib.sha256(envelope['body'].encode('utf-8')).hexdigest()


# ---------------------------------------------------------------------------
# (c) BYTE EQUALITY (load-bearing)
# ---------------------------------------------------------------------------

def test_body_byte_equal_to_transport_payload(tmp_path):
    """The dump stores exactly the body the transport received.

    The transport is handed a *dict*; this test serializes that same dict with
    its own inline ``json.dumps`` call -- not with the module's serializer --
    so the assertion is on the string handed to the SDK, not on a
    re-rendering of it.
    """
    sink = _live_sink(tmp_path)
    provider, client = _sync_provider(sink)
    provider.chat_completion(messages=MESSAGES, tools=None)

    assert len(client.chat.completions.calls) == 1
    recorded = client.chat.completions.calls[0]
    expected = json.dumps(recorded, ensure_ascii=False, default=str)

    files = _dump_files(tmp_path)
    assert len(files) == 1
    envelope = _read_envelope(files[0])
    assert envelope['body'] == expected
    assert envelope['body_sha256'] == hashlib.sha256(expected.encode('utf-8')).hexdigest()
    assert envelope['message_count'] == len(recorded['messages'])
    assert envelope['model'] == recorded['model']


def test_stream_body_byte_equal_to_transport_payload(tmp_path):
    sink = _live_sink(tmp_path)
    provider, client = _stream_provider(sink)
    _drain(provider)

    assert len(client.chat.completions.calls) == 1
    recorded = client.chat.completions.calls[0]
    expected = json.dumps(recorded, ensure_ascii=False, default=str)

    files = _dump_files(tmp_path)
    assert len(files) == 1
    assert _read_envelope(files[0])['body'] == expected


# ---------------------------------------------------------------------------
# (d) failure: turn survives, marker logged
# ---------------------------------------------------------------------------

def test_failure_never_breaks_turn_and_logs_marker(tmp_path, caplog):
    blocker = tmp_path / 'not-a-directory'
    blocker.write_text('x', encoding='utf-8')  # makedirs() below must fail
    sink = PayloadDump(enabled=True, workspace_root=str(blocker), session_id='sess-42')

    provider, client = _sync_provider(sink)
    caplog.set_level(logging.ERROR, logger=payload_dump.logger.name)
    response = provider.chat_completion(messages=MESSAGES, tools=None)

    # The turn completed: the transport was called and a response came back.
    assert len(client.chat.completions.calls) == 1
    assert response.content == 'ok'

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    marked = [r for r in errors if FAILURE_MARKER in r.getMessage()]
    assert marked, f'expected an ERROR record carrying {FAILURE_MARKER!r}, got {[r.getMessage() for r in errors]}'
    assert marked[0].levelno == logging.ERROR
    assert 'sess-42' in marked[0].getMessage()
    # And nothing was written anywhere: the only file is the blocker itself.
    assert _dump_files(tmp_path) == [str(blocker)]
    assert not (tmp_path / '.thoughtmachine').exists()


# ---------------------------------------------------------------------------
# (e) same-second dumps: two files, chronological by name
# ---------------------------------------------------------------------------

def test_two_dumps_same_second_two_files(tmp_path, monkeypatch):
    frozen = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(payload_dump, '_utc_now', lambda: frozen)

    sink = _live_sink(tmp_path)
    sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL,
              body={'messages': MESSAGES}, turn=7)
    sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL,
              body={'messages': MESSAGES}, turn=7)

    files = _dump_files(tmp_path)
    assert len(files) == 2
    names = [os.path.basename(path) for path in files]
    assert names == ['20260102T030405Z-0007-1.json', '20260102T030405Z-0007.json']
    for path in files:
        assert _read_envelope(path)['schema'] == 1


def test_sequence_number_keeps_names_chronological(tmp_path, monkeypatch):
    stamps = iter([
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        datetime(2026, 1, 2, 3, 4, 10, tzinfo=timezone.utc),
        datetime(2026, 1, 2, 3, 4, 10, tzinfo=timezone.utc),
    ])
    monkeypatch.setattr(payload_dump, '_utc_now', lambda: next(stamps))

    sink = _live_sink(tmp_path)
    for _ in range(3):
        sink.dump(provider='openai_compatible', model=MODEL, base_url=BASE_URL,
                  body={'messages': MESSAGES})

    files = _dump_files(tmp_path)  # sorted() == lexicographic
    assert len(files) == 3
    envelopes = [_read_envelope(path) for path in files]
    assert [e['written_at'] for e in envelopes] == sorted(e['written_at'] for e in envelopes)
    assert [e['turn'] for e in envelopes] == [None, None, None]
    assert [os.path.basename(p) for p in files] == [
        '20260102T030405Z-0001.json',
        '20260102T030410Z-0002.json',
        '20260102T030410Z-0003.json',
    ]


# ---------------------------------------------------------------------------
# The flag itself
# ---------------------------------------------------------------------------

def test_flag_reads_provider_config_dump_payload(tmp_path):
    config = SimpleNamespace(provider_config={'dump_payload': True}, workspace_path=str(tmp_path))
    session = SimpleNamespace(session_id='sess-9', workspace_id='ws-9')
    sink = PayloadDump.for_agent(config, session)
    assert sink.enabled is True
    assert sink.workspace_root == str(tmp_path)
    assert sink.session_id == 'sess-9'
    assert sink.workspace_id == 'ws-9'


def test_flag_on_without_workspace_logs_marker(caplog):
    config = SimpleNamespace(provider_config={'dump_payload': True}, workspace_path=None)
    session = SimpleNamespace(session_id='sess-77', workspace_id='')
    caplog.set_level(logging.ERROR, logger=payload_dump.logger.name)
    sink = PayloadDump.for_agent(config, session)
    assert sink is DISABLED
    assert any(FAILURE_MARKER in r.getMessage() for r in caplog.records)


def test_provider_config_defaults_to_disabled_sink():
    config = ProviderConfig(api_key='sk-test', model=MODEL)
    assert config.payload_dump is DISABLED
