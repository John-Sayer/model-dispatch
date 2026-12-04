import datetime
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from model_dispatch import (  # noqa: E402
    ConfigError,
    DispatchError,
    Dispatcher,
    MissingAPIKey,
    ProviderError,
)
from model_dispatch.config import DispatchConfig  # noqa: E402
from tests.fake_transport import FakeTransport  # noqa: E402

USER = [{"role": "user", "content": "hi"}]


def completion(content="ok", finish_reason="stop", usage=None):
    if usage is None:
        usage = {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        }
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": usage,
    }


class FakeDispatcher(Dispatcher):
    """把 HTTP 调用换成 FakeTransport，其余逻辑走真实实现。"""

    def __init__(self, config, transport, log_path=None):
        super().__init__(config, log_path=log_path)
        self.transport = transport

    def call(self, provider, path, body=None, timeout=None):
        return self.transport(self, provider, path, body, timeout)


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(
            os.environ,
            {
                "MD_ALPHA_KEY": "alpha-key",
                "MD_BETA_KEY": "beta-key",
                "MODEL_DISPATCH_LOG": "",
                "MODEL_DISPATCH_CONFIG": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.log_path = os.path.join(self.tmp.name, "usage.jsonl")
        self.transport = FakeTransport()
        self.config = self.make_config()

    def make_config(self, log_path=None):
        return {
            "default_provider": "alpha",
            "providers": {
                "alpha": {
                    "base_url": "https://alpha.example/v1",
                    "api_key_env": "MD_ALPHA_KEY",
                    "thinking_style": "enable_thinking",
                    "balance": {
                        "path": "/user/info",
                        "fields": ["totalBalance", "balance"],
                        "currency": "CNY",
                    },
                    "models": {
                        "path": "/models",
                        "query": {"type": "text", "sub_type": "chat"},
                    },
                },
                "beta": {
                    "base_url": "https://beta.example/v1",
                    "api_key_env": "MD_BETA_KEY",
                    "thinking_style": "thinking_type",
                    "thinking_effort": "low",
                },
            },
            "thinking": {"start_tokens": 256, "cap_tokens": 1024},
            "timeout_seconds": {"default": 5, "thinking": 5},
            "retry": {
                "network_attempts": 2,
                "backoff_seconds": 0,
                "rate_limit_waits": 1,
                "rate_limit_sleep_seconds": 0,
                "rate_limit_step_seconds": 0,
            },
            "log_path": self.log_path if log_path is None else log_path,
        }

    def dispatcher(self, config=None):
        return FakeDispatcher(config or self.config, self.transport)


class RoutingTests(BaseCase):
    def test_prefix_routes_to_named_provider(self):
        self.transport.queue(completion("from beta"))
        dispatcher = self.dispatcher()

        text, usage = dispatcher.chat("beta:beta-model", USER, max_tokens=16)

        self.assertEqual("from beta", text)
        call = self.transport.calls[0]
        self.assertEqual("beta", call["provider"])
        self.assertEqual("/chat/completions", call["path"])
        self.assertEqual("beta-model", call["body"]["model"])
        self.assertEqual("beta", usage["_provider"])
        self.assertEqual("beta:beta-model", usage["_model"])

    def test_unprefixed_uses_default_provider(self):
        self.transport.queue(completion("from alpha"))
        dispatcher = self.dispatcher()

        text, _ = dispatcher.chat("plain-model", USER, max_tokens=16)

        self.assertEqual("from alpha", text)
        call = self.transport.calls[0]
        self.assertEqual("alpha", call["provider"])
        self.assertEqual("plain-model", call["body"]["model"])
        self.assertIs(False, call["body"]["enable_thinking"])

    def test_unknown_prefix_is_part_of_model_name(self):
        self.transport.queue(completion())
        dispatcher = self.dispatcher()

        dispatcher.chat("other:model", USER, max_tokens=16)

        self.assertEqual("other:model", self.transport.calls[0]["body"]["model"])

    def test_empty_model_is_rejected(self):
        dispatcher = self.dispatcher()
        with self.assertRaises(DispatchError):
            dispatcher.chat("", USER)
        self.assertEqual([], self.transport.calls)


class FallbackTests(BaseCase):
    def test_fallback_after_fatal_error(self):
        self.transport.queue(ProviderError("alpha", "bad key", status=401))
        self.transport.queue(completion("fallback"))
        dispatcher = self.dispatcher()

        text, usage = dispatcher.chat(
            "alpha:m", USER, max_tokens=8, fallback=["beta:bm"], verbose=False
        )

        self.assertEqual("fallback", text)
        self.assertEqual("beta", usage["_provider"])
        self.assertEqual("beta:bm", usage["_model"])
        self.assertEqual(2, len(self.transport.calls))

    def test_fallback_exhausted_raises_last_error(self):
        self.transport.queue(ProviderError("alpha", "alpha bad key", status=401))
        self.transport.queue(ProviderError("beta", "beta forbidden", status=403))
        dispatcher = self.dispatcher()

        with self.assertRaises(ProviderError) as caught:
            dispatcher.chat("alpha:m", USER, fallback=["beta:bm"], verbose=False)

        self.assertIn("beta", str(caught.exception))
        self.assertIn("403", str(caught.exception))

    def test_retry_on_server_error(self):
        self.transport.queue(ProviderError("alpha", "temporary", status=500))
        self.transport.queue(completion("after retry"))
        dispatcher = self.dispatcher()

        text, _ = dispatcher.chat("alpha:m", USER, max_tokens=8)

        self.assertEqual("after retry", text)
        self.assertEqual(2, len(self.transport.calls))

    def test_rate_limit_waits_then_succeeds(self):
        self.transport.queue(ProviderError("alpha", "slow down", status=429))
        self.transport.queue(completion("after wait"))
        dispatcher = self.dispatcher()

        text, _ = dispatcher.chat("alpha:m", USER, max_tokens=8)

        self.assertEqual("after wait", text)
        self.assertEqual(2, len(self.transport.calls))

    def test_single_fallback_string_is_accepted(self):
        self.transport.queue(ProviderError("alpha", "bad key", status=401))
        self.transport.queue(completion("beta ok"))
        dispatcher = self.dispatcher()

        text, usage = dispatcher.chat(
            "alpha:m", USER, fallback="beta:bm", verbose=False
        )

        self.assertEqual("beta ok", text)
        self.assertEqual("beta:bm", usage["_model"])

    def test_missing_key_uses_fallback(self):
        self.config["providers"]["alpha"]["api_key_env"] = "MD_KEY_NOT_SET_12345"
        self.transport.queue(completion("beta ok"))
        real_call = Dispatcher.call
        transport = self.transport

        def dispatch(dispatcher, provider, path, body=None, timeout=None):
            if provider == "beta":
                return transport(dispatcher, provider, path, body, timeout)
            return real_call(dispatcher, provider, path, body, timeout)

        with mock.patch.object(Dispatcher, "call", dispatch):
            dispatcher = Dispatcher(self.config, log_path=self.log_path)
            text, usage = dispatcher.chat(
                "alpha:m", USER, fallback=["beta:bm"], verbose=False
            )

        self.assertEqual("beta ok", text)
        self.assertEqual("beta:bm", usage["_model"])
        self.assertEqual(1, len(transport.calls))
        self.assertEqual("beta", transport.calls[0]["provider"])

    def test_missing_key_message_is_clear(self):
        self.config["providers"]["alpha"]["api_key_env"] = "MD_KEY_NOT_SET_12345"
        dispatcher = Dispatcher(self.config, log_path=self.log_path)

        with self.assertRaises(MissingAPIKey) as caught:
            dispatcher.chat("alpha:m", USER)

        message = str(caught.exception)
        self.assertIn("MD_KEY_NOT_SET_12345", message)
        self.assertIn("alpha", message)
        records = dispatcher.usage_records()
        self.assertEqual(1, len(records))
        self.assertFalse(records[0]["ok"])


class ThinkingTests(BaseCase):
    def _body(self, style, think, max_tokens=16, **provider_extra):
        config = self.make_config()
        config["providers"]["alpha"].update({"thinking_style": style})
        config["providers"]["alpha"].update(provider_extra)
        self.transport.queue(completion())
        dispatcher = self.dispatcher(config)
        dispatcher.chat("alpha:test-model", USER, max_tokens=max_tokens, think=think)
        return self.transport.calls[-1]["body"]

    def test_enable_thinking_style(self):
        self.assertIs(True, self._body("enable_thinking", True)["enable_thinking"])
        self.assertIs(False, self._body("enable_thinking", False)["enable_thinking"])

    def test_thinking_type_style_with_effort(self):
        body = self._body("thinking_type", True, thinking_effort="low")
        self.assertEqual({"type": "enabled", "effort": "low"}, body["thinking"])
        body = self._body("thinking_type", False, thinking_effort="low")
        self.assertEqual({"type": "disabled"}, body["thinking"])

    def test_thinking_mode_style(self):
        self.assertIs(True, self._body("thinking_mode", True)["thinking_mode"])
        self.assertIs(False, self._body("thinking_mode", False)["thinking_mode"])

    def test_reasoning_effort_style(self):
        self.assertEqual(
            "medium", self._body("reasoning_effort", True)["reasoning_effort"]
        )
        self.assertEqual(
            "none", self._body("reasoning_effort", False)["reasoning_effort"]
        )

    def test_openrouter_style(self):
        self.assertEqual(
            {"effort": "low"}, self._body("openrouter_reasoning", True)["reasoning"]
        )
        self.assertEqual(
            {"enabled": False},
            self._body("openrouter_reasoning", False)["reasoning"],
        )

    def test_nvidia_template_style(self):
        self.assertEqual(
            {"enable_thinking": True},
            self._body("nvidia_template", True)["chat_template_kwargs"],
        )
        self.assertEqual(
            {"enable_thinking": False},
            self._body("nvidia_template", False)["chat_template_kwargs"],
        )

    def test_none_style_sends_no_thinking_parameters(self):
        body = self._body("none", True)
        for key in (
            "thinking",
            "enable_thinking",
            "thinking_mode",
            "reasoning_effort",
            "reasoning",
            "chat_template_kwargs",
        ):
            self.assertNotIn(key, body)

    def test_drop_temperature(self):
        body = self._body("none", False, drop_temperature=True)
        self.assertNotIn("temperature", body)
        body = self._body("none", False)
        self.assertEqual(0, body["temperature"])

    def test_think_budget_doubles_until_answer_fits(self):
        self.transport.queue(completion("first", finish_reason="length"))
        self.transport.queue(completion("second", finish_reason="stop"))
        dispatcher = self.dispatcher()

        text, _ = dispatcher.chat("alpha:m", USER, max_tokens=100, think=True)

        self.assertEqual("second", text)
        caps = [call["body"]["max_tokens"] for call in self.transport.calls]
        self.assertEqual([256, 512], caps)

    def test_think_budget_stops_at_cap(self):
        config = self.make_config()
        config["thinking"] = {"start_tokens": 256, "cap_tokens": 256}
        self.transport.queue(completion("truncated", finish_reason="length"))
        dispatcher = self.dispatcher(config)

        text, _ = dispatcher.chat("alpha:m", USER, max_tokens=100, think=True)

        self.assertEqual("truncated", text)
        self.assertEqual(1, len(self.transport.calls))


class UsageTests(BaseCase):
    def test_usage_is_returned_and_logged(self):
        usage = {
            "prompt_tokens": 12,
            "completion_tokens": 7,
            "total_tokens": 19,
            "completion_tokens_details": {"reasoning_tokens": 3},
        }
        self.transport.queue(completion("ok", usage=usage))
        dispatcher = self.dispatcher()

        text, returned = dispatcher.chat("alpha:m", USER, max_tokens=8)

        self.assertEqual("ok", text)
        self.assertEqual(12, returned["prompt_tokens"])
        self.assertEqual(3, returned["completion_tokens_details"]["reasoning_tokens"])
        records = dispatcher.usage_records()
        self.assertEqual(1, len(records))
        record = records[0]
        self.assertTrue(record["ok"])
        self.assertEqual("alpha", record["provider"])
        self.assertEqual("m", record["model"])
        self.assertEqual(12, record["prompt_tokens"])
        self.assertEqual(7, record["completion_tokens"])
        self.assertEqual(3, record["reasoning_tokens"])
        self.assertEqual("stop", record["finish_reason"])

    def test_quota_table_counts_calls_and_tokens(self):
        self.transport.queue(
            completion(usage={"prompt_tokens": 10, "completion_tokens": 5})
        )
        self.transport.queue(ProviderError("beta", "bad key", status=401))
        dispatcher = self.dispatcher()
        dispatcher.chat("alpha:m", USER, max_tokens=8)
        with self.assertRaises(ProviderError):
            dispatcher.chat("beta:m", USER, max_tokens=8)

        table = dispatcher.quota_table()

        self.assertIn("| alpha | 已设 | 1 | 0 | 10 | 5 |", table)
        self.assertIn("| beta | 已设 | 1 | 1 | 0 | 0 |", table)

    def test_quota_table_marks_missing_key(self):
        self.config["providers"]["beta"]["api_key_env"] = "MD_KEY_NOT_SET_12345"
        dispatcher = self.dispatcher()

        table = dispatcher.quota_table()

        self.assertIn("| beta | — | 0 | 0 | 0 | 0 |", table)

    def test_log_env_overrides_config(self):
        override = os.path.join(self.tmp.name, "override.jsonl")
        self.transport.queue(completion())
        with mock.patch.dict(os.environ, {"MODEL_DISPATCH_LOG": override}):
            dispatcher = self.dispatcher()
            dispatcher.chat("alpha:m", USER, max_tokens=8)

        self.assertTrue(os.path.exists(override))
        self.assertFalse(os.path.exists(self.log_path))

    def test_log_can_be_disabled(self):
        config = self.make_config(log_path="")
        self.transport.queue(completion())
        dispatcher = self.dispatcher(config)

        dispatcher.chat("alpha:m", USER, max_tokens=8)

        self.assertEqual([], dispatcher.usage_records())
        self.assertIn("未配置", dispatcher.quota_table())


class CommandTests(BaseCase):
    def test_balance_parses_common_fields(self):
        self.transport.queue(
            {
                "data": {
                    "totalBalance": "12.5",
                    "chargeBalance": "10",
                    "balance": "2.5",
                }
            }
        )
        dispatcher = self.dispatcher()

        amount, node = dispatcher.balance("alpha")

        self.assertEqual(12.5, amount)
        self.assertEqual("10", node["chargeBalance"])
        call = self.transport.calls[0]
        self.assertEqual("alpha", call["provider"])
        self.assertEqual("/user/info", call["path"])

    def test_balance_unsupported_provider(self):
        dispatcher = self.dispatcher()
        with self.assertRaises(DispatchError) as caught:
            dispatcher.balance("beta")
        self.assertIn("balance", str(caught.exception))

    def test_models_and_filter(self):
        self.transport.queue(
            {
                "data": [
                    {"id": "deepseek-chat"},
                    {"id": "qwen3-8b"},
                    {"id": "other"},
                ]
            }
        )
        dispatcher = self.dispatcher()

        names = dispatcher.models("alpha")
        filtered = dispatcher.models("alpha", contains="QWEN")

        self.assertEqual(["deepseek-chat", "qwen3-8b", "other"], names)
        self.assertEqual(["qwen3-8b"], filtered)
        self.assertIn("type=text", self.transport.calls[-1]["path"])
        self.assertIn("sub_type=chat", self.transport.calls[-1]["path"])


class HttpCallTests(unittest.TestCase):
    """单独验证真正发请求的那一层：URL、方法、鉴权头和 JSON 正文。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = {
            "default_provider": "alpha",
            "providers": {
                "alpha": {
                    "base_url": "http://127.0.0.1:9/v1/",
                    "api_key_env": "MD_HTTP_KEY",
                    "extra_headers": {"X-Test": "yes"},
                }
            },
            "log_path": os.path.join(self.tmp.name, "usage.jsonl"),
        }

    def test_post_request_headers_and_json(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def read(self):
                return b'{"ok": true}'

        def fake_open(opener, request, timeout=None):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["headers"] = {
                key.lower(): value for key, value in request.header_items()
            }
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

        with mock.patch.dict(os.environ, {"MD_HTTP_KEY": "secret"}), mock.patch.object(
            urllib.request.OpenerDirector, "open", fake_open
        ):
            dispatcher = Dispatcher(self.config)
            result = dispatcher.call(
                "alpha", "/chat/completions", {"model": "m"}, timeout=7
            )

        self.assertEqual({"ok": True}, result)
        self.assertEqual(
            "http://127.0.0.1:9/v1/chat/completions", captured["url"]
        )
        self.assertEqual("POST", captured["method"])
        self.assertEqual("Bearer secret", captured["headers"]["authorization"])
        self.assertEqual("application/json", captured["headers"]["content-type"])
        self.assertEqual("yes", captured["headers"]["x-test"])
        self.assertEqual({"model": "m"}, captured["body"])
        self.assertEqual(7, captured["timeout"])

    def test_get_request_has_no_body(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def read(self):
                return b'{"data": []}'

        def fake_open(opener, request, timeout=None):
            captured["method"] = request.get_method()
            captured["body"] = request.data
            return FakeResponse()

        with mock.patch.dict(os.environ, {"MD_HTTP_KEY": "secret"}), mock.patch.object(
            urllib.request.OpenerDirector, "open", fake_open
        ):
            dispatcher = Dispatcher(self.config)
            result = dispatcher.call("alpha", "/models?type=text")

        self.assertEqual({"data": []}, result)
        self.assertEqual("GET", captured["method"])
        self.assertIsNone(captured["body"])

    def test_http_error_is_wrapped(self):
        def fake_open(opener, request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(b'{"error": "bad key"}'),
            )

        with mock.patch.dict(os.environ, {"MD_HTTP_KEY": "secret"}), mock.patch.object(
            urllib.request.OpenerDirector, "open", fake_open
        ):
            dispatcher = Dispatcher(self.config)
            with self.assertRaises(ProviderError) as caught:
                dispatcher.call("alpha", "/chat/completions", {"model": "m"})

        self.assertEqual(401, caught.exception.status)
        self.assertIn("bad key", str(caught.exception))

    def test_non_json_response_is_wrapped(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def read(self):
                return b"<html>not json</html>"

        with mock.patch.dict(os.environ, {"MD_HTTP_KEY": "secret"}), mock.patch.object(
            urllib.request.OpenerDirector,
            "open",
            lambda opener, request, timeout=None: FakeResponse(),
        ):
            dispatcher = Dispatcher(self.config)
            with self.assertRaises(ProviderError) as caught:
                dispatcher.call("alpha", "/models")

        self.assertIn("不是合法 JSON", str(caught.exception))

    def test_network_error_is_wrapped(self):
        def fake_open(opener, request, timeout=None):
            raise urllib.error.URLError("boom")

        with mock.patch.dict(os.environ, {"MD_HTTP_KEY": "secret"}), mock.patch.object(
            urllib.request.OpenerDirector, "open", fake_open
        ):
            dispatcher = Dispatcher(self.config)
            with self.assertRaises(ProviderError) as caught:
                dispatcher.call("alpha", "/models")

        self.assertIsNone(caught.exception.status)
        self.assertIn("网络错误", str(caught.exception))
        self.assertIn("boom", str(caught.exception))

    def test_missing_key_is_checked_before_request(self):
        self.config["providers"]["alpha"]["api_key_env"] = "MD_HTTP_KEY_NOT_SET_98765"

        class ExplodingOpener:
            def open(self, request, timeout=None):
                raise AssertionError("不应该发请求")

        with mock.patch.object(
            urllib.request.OpenerDirector, "open", ExplodingOpener().open
        ):
            dispatcher = Dispatcher(self.config)
            with self.assertRaises(MissingAPIKey):
                dispatcher.call("alpha", "/models")


class ConfigTests(unittest.TestCase):
    def base(self):
        return {
            "providers": {
                "p": {
                    "base_url": "https://api.example.com/v1",
                    "api_key_env": "EXAMPLE_KEY",
                }
            },
            "default_provider": "p",
        }

    def test_missing_providers(self):
        with self.assertRaises(ConfigError):
            DispatchConfig.from_dict({"default_provider": "p"})

    def test_unknown_default_provider(self):
        config = self.base()
        config["default_provider"] = "nope"
        with self.assertRaises(ConfigError) as caught:
            DispatchConfig.from_dict(config)
        self.assertIn("nope", str(caught.exception))

    def test_unknown_thinking_style(self):
        config = self.base()
        config["providers"]["p"]["thinking_style"] = "magic"
        with self.assertRaises(ConfigError) as caught:
            DispatchConfig.from_dict(config)
        self.assertIn("magic", str(caught.exception))

    def test_cap_smaller_than_start(self):
        config = self.base()
        config["thinking"] = {"start_tokens": 100, "cap_tokens": 50}
        with self.assertRaises(ConfigError):
            DispatchConfig.from_dict(config)

    def test_bad_base_url(self):
        config = self.base()
        config["providers"]["p"]["base_url"] = "api.example.com"
        with self.assertRaises(ConfigError):
            DispatchConfig.from_dict(config)

    def test_provider_name_with_colon(self):
        config = {
            "providers": {
                "a:b": {
                    "base_url": "https://api.example.com/v1",
                    "api_key_env": "EXAMPLE_KEY",
                }
            },
            "default_provider": "a:b",
        }
        with self.assertRaises(ConfigError):
            DispatchConfig.from_dict(config)

    def test_relative_log_path_uses_config_dir(self):
        config = self.base()
        config["log_path"] = "logs/usage.jsonl"
        base_dir = os.path.join(tempfile.gettempdir(), "model-dispatch-cfg")
        parsed = DispatchConfig.from_dict(config, base_dir=base_dir)
        self.assertTrue(os.path.isabs(parsed.log_path))
        self.assertTrue(parsed.log_path.startswith(base_dir))
        self.assertTrue(parsed.log_path.endswith("usage.jsonl"))


if __name__ == "__main__":
    unittest.main()
