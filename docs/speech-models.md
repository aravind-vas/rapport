# Speech models

There is no single standard for speech-to-text models, so this fork supports the two routes most new ones arrive by.
Pick a model under **Activity & Settings → Speech model** (the `whisper_model` setting), then process a recording again
to compare.

| You have | Put this in the setting |
|---|---|
| A `.gguf` file made for [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp) (Cohere Transcribe, Parakeet, Qwen3-ASR, Whisper, Voxtral…) | Its path. Files in `<library>/models/` and in VoiceInk's folder are listed for you. |
| A server on this Mac with an OpenAI-style `/v1/audio/transcriptions` route | `http://127.0.0.1:PORT/v1#model-name` |
| An MLX Whisper model | Its Hugging Face id, after `uv pip install mlx-whisper` |

- Rapport asks a `.gguf` model what it can do. One without word times gets them estimated from its sentences, which
  makes click-to-seek and speaker labels a little less exact. One with a length limit is fed the recording in pieces,
  cut at quiet points.
- A GGUF file for a brand-new kind of model needs a transcribe-cpp release that knows it: raise the version in
  `pyproject.toml` and run `uv sync`. GGUF files made for other programs (llama.cpp, for example) will not load.
- Servers are only accepted on this Mac, so recordings never leave it.
