"""读取并校验 config.json。

配置的示例见仓库根目录的 config.example.json。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, Mapping, Optional, Tuple

from .errors import ConfigError

DEFAULT_CONFIG_FILENAME = "config.json"
DEFAULT_USER_AGENT = "model-dispatch/0.1"

# 每个平台“思考开关”的传参方式。新增平台时，如果它的参数不属于这些方式，
# 需要在 client.py 的 _build_body() 里加一个分支。
THINKING_STYLES = frozenset(
    {
        "none",
        "enable_thinking",
        "thinking_type",
        "thinking_mode",
        "reasoning_effort",
        "openrouter_reasoning",
        "nvidia_template",
    }
)


@dataclass(frozen=True)
class BalanceConfig:
    """balance 命令的查询方式。"""

    path: str = "/user/info"
    fields: Tuple[str, ...] = ("totalBalance", "balance")
    currency: str = "CNY"


@dataclass(frozen=True)
class ModelsConfig:
    """models 命令的查询方式。"""

    path: str = "/models"
    query: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    base_url: str
    api_key_env: str = ""
    use_system_proxy: bool = False
    thinking_style: str = "none"
    thinking_effort: Optional[str] = None
    drop_temperature: bool = False
    rpm: Optional[float] = None
    extra_headers: Tuple[Tuple[str, str], ...] = ()
    balance: Optional[BalanceConfig] = None
    models: ModelsConfig = ModelsConfig()


@dataclass(frozen=True)
class DispatchConfig:
    providers: Dict[str, ProviderConfig]
    default_provider: str
    think_start_tokens: int = 16384
    think_cap_tokens: int = 65536
    timeout_default: float = 180.0
    timeout_thinking: float = 900.0
    network_attempts: int = 4
    backoff_seconds: float = 3.0
    rate_limit_waits: int = 6
    rate_limit_sleep_seconds: float = 30.0
    rate_limit_step_seconds: float = 10.0
    log_path: Optional[str] = None
    user_agent: str = DEFAULT_USER_AGENT

    def resolve_log_path(self) -> Optional[str]:
        """环境变量 MODEL_DISPATCH_LOG 优先于配置文件；空值表示不记日志。"""
        override = os.environ.get("MODEL_DISPATCH_LOG")
        if override:
            return os.path.abspath(os.path.expanduser(override))
        return self.log_path

    @classmethod
    def from_file(cls, path) -> "DispatchConfig":
        """从 JSON 文件加载；相对 log_path 以配置文件所在目录为基准。"""
        raw_path = os.path.abspath(os.path.expanduser(str(path)))
        try:
            with open(raw_path, encoding="utf-8") as handle:
                data = json.load(handle)
        except OSError as exc:
            raise ConfigError(
                f"读不到配置文件 {raw_path}。请复制 config.example.json 为 "
                f"config.json 并填写平台信息，或用 --config 指定路径。原始错误：{exc}"
            ) from None
        except ValueError as exc:
            raise ConfigError(f"配置文件 {raw_path} 不是合法 JSON：{exc}") from None
        return cls.from_dict(data, base_dir=os.path.dirname(raw_path))

    @classmethod
    def from_dict(cls, data, base_dir=None) -> "DispatchConfig":
        if not isinstance(data, Mapping):
            raise ConfigError("配置最外层必须是 JSON 对象")

        raw_providers = data.get("providers")
        if not isinstance(raw_providers, Mapping) or not raw_providers:
            raise ConfigError(
                "配置里缺少 providers，或 providers 为空。"
                "请参考 config.example.json 填写至少一个平台。"
            )

        providers: Dict[str, ProviderConfig] = {}
        for name, raw in raw_providers.items():
            if not isinstance(name, str) or not name:
                raise ConfigError("providers 里的平台名必须是非空字符串")
            if ":" in name:
                raise ConfigError(f"平台名 {name!r} 不能包含冒号，冒号用于分隔模型前缀")
            if not isinstance(raw, Mapping):
                raise ConfigError(f"平台 {name} 的配置必须是 JSON 对象")
            providers[name] = _parse_provider(name, raw)

        default_provider = data.get("default_provider")
        if default_provider in (None, ""):
            default_provider = next(iter(providers))
        if not isinstance(default_provider, str):
            raise ConfigError("default_provider 必须是字符串")
        if default_provider not in providers:
            available = ", ".join(providers)
            raise ConfigError(
                f"default_provider={default_provider!r} 不在 providers 里；"
                f"可用的平台：{available}"
            )

        thinking = _as_mapping(data.get("thinking"), "thinking")
        think_start = _as_integer(
            thinking.get("start_tokens"), "thinking.start_tokens", 16384, 1
        )
        think_cap = _as_integer(
            thinking.get("cap_tokens"), "thinking.cap_tokens", 65536, 1
        )
        if think_cap < think_start:
            raise ConfigError(
                f"thinking.cap_tokens（{think_cap}）不能小于 "
                f"thinking.start_tokens（{think_start}）"
            )

        timeouts = _as_mapping(data.get("timeout_seconds"), "timeout_seconds")
        timeout_default = _as_number(
            timeouts.get("default"), "timeout_seconds.default", 180.0, 0.001
        )
        timeout_thinking = _as_number(
            timeouts.get("thinking"), "timeout_seconds.thinking", 900.0, 0.001
        )

        retry = _as_mapping(data.get("retry"), "retry")
        network_attempts = _as_integer(
            retry.get("network_attempts"), "retry.network_attempts", 4, 1
        )
        backoff_seconds = _as_number(
            retry.get("backoff_seconds"), "retry.backoff_seconds", 3.0, 0.0
        )
        rate_limit_waits = _as_integer(
            retry.get("rate_limit_waits"), "retry.rate_limit_waits", 6, 0
        )
        rate_limit_sleep = _as_number(
            retry.get("rate_limit_sleep_seconds"),
            "retry.rate_limit_sleep_seconds",
            30.0,
            0.0,
        )
        rate_limit_step = _as_number(
            retry.get("rate_limit_step_seconds"),
            "retry.rate_limit_step_seconds",
            10.0,
            0.0,
        )

        log_path = data.get("log_path")
        if log_path is not None:
            if not isinstance(log_path, str):
                raise ConfigError("log_path 必须是字符串或 null")
            log_path = log_path.strip() or None
        if log_path:
            log_path = os.path.expanduser(log_path)
            if not os.path.isabs(log_path):
                log_path = os.path.join(base_dir or os.getcwd(), log_path)
            log_path = os.path.abspath(log_path)

        user_agent = data.get("user_agent") or DEFAULT_USER_AGENT
        if not isinstance(user_agent, str) or not user_agent.strip():
            raise ConfigError("user_agent 必须是非空字符串")

        return cls(
            providers=providers,
            default_provider=default_provider,
            think_start_tokens=think_start,
            think_cap_tokens=think_cap,
            timeout_default=timeout_default,
            timeout_thinking=timeout_thinking,
            network_attempts=network_attempts,
            backoff_seconds=backoff_seconds,
            rate_limit_waits=rate_limit_waits,
            rate_limit_sleep_seconds=rate_limit_sleep,
            rate_limit_step_seconds=rate_limit_step,
            log_path=log_path,
            user_agent=user_agent.strip(),
        )


def load_config(path=None) -> DispatchConfig:
    """按“显式路径 → MODEL_DISPATCH_CONFIG → config.json”的优先级加载。"""
    chosen = path or os.environ.get("MODEL_DISPATCH_CONFIG") or DEFAULT_CONFIG_FILENAME
    return DispatchConfig.from_file(chosen)


def _parse_provider(name: str, raw: Mapping) -> ProviderConfig:
    base_url = raw.get("base_url")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ConfigError(f"平台 {name} 缺少 base_url")
    base_url = base_url.strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError(f"平台 {name} 的 base_url 必须以 http:// 或 https:// 开头")

    api_key_env = raw.get("api_key_env")
    if api_key_env is None:
        api_key_env = ""
    if not isinstance(api_key_env, str):
        raise ConfigError(f"平台 {name} 的 api_key_env 必须是字符串")
    api_key_env = api_key_env.strip()

    thinking_style = raw.get("thinking_style") or "none"
    if not isinstance(thinking_style, str):
        raise ConfigError(f"平台 {name} 的 thinking_style 必须是字符串")
    if thinking_style not in THINKING_STYLES:
        valid = ", ".join(sorted(THINKING_STYLES))
        raise ConfigError(
            f"平台 {name} 的 thinking_style={thinking_style!r} 不认识；可选：{valid}"
        )

    thinking_effort = raw.get("thinking_effort")
    if thinking_effort is not None:
        if not isinstance(thinking_effort, str) or not thinking_effort.strip():
            raise ConfigError(f"平台 {name} 的 thinking_effort 必须是非空字符串或 null")
        thinking_effort = thinking_effort.strip()

    use_system_proxy = _as_bool(
        raw.get("use_system_proxy"), f"平台 {name} 的 use_system_proxy", False
    )
    drop_temperature = _as_bool(
        raw.get("drop_temperature"), f"平台 {name} 的 drop_temperature", False
    )

    rpm = _as_number(raw.get("rpm"), f"平台 {name} 的 rpm", None, 0.001)
    if rpm is not None:
        rpm = float(rpm)

    extra_headers_raw = _as_mapping(
        raw.get("extra_headers"), f"平台 {name} 的 extra_headers"
    )
    extra_headers = []
    for header, value in extra_headers_raw.items():
        if not isinstance(header, str) or not isinstance(value, str):
            raise ConfigError(f"平台 {name} 的 extra_headers 必须是字符串到字符串的映射")
        extra_headers.append((header, value))

    return ProviderConfig(
        name=name,
        base_url=base_url,
        api_key_env=api_key_env,
        use_system_proxy=use_system_proxy,
        thinking_style=thinking_style,
        thinking_effort=thinking_effort,
        drop_temperature=drop_temperature,
        rpm=rpm,
        extra_headers=tuple(extra_headers),
        balance=_parse_balance(name, raw.get("balance")),
        models=_parse_models(name, raw.get("models")),
    )


def _parse_balance(provider: str, raw) -> Optional[BalanceConfig]:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ConfigError(f"平台 {provider} 的 balance 必须是 JSON 对象")
    path = raw.get("path") or "/user/info"
    if not isinstance(path, str) or not path.strip():
        raise ConfigError(f"平台 {provider} 的 balance.path 必须是非空字符串")
    fields = raw.get("fields") or ["totalBalance", "balance"]
    if (
        not isinstance(fields, list)
        or not fields
        or not all(isinstance(item, str) and item for item in fields)
    ):
        raise ConfigError(f"平台 {provider} 的 balance.fields 必须是非空字符串数组")
    currency = raw.get("currency") or "CNY"
    if not isinstance(currency, str) or not currency.strip():
        raise ConfigError(f"平台 {provider} 的 balance.currency 必须是非空字符串")
    return BalanceConfig(
        path=path.strip(),
        fields=tuple(fields),
        currency=currency.strip(),
    )


def _parse_models(provider: str, raw) -> ModelsConfig:
    if raw is None:
        return ModelsConfig()
    if not isinstance(raw, Mapping):
        raise ConfigError(f"平台 {provider} 的 models 必须是 JSON 对象")
    path = raw.get("path") or "/models"
    if not isinstance(path, str) or not path.strip():
        raise ConfigError(f"平台 {provider} 的 models.path 必须是非空字符串")
    query = raw.get("query") or {}
    if not isinstance(query, Mapping):
        raise ConfigError(f"平台 {provider} 的 models.query 必须是 JSON 对象")
    pairs = []
    for key, value in query.items():
        if not isinstance(key, str) or not key:
            raise ConfigError(f"平台 {provider} 的 models.query 键必须是非空字符串")
        if not isinstance(value, (str, int, float, bool)):
            raise ConfigError(
                f"平台 {provider} 的 models.query[{key!r}] 必须是字符串、数字或布尔值"
            )
        if isinstance(value, bool):
            text = "true" if value else "false"
        else:
            text = str(value)
        pairs.append((key, text))
    return ModelsConfig(path=path.strip(), query=tuple(pairs))


def _as_mapping(value, what: str) -> Mapping:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{what} 必须是 JSON 对象")
    return value


def _as_bool(value, what: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(f"{what} 必须是 true 或 false")
    return value


def _as_number(value, what: str, default, minimum: float):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{what} 必须是数字，当前是 {value!r}")
    if value < minimum:
        raise ConfigError(f"{what} 不能小于 {minimum}，当前是 {value!r}")
    return float(value)


def _as_integer(value, what: str, default: int, minimum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{what} 必须是整数，当前是 {value!r}")
    if value < minimum:
        raise ConfigError(f"{what} 不能小于 {minimum}，当前是 {value!r}")
    return value
