"""核心客户端：前缀路由、失败 fallback、思考参数适配和 usage 日志。"""

from __future__ import annotations

import datetime
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Mapping, Optional, Tuple

from .config import DispatchConfig, ProviderConfig
from .errors import ConfigError, DispatchError, MissingAPIKey, ProviderError
from .keys import resolve_api_key
from .usage import UsageLog, summarize

RATE_LIMIT_MARKERS = ("频繁", "rate limit", "too many requests", "-20048")


class _Pacer:
    """每个平台一个自适应限速器，同一进程内的线程共用。

    配置了 rpm 的平台按间隔排队；遇到限流（429）把速率降两成并清零连击，
    连续顺利 30 次后提速一成，最高到起始值的两倍。
    """

    def __init__(self, rates: Mapping[str, float]):
        self._start = {name: float(rate) for name, rate in rates.items()}
        self._rpm = dict(self._start)
        self._next: Dict[str, float] = {}
        self._ok: Dict[str, int] = {}
        self._lock = threading.Lock()

    def wait(self, provider: str) -> None:
        if provider not in self._rpm:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next.get(provider, 0.0))
            self._next[provider] = start + 60.0 / self._rpm[provider]
        delay = start - now
        if delay > 0:
            time.sleep(delay)

    def hit(self, provider: str, limited: bool) -> None:
        if provider not in self._rpm:
            return
        with self._lock:
            if limited:
                floor = min(5.0, self._start[provider])
                self._rpm[provider] = max(floor, self._rpm[provider] * 0.8)
                self._ok[provider] = 0
            else:
                count = self._ok.get(provider, 0) + 1
                self._ok[provider] = count
                if count % 30 == 0:
                    self._rpm[provider] = min(
                        self._start[provider] * 2, self._rpm[provider] * 1.1
                    )


class Dispatcher:
    """持有配置和日志的调用入口。

    典型用法::

        dispatcher = Dispatcher.from_file("config.json")
        text, usage = dispatcher.chat("zhipu:glm-4.6", messages, think=True)
    """

    def __init__(self, config, log_path=None, api_key_resolver=None):
        if isinstance(config, DispatchConfig):
            resolved = config
        elif isinstance(config, Mapping):
            resolved = DispatchConfig.from_dict(dict(config))
        else:
            raise ConfigError("Dispatcher 需要 DispatchConfig 或配置字典")
        self.config = resolved
        self._api_key = api_key_resolver or resolve_api_key
        self._log = UsageLog(
            log_path if log_path is not None else resolved.resolve_log_path()
        )
        rates = {
            name: provider.rpm
            for name, provider in resolved.providers.items()
            if provider.rpm
        }
        self._pacer = _Pacer(rates)
        self._direct_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({})
        )
        self._system_opener = urllib.request.build_opener()

    @classmethod
    def from_file(cls, path, log_path=None) -> "Dispatcher":
        return cls(DispatchConfig.from_file(path), log_path=log_path)

    # ------------------------------------------------------------------ 路由

    def split_model(self, model: str) -> Tuple[str, str]:
        """把 ``平台:模型`` 拆成 (平台, 模型)；不认识的模型名整串交给默认平台。"""
        if not isinstance(model, str) or not model.strip():
            raise DispatchError("模型名不能为空")
        prefix, separator, rest = model.partition(":")
        if separator and prefix in self.config.providers:
            if not rest:
                raise DispatchError(f"模型名 {model!r} 的前缀 {prefix!r} 后面没有模型名")
            return prefix, rest
        return self.config.default_provider, model

    def _provider(self, name: str) -> ProviderConfig:
        provider = self.config.providers.get(name)
        if provider is None:
            available = ", ".join(self.config.providers)
            raise ConfigError(f"未知平台 {name!r}；配置里的平台：{available}")
        return provider

    # ------------------------------------------------------------------ 调用

    def chat(
        self,
        model,
        messages,
        max_tokens=1024,
        temperature=0,
        think=False,
        fallback=None,
        verbose=True,
    ):
        """调用模型，返回 ``(文本, usage)``。

        fallback 是备选模型列表，按顺序尝试；usage 里会带 ``_provider`` 和
        ``_model``，标明实际使用的平台和模型。
        """
        if isinstance(fallback, str):
            fallback = [fallback]
        chain = [model] + list(fallback or [])
        _validate_generation(max_tokens, temperature)
        last: Optional[DispatchError] = None
        for index, candidate in enumerate(chain):
            try:
                content, usage = self._chat_one(
                    candidate, messages, max_tokens, temperature, bool(think)
                )
            except DispatchError as exc:
                last = exc
                if index + 1 < len(chain) and verbose:
                    print(
                        f"[model-dispatch] {candidate} 失败"
                        f"（{_short(str(exc))}），改用 {chain[index + 1]}",
                        file=sys.stderr,
                    )
                continue
            provider_name, _ = self.split_model(candidate)
            result = dict(usage)
            result["_provider"] = provider_name
            result["_model"] = candidate
            return content, result
        if last is not None:
            raise last
        raise DispatchError("没有可用的模型")

    def _chat_one(self, model, messages, max_tokens, temperature, think):
        provider_name, model_name = self.split_model(model)
        provider = self.config.providers[provider_name]

        _validate_generation(max_tokens, temperature)

        out_cap = (
            max(max_tokens, self.config.think_start_tokens) if think else max_tokens
        )
        network_attempt = 0
        rate_waits = 0

        while True:
            started = time.time()
            record = {
                "time": datetime.datetime.now().isoformat(timespec="seconds"),
                "provider": provider_name,
                "model": model_name,
                "think": bool(think),
                "max_tokens": out_cap,
                "ok": False,
                "seconds": 0.0,
                "prompt_tokens": None,
                "completion_tokens": None,
                "reasoning_tokens": None,
                "finish_reason": None,
                "error": None,
                "caller": _caller(),
            }
            try:
                self._pacer.wait(provider_name)
                body = _build_body(
                    provider, model_name, messages, out_cap, temperature, think
                )
                timeout = (
                    self.config.timeout_thinking
                    if think
                    else self.config.timeout_default
                )
                data = self.call(
                    provider_name, "/chat/completions", body, timeout=timeout
                )
                self._pacer.hit(provider_name, False)
                content, usage, finish_reason = _parse_completion(
                    provider_name, data
                )
                record.update(
                    ok=True,
                    seconds=round(time.time() - started, 2),
                    prompt_tokens=_optional_int(usage.get("prompt_tokens")),
                    completion_tokens=_optional_int(usage.get("completion_tokens")),
                    reasoning_tokens=_reasoning_tokens(usage),
                    finish_reason=finish_reason,
                )
                self._log.write(record)
                if (
                    think
                    and finish_reason == "length"
                    and out_cap < self.config.think_cap_tokens
                ):
                    out_cap = min(out_cap * 2, self.config.think_cap_tokens)
                    continue
                return content, usage
            except MissingAPIKey as exc:
                record.update(
                    ok=False,
                    seconds=round(time.time() - started, 2),
                    error=_truncate(str(exc), 300),
                )
                self._log.write(record)
                raise
            except ProviderError as exc:
                record.update(
                    ok=False,
                    seconds=round(time.time() - started, 2),
                    error=_truncate(str(exc), 300),
                )
                self._log.write(record)
                if _is_rate_limit(exc):
                    if rate_waits >= self.config.rate_limit_waits:
                        raise
                    self._pacer.hit(provider_name, True)
                    rate_waits += 1
                    time.sleep(
                        self.config.rate_limit_sleep_seconds
                        + (rate_waits - 1) * self.config.rate_limit_step_seconds
                    )
                    continue
                if _is_fatal_status(exc.status):
                    raise
                if network_attempt + 1 >= self.config.network_attempts:
                    raise
                time.sleep(self.config.backoff_seconds * (2 ** network_attempt))
                network_attempt += 1
            except DispatchError:
                raise

    # ------------------------------------------------------------ 底层 HTTP

    def call(self, provider: str, path: str, body=None, timeout=None):
        """向指定平台发一个请求并返回解析后的 JSON。"""
        config = self._provider(provider)
        url = config.base_url.rstrip("/") + "/" + str(path).lstrip("/")
        headers = {
            "User-Agent": self.config.user_agent,
            "Accept": "application/json",
        }
        for name, value in config.extra_headers:
            headers[name] = value
        if config.api_key_env:
            api_key = self._api_key(config.api_key_env)
            if not api_key:
                raise MissingAPIKey(provider, config.api_key_env)
            headers["Authorization"] = "Bearer " + api_key

        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(
            url,
            data=payload,
            headers=headers,
            method="POST" if payload is not None else "GET",
        )
        opener = self._system_opener if config.use_system_proxy else self._direct_opener
        wait = timeout if timeout is not None else self.config.timeout_default
        try:
            with opener.open(request, timeout=wait) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
            raise ProviderError(provider, detail, status=exc.code) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise ProviderError(provider, f"网络错误：{reason}") from None

        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            snippet = _truncate(raw[:300].decode("utf-8", "replace"), 300)
            raise ProviderError(
                provider, f"响应不是合法 JSON：{snippet}"
            ) from None

    # -------------------------------------------------------------- 命令支持

    def balance(self, provider=None):
        """查询余额，返回 ``(金额, 原始 data 字典)``。"""
        name = provider or self.config.default_provider
        config = self._provider(name)
        if config.balance is None:
            raise DispatchError(
                f"平台 {name} 没有配置 balance 查询；请在配置的该平台下添加 balance.path"
            )
        data = self.call(name, config.balance.path)
        node = data.get("data") if isinstance(data, dict) else None
        if not isinstance(node, dict):
            node = data
        if not isinstance(node, dict):
            raise ProviderError(name, "余额响应不是 JSON 对象")
        for field in config.balance.fields:
            if field in node:
                try:
                    amount = float(node[field])
                except (TypeError, ValueError):
                    continue
                return amount, node
        fields = ", ".join(config.balance.fields)
        raise DispatchError(f"平台 {name} 的余额响应里没有找到字段：{fields}")

    def models(self, provider=None, contains=None):
        """列出模型 ID；contains 为不区分大小写的子串过滤。"""
        name = provider or self.config.default_provider
        config = self._provider(name)
        path = config.models.path
        if config.models.query:
            query = urllib.parse.urlencode(list(config.models.query))
            path += ("&" if "?" in path else "?") + query
        data = self.call(name, path)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderError(name, "模型列表响应里没有 data 数组")
        result = []
        for item in items:
            if isinstance(item, dict):
                model_id = item.get("id") or item.get("name")
            elif isinstance(item, str):
                model_id = item
            else:
                model_id = None
            if model_id:
                result.append(str(model_id))
        if contains:
            needle = str(contains).casefold()
            result = [item for item in result if needle in item.casefold()]
        return result

    def usage_records(self, day=None) -> List[dict]:
        return self._log.records(day)

    def usage_summary(self, day=None) -> Dict[str, dict]:
        return summarize(self.usage_records(day))

    def quota_table(self, day=None) -> str:
        """按今天的 usage 日志生成 Markdown 表格。"""
        day = day or datetime.date.today()
        day_text = day.isoformat() if hasattr(day, "isoformat") else str(day)
        summary = self.usage_summary(day_text)
        names = list(self.config.providers)
        for name in summary:
            if name not in names:
                names.append(name)

        log_label = self._log.path or "（未配置，不记录）"
        lines = [
            f"今天 {day_text}　日志 {log_label}",
            "",
            "| 平台 | 密钥 | 今天调用 | 失败 | 输入 token | 输出 token |",
            "|---|---|---|---|---|---|",
        ]
        for name in names:
            provider = self.config.providers.get(name)
            key_state = self._key_state(provider) if provider else "—"
            row = summary.get(
                name,
                {
                    "calls": 0,
                    "failures": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                },
            )
            lines.append(
                f"| {name} | {key_state} | {row['calls']} | {row['failures']} | "
                f"{row['prompt_tokens']} | {row['completion_tokens']} |"
            )
        return "\n".join(lines)

    def _key_state(self, provider: ProviderConfig) -> str:
        if not provider.api_key_env:
            return "无需"
        return "已设" if self._api_key(provider.api_key_env) else "—"


def _validate_generation(max_tokens, temperature) -> None:
    if (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or max_tokens <= 0
    ):
        raise DispatchError("max_tokens 必须是正整数")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise DispatchError("temperature 必须是数字")


def _build_body(
    provider: ProviderConfig,
    model: str,
    messages,
    max_tokens: int,
    temperature,
    think: bool,
) -> dict:
    body = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if not provider.drop_temperature:
        body["temperature"] = temperature

    style = provider.thinking_style
    if style == "enable_thinking":
        body["enable_thinking"] = think
    elif style == "thinking_type":
        thinking = {"type": "enabled" if think else "disabled"}
        if think and provider.thinking_effort:
            thinking["effort"] = provider.thinking_effort
        body["thinking"] = thinking
    elif style == "thinking_mode":
        body["thinking_mode"] = think
    elif style == "reasoning_effort":
        body["reasoning_effort"] = (
            (provider.thinking_effort or "medium") if think else "none"
        )
    elif style == "openrouter_reasoning":
        body["reasoning"] = (
            {"effort": provider.thinking_effort or "low"}
            if think
            else {"enabled": False}
        )
    elif style == "nvidia_template":
        body["chat_template_kwargs"] = {"enable_thinking": think}
    elif style != "none":
        raise ConfigError(f"平台 {provider.name} 的 thinking_style 未实现：{style}")
    return body


def _parse_completion(provider: str, data) -> Tuple[str, dict, Optional[str]]:
    if not isinstance(data, dict):
        raise ProviderError(provider, "响应不是 JSON 对象")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderError(provider, "响应里没有 choices")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    message = choice.get("message")
    if not isinstance(message, dict):
        message = {}
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        content = "".join(parts)
    elif content is None:
        content = ""
    elif not isinstance(content, str):
        content = str(content)
    usage = data.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    return content, usage, choice.get("finish_reason")


def _reasoning_tokens(usage: dict) -> Optional[int]:
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        value = _optional_int(details.get("reasoning_tokens"))
        if value is not None:
            return value
    return _optional_int(usage.get("reasoning_tokens"))


def _optional_int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_rate_limit(error: ProviderError) -> bool:
    if error.status == 429:
        return True
    text = str(error.message or "").casefold()
    return any(marker in text for marker in RATE_LIMIT_MARKERS)


def _is_fatal_status(status: Optional[int]) -> bool:
    """4xx 里只有少数值得重试；鉴权、参数、路径错误直接交给 fallback。"""
    return (
        status is not None
        and 400 <= status < 500
        and status not in (408, 409, 425, 429)
    )


def _http_error_detail(error: urllib.error.HTTPError) -> str:
    try:
        raw = error.read()
    except Exception:
        return str(error.reason or error)
    text = " ".join(raw[:500].decode("utf-8", "ignore").split())
    return text or str(error.reason or error)


def _short(text: str, limit: int = 120) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _caller() -> str:
    argv0 = sys.argv[0] if sys.argv else ""
    return os.path.basename(argv0 or "")
