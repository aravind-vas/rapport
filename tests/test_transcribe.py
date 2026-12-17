"""Choosing and running a speech model. The GGUF library is faked; the local server is a real HTTP server."""
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS

import numpy as np
import pytest

from rapport import transcribe as T

SECOND = np.zeros(16000, dtype=np.float32)


@pytest.mark.parametrize("model,kind", [
    ("~/m/cohere-transcribe-2.0-nano-Q4_K_M.gguf", "gguf"), ("/x/NEW.GGUF", "gguf"),
    ("http://127.0.0.1:8000/v1#qwen3-asr", "server"), ("mlx-community/whisper-large-v3-turbo", "whisper"),
])
def test_engine_is_decided_by_the_name(model, kind):
    assert T.engine(model) == kind


@pytest.fixture
def gguf(monkeypatch, tmp_path):
    """A stand-in for transcribe_cpp whose model has whatever capabilities a test sets."""
    cfg = NS(kind="word", langs=("en",), limit_ms=0, roles={"asr"}, calls=[], closed=[], result=None)

    class Session:
        limits = NS(effective_max_audio_ms=0)
        def __enter__(self): self.limits = NS(effective_max_audio_ms=cfg.limit_ms); return self
        def __exit__(self, *a): return False
        def run(self, pcm, language=None, timestamps=None):
            cfg.calls.append((len(pcm), language, timestamps))
            return cfg.result

    class Model:
        def __init__(self, path):
            self.path, self.roles = path, cfg.roles
            self.capabilities = NS(languages=cfg.langs, max_timestamp_kind=cfg.kind)
        def session(self): return Session()
        def close(self): cfg.closed.append(self.path)

    fake = types.ModuleType("transcribe_cpp")
    fake.Model, fake.Role, fake.ModelLoadError = Model, NS(ASR="asr"), type("ModelLoadError", (Exception,), {})
    fake.native_version = lambda: "0"
    monkeypatch.setitem(sys.modules, "transcribe_cpp", fake)
    monkeypatch.setattr(T, "_loaded", None)
    cfg.path = tmp_path / "a.gguf"
    cfg.path.touch()
    return cfg


def result(words=(), segments=(), text="", language="en"):
    return NS(words=[NS(text=t, t0_ms=a, t1_ms=b) for t, a, b in words],
              segments=[NS(text=t, t0_ms=a, t1_ms=b) for t, a, b in segments], text=text, language=language)


def test_gguf_word_times(gguf):
    gguf.result = result(words=[(" hello", 100, 400), ("there ", 400, 900)], text="hello there")
    r = T.transcribe(SECOND, str(gguf.path), "en")
    assert r["words"][0] == {"word": "hello", "start": 0.1, "end": 0.4, "p": 1.0}
    assert gguf.calls == [(16000, "en", "word")]


def test_gguf_without_word_times_spreads_each_segment(gguf):
    gguf.kind = "segment"
    gguf.result = result(segments=[("one two", 0, 600)], text="one two")
    r = T.transcribe(SECOND, str(gguf.path))
    assert gguf.calls[0][2] == "auto"
    assert [(w["word"], round(w["start"], 2), round(w["end"], 2)) for w in r["words"]] == [("one", 0, 0.3), ("two", 0.3, 0.6)]


def test_gguf_with_text_only_still_gives_words(gguf):
    gguf.kind = "none"
    gguf.result = result(text="just text")
    words = T.transcribe(SECOND, str(gguf.path))["words"]
    assert [w["word"] for w in words] == ["just", "text"] and words[-1]["end"] == pytest.approx(1.0)


def test_long_audio_is_cut_at_a_quiet_point_and_times_stay_right(gguf):
    gguf.limit_ms = 10_000
    gguf.result = result(words=[("x", 0, 100)], text="x")
    audio = np.full(16000 * 15, 0.5, dtype=np.float32)
    audio[16000 * 9:16000 * 9 + 3200] = 0  # silence at 9.0-9.2 s
    r = T.transcribe(audio, str(gguf.path))
    assert len(gguf.calls) == 2 and sum(c[0] for c in gguf.calls) == len(audio)
    assert 9.0 <= r["words"][1]["start"] <= 9.2
    assert r["text"] == "x x"


def test_gguf_errors_say_what_to_do(gguf):
    with pytest.raises(RuntimeError, match="does not support the language 'hi'"):
        T.transcribe(SECOND, str(gguf.path), "hi")
    with pytest.raises(RuntimeError, match="not found"):
        T.transcribe(SECOND, "/nope/b.gguf")
    gguf.roles = {"vad"}
    T._loaded = None
    with pytest.raises(RuntimeError, match="not a speech-to-text model"):
        T.transcribe(SECOND, str(gguf.path))


def test_switching_models_frees_the_old_one(gguf, tmp_path):
    gguf.result = result(text="x")
    other = tmp_path / "b.gguf"
    other.touch()
    T.transcribe(SECOND, str(gguf.path)); T.transcribe(SECOND, str(gguf.path)); T.transcribe(SECOND, str(other))
    assert gguf.closed == [str(gguf.path)]


@pytest.fixture
def server():
    seen, state = [], NS(plain_only=False, redirect=False)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, body))
            if state.redirect:
                self.send_response(307); self.send_header("Location", "http://example.com/"); self.end_headers(); return
            verbose = b"verbose_json" in body
            if verbose and state.plain_only:
                self.send_response(400); self.end_headers(); return
            out = {"text": "hi you"}
            if verbose:
                out |= {"language": "en", "words": [{"word": "hi", "start": 0.0, "end": 0.2}, {"word": "you", "start": 0.2, "end": 0.5}]}
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(out).encode())

    httpd = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield NS(url=f"http://127.0.0.1:{httpd.server_port}/v1", seen=seen, state=state)
    httpd.shutdown()


def test_local_server(server):
    r = T.transcribe(SECOND, server.url + "#some-model", "en")
    path, body = server.seen[0]
    assert path == "/v1/audio/transcriptions" and b"some-model" in body and b"RIFF" in body
    assert [w["word"] for w in r["words"]] == ["hi", "you"] and r["words"][1]["end"] == 0.5


def test_server_without_timings(server):
    server.state.plain_only = True
    assert [w["word"] for w in T.transcribe(SECOND, server.url)["words"]] == ["hi", "you"]


def test_audio_never_leaves_the_mac(server):
    for url in ("https://api.openai.com/v1#whisper-1", "http://127.0.0.1.example.com/v1", "http://127.0.0.1@example.com/v1"):
        with pytest.raises(RuntimeError, match="must run on this Mac"):
            T.transcribe(SECOND, url)
    server.state.redirect = True
    with pytest.raises(RuntimeError, match="answered 307"):
        T.transcribe(SECOND, server.url)


def test_server_not_running():
    with pytest.raises(RuntimeError, match="Is it running"):
        T.transcribe(SECOND, "http://127.0.0.1:9/v1")


def test_models_on_offer(tmp_path, monkeypatch):
    monkeypatch.setattr(T.Path, "home", lambda: tmp_path / "home")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "new-asr.gguf").touch()
    offered = T.available_models(tmp_path, "/gone/old.gguf")
    assert offered[0] == {"id": "/gone/old.gguf", "label": "old.gguf (not installed)"}
    assert offered[1]["label"] == "new-asr (library)"
