"""测试用的假传输层：记录请求，按队列返回响应，不访问网络。"""


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.responses = []

    def queue(self, payload):
        """排队一个响应；可以是 dict，也可以是异常实例。"""
        self.responses.append(payload)
        return self

    def __call__(self, dispatcher, provider, path, body=None, timeout=None):
        self.calls.append(
            {
                "provider": provider,
                "path": path,
                "body": body,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("测试没有排队响应")
        item = (
            self.responses.pop(0)
            if len(self.responses) > 1
            else self.responses[0]
        )
        if isinstance(item, BaseException):
            raise item
        return item
