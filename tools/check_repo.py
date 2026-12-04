#!/usr/bin/env python3
"""发布前检查：密钥、个人路径、与本仓库无关的私有词。

默认扫描整个仓库，跳过 .git、缓存目录和本脚本。发现问题时以状态码 1 退出。

可选的本地规则（不要提交）：

    tools/private_patterns.local.txt   每行一个正则
    tools/terms.local.txt              每行一个字面词

也可以把这两个文件放到仓库外，用环境变量指定目录：

    $env:CHECK_REPO_LOCAL_DIR = "D:/private/model-dispatch"
    python tools/check_repo.py

以 # 开头的行会被忽略；*.local.txt 本身不会被扫描。
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "build",
    "dist",
    ".pytest_cache",
    ".mypy_cache",
    "logs",
}
SKIP_FILES = {
    "tools/check_repo.py",
    "config.json",  # 用户自己的配置，已被 .gitignore 排除
}
LOCAL_SUFFIX = ".local.txt"
LOCAL_DIR = os.environ.get("CHECK_REPO_LOCAL_DIR") or os.path.join(ROOT, "tools")

SECRET_JSON = re.compile(
    r'(?i)"(api[_-]?key|secret|token|password|appid)"\s*:\s*"([^"]*)"'
)
# 只查“赋值给带引号的字面量”的写法，避免把 api_key = self._get_key() 这类代码误报。
SECRET_ASSIGN = re.compile(
    r"""(?im)^\s*(api[_-]?key|apikey|secret|token|password|appid)\s*=\s*(['"])([^'"]+)\2"""
)
LOCAL_PATH = re.compile(
    r"(?i)(C:\\Users\\|OneDrive|/Users/[^/\s]+/|/home/[^/\s]+/)"
)

# 借鉴同机其他公开仓库的占位值集合：这些值出现在配置示例里不算泄密。
PLACEHOLDER_VALUES = {
    "",
    "YOUR_API_KEY",
    "YOUR_APPID",
    "touristappid",
    "wx0000000000000000",
    "your-appid",
    "EXAMPLE_API_KEY",
}

# 私有词只从本地 *.local.txt 读取，不写进公开仓库

BINARY_EXT = {
    ".exe", ".dll", ".pdb", ".gguf", ".onnx", ".bin",
    ".png", ".jpg", ".jpeg", ".gif", ".zip", ".7z", ".rar",
    ".mp3", ".mp4", ".wav",
}
MAX_BYTES = 1024 * 1024


def load_lines(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return [
                line.strip()
                for line in handle
                if line.strip() and not line.lstrip().startswith("#")
            ]
    except OSError:
        return []


PRIVATE_PATTERNS = []
for pattern in load_lines(os.path.join(LOCAL_DIR, "private_patterns.local.txt")):
    try:
        PRIVATE_PATTERNS.append(re.compile(pattern, re.I))
    except re.error as exc:
        print(f"warning: invalid private pattern {pattern!r}: {exc}")

TERMS = []
for term in load_lines(os.path.join(LOCAL_DIR, "terms.local.txt")):
    if term.isascii():
        TERMS.append(re.compile(r"\b" + re.escape(term) + r"\b", re.I))
    else:
        TERMS.append(re.compile(re.escape(term), re.I))

hits = []


def add(rel, lineno, kind, detail):
    hits.append((rel, lineno, kind, detail))


for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
    for name in filenames:
        path = os.path.join(dirpath, name)
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        if rel in SKIP_FILES or rel.endswith(LOCAL_SUFFIX):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext in BINARY_EXT:
            add(rel, 0, "binary", ext)
            continue
        if size > MAX_BYTES:
            add(rel, 0, "large", f"{size} bytes")
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as handle:
                lines = handle.read().splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            match = SECRET_JSON.search(line)
            if match and match.group(2).strip() not in PLACEHOLDER_VALUES:
                add(rel, lineno, "secret", line.strip()[:140])
            match = SECRET_ASSIGN.search(line)
            if match and match.group(3).strip() not in PLACEHOLDER_VALUES:
                add(rel, lineno, "secret", line.strip()[:140])
            if LOCAL_PATH.search(line):
                add(rel, lineno, "local-path", line.strip()[:140])
            if any(pattern.search(line) for pattern in PRIVATE_PATTERNS):
                add(rel, lineno, "private-pattern", line.strip()[:140])
            if any(pattern.search(line) for pattern in TERMS):
                add(rel, lineno, "private-term", line.strip()[:140])

if hits:
    for rel, lineno, kind, detail in hits:
        print(f"{rel}:{lineno}: [{kind}] {detail}")
    print(f"\n{len(hits)} issue(s) found")
    sys.exit(1)

if not PRIVATE_PATTERNS and not TERMS:
    print("OK: no secrets, personal paths or private terms found.")
    print("No local pattern/term files were found; private checks were skipped.")
else:
    print("OK: no secrets, personal paths or private terms found.")
