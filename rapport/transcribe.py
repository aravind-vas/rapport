"""Speech to text. Three engines behind one function; the `whisper_model` setting picks one (see `engine`)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit


class _Progress:
    """Stand-in for tqdm inside mlx_whisper.transcribe: turns its frame updates into a 0-1 callback."""

    def __init__(self, cb):
        self.cb = cb

    def tqdm(self, *args, total=None, **kwargs):
        outer = self

        class Bar:
            def __init__(bar):
                bar.n = 0

            def __enter__(bar):
                return bar

            def __exit__(bar, *a):
                return False

            def update(bar, n=1):
                bar.n += n
                if total and outer.cb:
                    outer.cb(min(1.0, bar.n / total))

            def close(bar):
                pass

        return Bar()


def engine(model: str) -> str:
    """Which engine runs `model`, decided by its name alone, so a new model needs a new setting and no new code:

    - "gguf":    a path to a .gguf file, run in this process by transcribe.cpp
    - "server":  http://127.0.0.1:PORT/v1#MODEL, any local server with an OpenAI-style /audio/transcriptions route
    - "whisper": anything else is a Hugging Face id for mlx-whisper (an optional install)
    """
    m = str(model).strip()
    if m.lower().endswith(".gguf"):
        return "gguf"
    if m.lower().startswith(("http://", "https://")):
        return "server"
    return "whisper"


def available_models(library_root: Path, current: str = "") -> list[dict]:
    """The models Settings can offer right now: GGUF files already on this Mac, Whisper if it is installed, and
    whatever is set at the moment. A .gguf dropped into <library>/models shows up here."""
    from importlib.util import find_spec

    out: list[dict] = []
    voiceink = Path.home() / "Library/Application Support/com.prakashjoshipax.VoiceInk/TranscribeCpp"
    for folder, where in ((Path(library_root) / "models", "library"), (voiceink, "VoiceInk")):
        try:
            files = sorted(p for p in folder.rglob("*.gguf") if not p.name.startswith("."))
        except OSError:
            files = []
        out += [{"id": str(p), "label": f"{p.stem} ({where})"} for p in files]
    if find_spec("mlx_whisper"):
        out += [{"id": i, "label": f"Whisper {name}"} for i, name in WHISPER_MODELS]
    if current and current not in {m["id"] for m in out}:
        tail = current.rstrip("/").split("/")[-1].split("#")[-1] or current
        missing = engine(current) == "gguf" and not Path(current).expanduser().is_file()
        missing = missing or (engine(current) == "whisper" and not find_spec("mlx_whisper"))
        out.insert(0, {"id": current, "label": f"{tail} ({'not installed' if missing else 'current'})"})
    return out


WHISPER_MODELS = [
    ("mlx-community/whisper-large-v3-turbo", "large-v3-turbo"),
    ("mlx-community/whisper-large-v3-mlx", "large-v3 (slower, slightly better)"),
    ("mlx-community/whisper-medium-mlx", "medium"),
    ("mlx-community/whisper-small-mlx", "small (fast)"),
    ("mlx-community/whisper-base-mlx", "base (fastest)"),
]


# ---- timings: the rest of Rapport needs words with times, and not every model gives them -----------------

def _spread(text: str, start: float, end: float) -> list[dict]:
    """Share a stretch of time among its words by length, for a model that only times whole segments."""
    parts = text.split()
    total = sum(len(p) for p in parts)
    out, t = [], start
    for p in parts:
        step = (end - start) * len(p) / total
        out.append({"word": p, "start": t, "end": t + step, "p": 1.0})
        t += step
    return out


def _words(words, segments, text: str, duration: float) -> list[dict]:
    """The best timing available: real word times, else spread inside each segment, else across the recording."""
    out = [{"word": w.strip(), "start": float(a), "end": float(b), "p": 1.0} for w, a, b in words if w and w.strip()]
    if out:
        return out
    for seg_text, a, b in segments:
        out += _spread(seg_text or "", float(a), float(b))
    return out or _spread(text or "", 0.0, duration)


# ---- .gguf files, through transcribe.cpp ------------------------------------------------------------------

_loaded: tuple[str, object] | None = None  # one model at a time: switching must not leave the old one in memory


def _load_gguf(path: str):
    global _loaded
    import transcribe_cpp

    if _loaded and _loaded[0] == path:
        return _loaded[1]
    if not Path(path).is_file():
        raise RuntimeError(f"Speech model not found: {path}. Choose another under Activity & Settings.")
    if _loaded:
        old, _loaded = _loaded[1], None
        old.close()
    try:
        model = transcribe_cpp.Model(path)
    except transcribe_cpp.ModelLoadError as e:
        raise RuntimeError(
            f"{Path(path).name} could not be loaded ({e}). If the model is newer than transcribe-cpp "
            f"{transcribe_cpp.native_version()}, raise that version in pyproject.toml and run `uv sync`.") from e
    _loaded = (path, model)
    return model


def _chunks(pcm, limit: int) -> list[tuple[int, int]]:
    """Cut audio a model cannot take in one go, at the quietest 0.1 s in the last fifth of each piece."""
    import numpy as np

    if limit <= 0 or len(pcm) <= limit:
        return [(0, len(pcm))]
    frame, out, start = 1600, [], 0
    while len(pcm) - start > limit:
        lo = start + int(limit * 0.8)
        n = (start + limit - lo) // frame
        cut = start + limit
        if n > 0:
            energy = np.square(pcm[lo:lo + n * frame].reshape(n, frame)).mean(axis=1)
            cut = lo + int(energy.argmin()) * frame + frame // 2
        out.append((start, cut))
        start = cut
    return out + [(start, len(pcm))]


def _transcribe_gguf(audio, model: str, language: str | None, on_progress=None) -> dict:
    import numpy as np
    import transcribe_cpp

    m = _load_gguf(str(Path(model).expanduser()))
    if transcribe_cpp.Role.ASR not in m.roles:
        raise RuntimeError(f"{Path(model).name} is not a speech-to-text model.")
    caps = m.capabilities
    known = {c.lower() for c in caps.languages}
    if language and known and language.lower() not in known:
        raise RuntimeError(f"{Path(model).name} does not support the language '{language}'. "
                           f"It supports: {', '.join(sorted(known))}.")
    detail = "word" if caps.max_timestamp_kind in ("word", "token") else "auto"
    pcm = np.asarray(audio, dtype=np.float32)
    words, texts, heard = [], [], None
    if on_progress:
        on_progress(0.0)
    with m.session() as session:
        for a, b in _chunks(pcm, session.limits.effective_max_audio_ms * 16):
            r = session.run(pcm[a:b], language=language, timestamps=detail)
            t0 = a / 16000.0
            for w in _words([(w.text, w.t0_ms / 1000, w.t1_ms / 1000) for w in r.words],
                            [(s.text, s.t0_ms / 1000, s.t1_ms / 1000) for s in r.segments], r.text, (b - a) / 16000.0):
                words.append({**w, "start": w["start"] + t0, "end": w["end"] + t0})
            texts.append((r.text or "").strip())
            heard = heard or r.language or None
            if on_progress:
                on_progress(b / len(pcm))
    return {"language": language or heard, "text": " ".join(t for t in texts if t), "words": words}


# ---- local servers with an OpenAI-style route --------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _transcribe_server(audio, model: str, language: str | None, on_progress=None) -> dict:
    """POST the recording to BASE/audio/transcriptions, where `model` is BASE#NAME. Only a server on this Mac is
    accepted, with no proxy and no redirects, because recordings are not supposed to leave it."""
    import io

    import soundfile as sf

    url = urlsplit(model.strip())
    if url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError("The speech server must run on this Mac (http://127.0.0.1:PORT/v1#MODEL), "
                           "so that recordings never leave it.")
    endpoint = urlunsplit((url.scheme, url.netloc, url.path.rstrip("/") + "/audio/transcriptions", "", ""))
    wav = io.BytesIO()
    sf.write(wav, audio, 16000, format="WAV", subtype="PCM_16")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def ask(fields: list[tuple[str, str]]) -> dict:
        mark = uuid.uuid4().hex
        body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields)
        body += (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                 f"Content-Type: audio/wav\r\n\r\n").encode() + wav.getvalue() + f"\r\n--{mark}--\r\n".encode()
        req = urllib.request.Request(endpoint, data=body, headers={"Content-Type": f"multipart/form-data; boundary={mark}"})
        with opener.open(req, timeout=3600) as resp:
            return json.loads(resp.read())

    base = [("model", unquote(url.fragment))] if url.fragment else []
    if language:
        base.append(("language", language))
    if on_progress:
        on_progress(0.0)
    try:
        try:
            r = ask(base + [("response_format", "verbose_json"), ("timestamp_granularities[]", "word"),
                            ("timestamp_granularities[]", "segment")])
        except urllib.error.HTTPError as e:
            if e.code not in (400, 422):
                raise
            r = ask(base + [("response_format", "json")])  # a server or model without timings
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"The speech server answered {e.code}: {e.read(300).decode(errors='replace')}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"No speech server at {endpoint} ({e.reason}). Is it running?") from e
    if on_progress:
        on_progress(1.0)
    text = (r.get("text") or "").strip()
    words = _words([(w.get("word"), w["start"], w["end"]) for w in r.get("words") or []],
                   [(s.get("text"), s["start"], s["end"]) for s in r.get("segments") or []], text, len(audio) / 16000.0)
    return {"language": language or r.get("language"), "text": text, "words": words}


def transcribe(audio, model: str, language: str | None = None, on_progress=None) -> dict:
    """`audio` is a 16 kHz mono float32 numpy array. `on_progress(frac)` is called as the model advances.
    Every engine answers with {"language", "text", "words": [{"word", "start", "end", "p"}]}, times in seconds."""
    kind = engine(model)
    if kind == "gguf":
        return _transcribe_gguf(audio, model, language, on_progress)
    if kind == "server":
        return _transcribe_server(audio, model, language, on_progress)
    return _transcribe_whisper(audio, model, language, on_progress)


def _transcribe_whisper(audio, model: str, language: str | None = None, on_progress=None) -> dict:
    try:
        import mlx_whisper  # noqa: F401
    except ImportError as e:
        raise RuntimeError("Whisper is not installed in this copy of Rapport. Choose another speech model under "
                           "Activity & Settings, or run `uv pip install mlx-whisper`.") from e

    import sys

    import mlx_whisper

    mwt = sys.modules["mlx_whisper.transcribe"]  # the package re-exports a function of the same name; we need the module

    opts = {}
    if language:
        opts["language"] = language
    saved = mwt.tqdm
    mwt.tqdm = _Progress(on_progress)  # single worker process: safe to swap for the duration of the call
    try:
        result = mlx_whisper.transcribe(
            audio if not isinstance(audio, Path) else str(audio),
            path_or_hf_repo=model,
            word_timestamps=True,
            condition_on_previous_text=False,  # fewer repetition loops on long files
            hallucination_silence_threshold=2.0,
            verbose=None,
            **opts,
        )
    finally:
        mwt.tqdm = saved
    words: list[dict] = []
    for seg in result.get("segments", []):
        ws = seg.get("words") or []
        if ws:
            for w in ws:
                text = (w.get("word") or "").strip()
                if not text:
                    continue
                words.append({"word": text, "start": float(w["start"]), "end": float(w["end"]), "p": float(w.get("probability", 1.0))})
        else:
            text = (seg.get("text") or "").strip()
            if text:
                words.append({"word": text, "start": float(seg["start"]), "end": float(seg["end"]), "p": 1.0})
    return {"language": result.get("language"), "text": (result.get("text") or "").strip(), "words": words}
