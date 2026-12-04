"""本包会主动抛出的异常。

所有可预期错误都继承 DispatchError，调用方可以只捕获这一个类型。
"""


class DispatchError(RuntimeError):
    """可预期错误的基类：配置有误、缺少密钥、上游返回错误等。"""


class ConfigError(DispatchError):
    """配置文件读不到、字段缺失或取值不合法。"""


class MissingAPIKey(DispatchError):
    """环境变量里没有该平台需要的密钥。"""

    def __init__(self, provider, env_name):
        self.provider = provider
        self.env_name = env_name
        super().__init__(
            f"平台 {provider} 没有可用的密钥：环境变量 {env_name} 未设置。"
            f'请先设置它（Windows 可用 setx {env_name} "..."，然后重开终端）。'
        )


class ProviderError(DispatchError):
    """上游平台返回了错误，或者网络请求失败。

    status 为 HTTP 状态码；网络层失败时为 None。
    message 为响应正文的片段或错误说明，已截断，便于直接显示。
    """

    def __init__(self, provider, message, status=None):
        self.provider = provider
        self.message = message
        self.status = status
        if status is None:
            text = f"{provider}: {message}"
        else:
            text = f"{provider}: HTTP {status}: {message}"
        super().__init__(text)
