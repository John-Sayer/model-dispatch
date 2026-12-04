# model-dispatch

[English](README.en.md)

一个入口调用多个 OpenAI 兼容平台。模型名写成 `平台:模型` 就按前缀选择平台；密钥只从环境变量读；某家失败就按 `fallback` 顺序换下一家；思考模式按平台自动换成对应的参数；每次调用写一行本地 usage 日志，并附带 `quota`、`balance`、`models` 三个命令。

适合同时使用多个免费或低价渠道、又不想为每家维护一套调用代码的开发者。

## 特性

- **前缀路由**：`zhipu:glm-4.6` 走智谱，`openrouter:...` 走 OpenRouter；不加前缀走 `default_provider`。
- **密钥不落盘**：只从环境变量（或 Windows 用户环境变量）读取，不写进配置、日志和报错信息。
- **失败 fallback**：主模型报错时按顺序尝试备选模型，`usage["_model"]` 记录实际用到的模型。
- **思考预算自适应**：开思考时从 `thinking.start_tokens` 起步；响应因长度被截断就翻倍重试，直到 `cap_tokens`。
- **思考参数适配**：不同平台对思考开关的字段不一样（`thinking`、`enable_thinking`、`thinking_mode`、`reasoning_effort` 等），在配置里选一个 style 即可。
- **直连或系统代理**：每个平台单独设置，默认直连，不受 `HTTP_PROXY` 等环境变量影响。
- **自适应限速**：配置 `rpm` 后按平台排队；遇到 429 自动降速并等待，连续顺利后再慢慢提速。
- **本地用量**：`quota` 按天汇总调用次数、失败次数和 token；日志不含对话内容。
- **只用标准库**：运行时不依赖 requests、httpx 等第三方包。

## 环境要求

- Python 3.9 或更高版本。
- 没有第三方运行时依赖。`requirements.txt` 里只有说明。
- 可选：`pip install -e .` 安装成包，之后可以直接运行 `model-dispatch` 命令。

## 快速开始

### 1. 准备配置

在仓库根目录：

```powershell
Copy-Item config.example.json config.json
```

或：

```bash
cp config.example.json config.json
```

然后编辑 `config.json`。至少确认 `default_provider`、`base_url` 和 `api_key_env`。示例里的平台地址来自各平台公开文档，可能变化；以官方文档为准。用不到的平台可以删掉。

### 2. 设置密钥

密钥只放在环境变量里，不要写进 `config.json`。

PowerShell 当前会话临时设置：

```powershell
$env:ZHIPU_API_KEY = "你的密钥"
```

永久设置（写入用户环境变量，之后新开的终端生效）：

```powershell
setx ZHIPU_API_KEY "你的密钥"
```

Windows 上，代码在环境变量找不到时会补读 `HKEY_CURRENT_USER\Environment`，所以 `setx` 之后不必马上重开终端。非 Windows 平台只读进程环境变量。

### 3. 在 Python 里调用

```python
from model_dispatch import Dispatcher

dispatcher = Dispatcher.from_file("config.json")

text, usage = dispatcher.chat(
    "zhipu:glm-4.6",                      # 平台:模型
    [{"role": "user", "content": "用三句话解释前缀路由"}],
    max_tokens=512,
    think=True,
)

print(text)
print(usage["_provider"], usage["_model"], usage.get("total_tokens"))
```

也可以不写前缀，走默认平台：

```python
text, usage = dispatcher.chat("glm-4.6", messages)
```

一次性的快捷方式（配置默认读当前目录的 `config.json`，或 `MODEL_DISPATCH_CONFIG` 指定的路径）：

```python
from model_dispatch import chat

text, usage = chat("zhipu:glm-4.6", messages, think=True)
```

### 4. 命令行

```powershell
python -m model_dispatch quota
python -m model_dispatch balance --provider siliconflow
python -m model_dispatch models --provider siliconflow --filter qwen
```

全局参数写在子命令前面：

```powershell
python -m model_dispatch --config D:\work\config.json quota
python -m model_dispatch --log D:\work\usage.jsonl quota
python -m model_dispatch --debug balance
```

- `quota`：读今天的 usage 日志，按平台汇总调用、失败和 token。
- `balance`：查询平台余额；该平台必须配置了 `balance.path`。
- `models`：列出平台 `/models` 返回的模型 ID；`--filter` 做不区分大小写的子串过滤。
- `--config`：配置文件路径；默认 `MODEL_DISPATCH_CONFIG`，再退回 `config.json`。
- `--log`：日志路径；优先级高于 `MODEL_DISPATCH_LOG` 和配置文件里的 `log_path`。
- `--debug`：出错时打印完整堆栈；默认只打印一行中文错误。

没有配置或没有密钥时，命令会给出明确提示并以状态码 2 退出，不会打印堆栈。例如：

```text
错误：平台 zhipu 没有可用的密钥：环境变量 ZHIPU_API_KEY 未设置。请先设置它（Windows 可用 setx ZHIPU_API_KEY "..."，然后重开终端）。
```

## 配置说明

`config.example.json` 是完整示例。字段如下。

| 字段 | 说明 |
|---|---|
| `default_provider` | 不加前缀时使用的平台；缺省取 `providers` 里的第一个 |
| `providers.<名字>.base_url` | OpenAI 兼容接口的根地址，例如 `https://api.example.com/v1` |
| `providers.<名字>.api_key_env` | 存密钥的环境变量名；留空表示这个平台不需要鉴权（如本地服务） |
| `providers.<名字>.use_system_proxy` | `true` 用系统代理；默认 `false`，绕过环境变量里的代理直连 |
| `providers.<名字>.thinking_style` | 思考参数的发送方式，见下表；默认 `none` |
| `providers.<名字>.thinking_effort` | 可选，配合 `thinking_type`、`reasoning_effort`、`openrouter_reasoning` 使用 |
| `providers.<名字>.drop_temperature` | `true` 时不发送 `temperature`（有的模型不允许改） |
| `providers.<名字>.rpm` | 每分钟请求数起步值；不填则不限速 |
| `providers.<名字>.extra_headers` | 额外的请求头，字符串到字符串 |
| `providers.<名字>.balance` | `path`、`fields`、`currency`；用于 `balance` 命令 |
| `providers.<名字>.models` | `path`、`query`；用于 `models` 命令 |
| `thinking.start_tokens` | 开思考时的初始输出上限，默认 16384 |
| `thinking.cap_tokens` | 截断后翻倍重试的最高上限，默认 65536 |
| `timeout_seconds.default` | 普通请求超时秒数，默认 180 |
| `timeout_seconds.thinking` | 开思考时的请求超时秒数，默认 900 |
| `retry.network_attempts` | 网络错误和 5xx 的总尝试次数，默认 4 |
| `retry.backoff_seconds` | 首次重试等待秒数，之后按 2 的幂递增，默认 3 |
| `retry.rate_limit_waits` | 429 时最多等待重试几次，默认 6；设为 0 表示不等待 |
| `retry.rate_limit_sleep_seconds` | 第一次 429 等待秒数，默认 30 |
| `retry.rate_limit_step_seconds` | 之后每次 429 追加的秒数，默认 10 |
| `log_path` | usage 日志路径；相对路径以配置文件所在目录为基准；留空或 `null` 关闭日志 |
| `user_agent` | 请求的 User-Agent |

### 思考参数 style

| `thinking_style` | 发送的字段 | 常见平台 |
|---|---|---|
| `none` | 不发送思考相关字段 | 不需要开关的 OpenAI 兼容服务 |
| `enable_thinking` | `enable_thinking: true/false` | SiliconFlow、ModelScope 等千问系接口 |
| `thinking_type` | `thinking: {"type": "enabled"/"disabled"}`，开时可按 `thinking_effort` 加 `effort` | 智谱、LongCat、商汤、火山方舟、Kimi |
| `thinking_mode` | `thinking_mode: true/false` | 书生·浦语 |
| `reasoning_effort` | `reasoning_effort: "medium"/"none"` | Gemini 的 OpenAI 兼容接口 |
| `openrouter_reasoning` | 开：`reasoning: {"effort": "low"}`；关：`reasoning: {"enabled": false}` | OpenRouter |
| `nvidia_template` | `chat_template_kwargs: {"enable_thinking": true/false}` | NVIDIA NIM |

这些适配来自各平台公开接口的实际行为，平台可能修改参数。遇到字段变化时，改 `config.json` 里的 style，或在 `model_dispatch/client.py` 的 `_build_body()` 里加一个分支。

## 前缀和 fallback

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

- 前缀必须是 `providers` 里存在的平台名；不认识的 `xxx:yyy` 会整串当作默认平台的模型名。
- fallback 只在主模型抛出错误时触发，按列表顺序尝试。
- 用了 fallback 时，返回的 `usage` 会带 `_provider` 和 `_model`，标明实际使用的平台和模型。
- 需要“全程同一个模型”的评测、对比实验不要开 fallback，否则一致性无法保证。
- 每次 fallback 会向 stderr 打一行提示；传 `verbose=False` 可以关掉。

## 思考预算

开 `think=True` 时：

1. 首次请求的 `max_tokens` 取 `max(传入的 max_tokens, thinking.start_tokens)`。
2. 如果响应 `finish_reason == "length"` 且当前上限小于 `thinking.cap_tokens`，把上限翻倍后重试。
3. 到 `cap_tokens` 仍被截断，就返回最后一次的文本（可能不完整），不会无限重试。
4. 每次尝试都会单独写一行 usage 日志。

`think=False` 时，配置了思考 style 的平台会显式发送“关闭”参数，避免有的模型默认开思考。

## 日志和 quota

日志默认写在 `log_path` 指向的 JSONL 文件里，每行一个 JSON 对象，只记元数据，不记消息内容：

| 字段 | 含义 |
|---|---|
| `time` | 本地时间，精确到秒 |
| `provider` | 平台名 |
| `model` | 模型名（不含前缀） |
| `think` | 是否开思考 |
| `max_tokens` | 本次请求的输出上限 |
| `ok` | 是否成功 |
| `seconds` | 用时秒数 |
| `prompt_tokens` / `completion_tokens` / `reasoning_tokens` | 平台返回的 token 数，没有则为 `null` |
| `finish_reason` | 平台返回的结束原因 |
| `error` | 失败时的错误摘要，最多 300 字 |
| `caller` | 调用脚本的文件名，便于区分任务 |

`quota` 输出示例：

```text
今天 2026-12-05　日志 /path/to/usage.jsonl

| 平台 | 密钥 | 今天调用 | 失败 | 输入 token | 输出 token |
|---|---|---|---|---|---|
| siliconflow | 已设 | 12 | 0 | 3456 | 789 |
| zhipu | — | 0 | 0 | 0 | 0 |
```

日志只追加，不自动轮转；需要时自己按日期切分或清理。写日志失败不会影响模型调用。

## 安全与隐私

- 代码不会把密钥写进配置文件、日志或异常信息；错误信息只出现环境变量名。
- usage 日志不含 prompt、补全内容或响应正文。
- `config.json` 和 `logs/` 已在 `.gitignore` 里，不会被误提交。
- 发布前运行 `python tools/check_repo.py`，检查密钥、个人路径和私有词。
- 如果要检查本机特有的路径或词，把规则写进 `tools/private_patterns.local.txt` 和 `tools/terms.local.txt`；这两个文件也被 `.gitignore` 排除。

## 测试

```powershell
python -m compileall -q model_dispatch tests tools
python -m unittest discover -s tests -t . -v
python tools/check_repo.py
```

测试使用假传输层和 monkeypatch 的 `urllib` opener，不访问真实 API，不需要任何密钥：

- 前缀路由、默认平台、未知前缀；
- 致命错误 fallback、全部失败、5xx 重试、429 等待、缺密钥时 fallback；
- 七种思考参数 style、`drop_temperature`、思考预算翻倍和封顶；
- usage 解析与日志、quota 汇总、缺失密钥标记；
- balance/models 的响应解析；
- 配置文件校验、相对日志路径；
- HTTP 层的 URL、方法、鉴权头、JSON 正文、错误包装；
- CLI 的 quota 输出、缺密钥和无配置时的退出码与提示。

## 已知限制

- 只支持非流式的 `/chat/completions` 和 `/models`；不支持 SSE 流式输出、图片、音频等接口。
- 不自动发现模型，也不按价格或额度做智能路由；平台和 fallback 顺序由调用方指定。
- `balance` 是平台特定接口，只有配置了 `balance` 的平台可用。
- 没有日志轮转和持久化数据库；quota 是单机、单日志文件的粗略统计。
- 模块级 `chat()` 会按配置路径缓存 Dispatcher；修改配置文件后要新建 Dispatcher 或重启进程。
- 代理只支持“直连”和“系统代理”两种，不能按平台指定一个自定义代理地址。

## 许可

Apache License 2.0，见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。
