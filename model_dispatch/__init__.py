"""model-dispatch：按前缀路由多个 OpenAI 兼容平台，支持 fallback 和思考预算。"""

import os
import threading
from typing import Dict, Optional

from .client import Dispatcher
from .config import DispatchConfig, load_config
from .errors import ConfigError, DispatchError, MissingAPIKey, ProviderError

__version__ = "0.1.0"

__all__ = [
    "Dispatcher",
    "DispatchConfig",
    "load_config",
    "chat",
    "get_dispatcher",
    "DispatchError",
    "ConfigError",
    "MissingAPIKey",
    "ProviderError",
    "__version__",
]

_dispatchers: Dict[str, Dispatcher] = {}
_dispatchers_lock = threading.Lock()


def get_dispatcher(config_path: Optional[str] = None) -> Dispatcher:
    """按配置路径取一个缓存的 Dispatcher。

    路径优先级：参数 → MODEL_DISPATCH_CONFIG → config.json。
    """
    key = config_path or os.environ.get("MODEL_DISPATCH_CONFIG") or "config.json"
    with _dispatchers_lock:
        dispatcher = _dispatchers.get(key)
        if dispatcher is None:
            dispatcher = Dispatcher.from_file(key)
            _dispatchers[key] = dispatcher
        return dispatcher


def chat(
    model,
    messages,
    max_tokens=1024,
    temperature=0,
    think=False,
    fallback=None,
    verbose=True,
    config_path=None,
):
    """一次性调用的快捷方式；配置默认读 config.json。"""
    return get_dispatcher(config_path).chat(
        model,
        messages,
        max_tokens=max_tokens,
        temperature=temperature,
        think=think,
        fallback=fallback,
        verbose=verbose,
    )
