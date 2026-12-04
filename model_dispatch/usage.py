"""usage 日志：每次请求写一行 JSON，不记录消息内容。"""

import json
import os
import threading
from typing import Dict, Iterable, List, Optional


class UsageLog:
    def __init__(self, path):
        self.path = os.path.abspath(os.path.expanduser(path)) if path else None
        self._lock = threading.Lock()

    def write(self, record: dict) -> None:
        """追加一行；日志写不了不影响调用。"""
        if not self.path:
            return
        directory = os.path.dirname(self.path)
        try:
            if directory:
                os.makedirs(directory, exist_ok=True)
            with self._lock, open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def records(self, day=None) -> List[dict]:
        """读取指定日期（date 或 ISO 字符串）的记录；day=None 时读全部。"""
        if not self.path or not os.path.exists(self.path):
            return []
        prefix = _day_string(day)
        result = []
        try:
            with open(self.path, encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    if prefix and not str(record.get("time", "")).startswith(prefix):
                        continue
                    result.append(record)
        except OSError:
            return []
        return result


def summarize(records: Iterable[dict]) -> Dict[str, dict]:
    """按平台汇总调用次数、失败次数和 token。"""
    rows: Dict[str, dict] = {}
    for record in records:
        provider = record.get("provider") or "unknown"
        row = rows.setdefault(
            provider,
            {
                "calls": 0,
                "failures": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
        )
        row["calls"] += 1
        if not record.get("ok"):
            row["failures"] += 1
        row["prompt_tokens"] += _as_int(record.get("prompt_tokens"))
        row["completion_tokens"] += _as_int(record.get("completion_tokens"))
    return rows


def _day_string(day) -> Optional[str]:
    if day is None:
        return None
    if hasattr(day, "isoformat"):
        return day.isoformat()
    return str(day)


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
