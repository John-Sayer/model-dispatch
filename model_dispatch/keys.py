"""从环境变量读取密钥；Windows 上补读用户环境变量。"""

import os
from typing import Optional


def _windows_user_env(name: str) -> Optional[str]:
    """读取 HKEY_CURRENT_USER\\Environment。

    setx 写入的用户环境变量不会出现在已经打开的终端里，这个补读可以省去
    “重开终端”这一步。非 Windows 或读取失败时返回 None。
    """
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - 只在非 Windows 上发生
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
            value, _ = winreg.QueryValueEx(handle, name)
    except OSError:
        return None
    if not isinstance(value, str):
        return None
    return value


def resolve_api_key(env_name: str) -> Optional[str]:
    """按环境变量名取密钥；空名或未设置时返回 None，不抛异常。"""
    if not env_name:
        return None
    value = os.environ.get(env_name)
    if not value and os.name == "nt":
        value = _windows_user_env(env_name)
    if not value:
        return None
    value = value.strip()
    return value or None
