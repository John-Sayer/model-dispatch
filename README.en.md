# model-dispatch

[中文](README.md)

One entry point for multiple OpenAI-compatible chat providers. Write a model as `provider:model` to pick the provider by prefix. API keys come only from environment variables. When the first provider fails, the client tries a fallback list. Thinking switches are translated to each provider's own parameter shape. Every call appends one metadata-only line to a local usage log, and three small commands report quota, balance and models.

It is aimed at developers who use several free or low-cost channels at the same time and do not want to maintain one client per vendor.

## Features

- **Prefix routing**: `zhipu:glm-4.6` goes to Zhipu, `openrouter:...` goes to OpenRouter, and a model without a prefix uses `default_provider`.
- **Keys are never stored by the library**: read from the process environment, or from the Windows user environment as a fallback.
- **Fallback**: on an error, try alternate models in order. `usage["_model"]` records the model that actually answered.
- **Adaptive thinking budget**: with thinking on, start at `thinking.start_tokens`; if the answer is cut off by length, double the cap and retry, up to `thinking.cap_tokens`.
- **Thinking adapters**: providers disagree on field names (`thinking`, `enable_thinking`, `thinking_mode`, `reasoning_effort`, ...). Pick a style in the config.
- **Direct or system proxy per provider**: direct by default, ignoring `HTTP_PROXY` and similar variables.
- **Adaptive pacing**: optional per-provider `rpm`; a 429 lowers the rate and waits, and steady success raises it again.
- **Local usage**: `quota` summarizes calls, failures and tokens per day. Message content is never logged.
- **Standard library only**: no requests, httpx or other runtime dependencies.

## Requirements

- Python 3.9 or newer.
- No third-party runtime dependencies; `requirements.txt` only contains a note.
- Optional: `pip install -e .` to install the package and get a `model-dispatch` command.

## Quick start

### 1. Create a config

From the repository root:

```powershell
Copy-Item config.example.json config.json
```

or:

```bash
cp config.example.json config.json
```

Edit `config.json`. At minimum, check `default_provider`, `base_url` and `api_key_env`. The example base URLs come from public provider documentation and may change; always check the official docs. Delete providers you do not use.

### 2. Set a key

Keys belong in environment variables, never in `config.json`.

Temporary, for the current PowerShell session:

```powershell
$env:ZHIPU_API_KEY = "your-key"
```

Permanent, as a user-level environment variable:

```powershell
setx ZHIPU_API_KEY "your-key"
```

On Windows the client also reads `HKEY_CURRENT_USER\Environment` when the process environment does not have the variable, so a new terminal is not required immediately after `setx`. On other platforms only the process environment is read.

### 3. Call from Python

```python
from model_dispatch import Dispatcher

dispatcher = Dispatcher.from_file("config.json")

text, usage = dispatcher.chat(
    "zhipu:glm-4.6",
    [{"role": "user", "content": "Explain prefix routing in three sentences"}],
    max_tokens=512,
    think=True,
)

print(text)
print(usage["_provider"], usage["_model"], usage.get("total_tokens"))
```

Without a prefix, the default provider is used:

```python
text, usage = dispatcher.chat("glm-4.6", messages)
```

One-shot helper (reads `config.json` from the current directory, or the path in `MODEL_DISPATCH_CONFIG`):

```python
from model_dispatch import chat

text, usage = chat("zhipu:glm-4.6", messages, think=True)
```

### 4. Command line

```powershell
python -m model_dispatch quota
python -m model_dispatch balance --provider siliconflow
python -m model_dispatch models --provider siliconflow --filter qwen
```

Global options go before the subcommand:

```powershell
python -m model_dispatch --config D:\work\config.json quota
python -m model_dispatch --log D:\work\usage.jsonl quota
python -m model_dispatch --debug balance
```

- `quota`: summarize today's usage log by provider.
- `balance`: query a provider balance; that provider must define `balance.path`.
- `models`: list model IDs from `/models`; `--filter` is a case-insensitive substring filter.
- `--config`: config path; defaults to `MODEL_DISPATCH_CONFIG`, then `config.json`.
- `--log`: log path; overrides `MODEL_DISPATCH_LOG` and `log_path`.
- `--debug`: print a full traceback on error; by default only a one-line message is printed.

A missing config or key produces a clear message and exit code 2, without a traceback:

```text
Error: provider zhipu has no usable key: environment variable ZHIPU_API_KEY is not set.
```

(The actual message is in Chinese.)

## Configuration

`config.example.json` is the full example. Fields:

| Field | Meaning |
|---|---|
| `default_provider` | Provider used when the model has no prefix; defaults to the first entry |
| `providers.<name>.base_url` | Root URL of the OpenAI-compatible API, e.g. `https://api.example.com/v1` |
| `providers.<name>.api_key_env` | Environment variable holding the key; empty means no auth (e.g. a local server) |
| `providers.<name>.use_system_proxy` | `true` uses the system proxy; default `false` goes direct and ignores proxy env vars |
| `providers.<name>.thinking_style` | How to send the thinking switch; see below. Default `none` |
| `providers.<name>.thinking_effort` | Optional; used by `thinking_type`, `reasoning_effort`, `openrouter_reasoning` when thinking is enabled |
| `providers.<name>.drop_temperature` | `true` omits `temperature` for models that reject it |
| `providers.<name>.rpm` | Starting requests per minute; omitted means no pacing |
| `providers.<name>.extra_headers` | Additional request headers, string to string |
| `providers.<name>.balance` | `path`, `fields`, `currency`; used by the `balance` command |
| `providers.<name>.models` | `path`, `query`; used by the `models` command |
| `thinking.start_tokens` | Initial output cap when thinking, default 16384 |
| `thinking.cap_tokens` | Highest cap after doubling, default 65536 |
| `timeout_seconds.default` | Request timeout, default 180 seconds |
| `timeout_seconds.thinking` | Request timeout with thinking, default 900 seconds |
| `retry.network_attempts` | Total attempts for network errors and 5xx, default 4 |
| `retry.backoff_seconds` | First retry delay; later delays double, default 3 |
| `retry.rate_limit_waits` | Maximum waits on 429, default 6; 0 disables waiting |
| `retry.rate_limit_sleep_seconds` | First 429 wait, default 30 |
| `retry.rate_limit_step_seconds` | Extra seconds added per subsequent 429, default 10 |
| `log_path` | Usage log path; relative paths are based on the config directory; empty or `null` disables logging |
| `user_agent` | Request User-Agent |

### Thinking styles

| `thinking_style` | Fields sent | Typical providers |
|---|---|---|
| `none` | No thinking field | Services without a switch |
| `enable_thinking` | `enable_thinking: true/false` | SiliconFlow, ModelScope Qwen-style APIs |
| `thinking_type` | `thinking: {"type": "enabled"/"disabled"}`, plus `effort` when thinking is on and it is configured | Zhipu, LongCat, SenseNova, Volcengine Ark, Kimi |
| `thinking_mode` | `thinking_mode: true/false` | InternLM |
| `reasoning_effort` | `reasoning_effort: "medium"/"none"` | Gemini's OpenAI-compatible endpoint |
| `openrouter_reasoning` | On: `reasoning: {"effort": "low"}`; off: `{"enabled": false}` | OpenRouter |
| `nvidia_template` | `chat_template_kwargs: {"enable_thinking": true/false}` | NVIDIA NIM |

These adapters reflect observed provider behavior and can change. If a field changes, edit the style in `config.json` or add a branch to `_build_body()` in `model_dispatch/client.py`.

## Prefixes and fallback

```python
text, usage = dispatcher.chat(
    "zhipu:glm-4.6",
    messages,
    fallback=[
        "sensenova:your-model",
        "nvidia:your-model",
        "siliconflow:Qwen/Qwen3-8B",
    ],
)
```

- The prefix must be a provider name in `providers`; an unknown `xxx:yyy` is treated as a model name for the default provider.
- Fallback runs only when the current model raises an error, in list order.
- With fallback, `usage` carries `_provider` and `_model` so callers know what actually answered.
- Do not enable fallback for evaluations that require one fixed model; consistency checks would be invalid.
- Each fallback attempt prints one line to stderr; pass `verbose=False` to silence it.

## Thinking budget

With `think=True`:

1. The first request uses the larger of the requested `max_tokens` and `thinking.start_tokens`.
2. If `finish_reason == "length"` and the cap is below `thinking.cap_tokens`, double it and retry.
3. At `cap_tokens`, return the last text even if truncated; there is no infinite loop.
4. Each attempt writes its own usage log line.

With `think=False`, providers that have a thinking style send an explicit "off" value so models that think by default do not silently spend tokens.

## Logging and quota

The log is a JSONL file at `log_path`, one object per line, metadata only:

| Field | Meaning |
|---|---|
| `time` | Local time to the second |
| `provider` | Provider name |
| `model` | Model name without prefix |
| `think` | Whether thinking was requested |
| `max_tokens` | Output cap for this attempt |
| `ok` | Success flag |
| `seconds` | Elapsed seconds |
| `prompt_tokens` / `completion_tokens` / `reasoning_tokens` | Token counts from the provider, or `null` |
| `finish_reason` | Provider finish reason |
| `error` | Error summary on failure, at most 300 characters |
| `caller` | Calling script filename, useful when several jobs share a log |

`quota` output:

```text
Today 2026-12-05  log /path/to/usage.jsonl

| provider | key | calls | failures | input tokens | output tokens |
|---|---|---|---|---|---|
| siliconflow | set | 12 | 0 | 3456 | 789 |
| zhipu | — | 0 | 0 | 0 | 0 |
```

The log is append-only and is not rotated automatically. Writing the log never breaks a model call.

## Safety and privacy

- Keys are never written to config, logs or exception text; errors mention only the environment variable name.
- The usage log contains no prompts, completions or response bodies.
- `config.json` and `logs/` are in `.gitignore`.
- Run `python tools/check_repo.py` before publishing; it looks for secrets, personal paths and private terms.
- For machine-specific rules, add `tools/private_patterns.local.txt` and `tools/terms.local.txt`; both are gitignored.

## Tests

```powershell
python -m compileall -q model_dispatch tests tools
python -m unittest discover -s tests -t . -v
python tools/check_repo.py
```

Tests use a fake transport and a monkeypatched `urllib` opener. They do not touch real APIs and need no keys. They cover routing, fallback, retries, 429 waits, missing keys, all thinking styles, the thinking budget, usage parsing, quota, balance/models, config validation, the HTTP request layer and the CLI error paths.

## Known limits

- Non-streaming `/chat/completions` and `/models` only; no SSE streaming, images or audio.
- No model discovery and no price/quota-aware routing; the caller chooses providers and fallback order.
- `balance` is provider-specific and available only where `balance` is configured.
- No log rotation or database; quota is a local, per-file summary.
- The module-level `chat()` caches a Dispatcher per config path; restart the process or create a new Dispatcher after editing the config.
- Proxy support is limited to "direct" or "system"; no per-provider custom proxy URL.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
