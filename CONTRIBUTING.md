# 贡献指南

## 报告问题

在 Issue 中说明：

- 使用的平台和模型前缀；
- Python 版本和操作系统；
- 复现步骤、期望结果、实际结果；
- 相关日志或报错；
- 配置片段（删除密钥、令牌和 `base_url` 中的私有地址）。

不要提交真实 API key、账号凭据或完整的私有配置。

## 提交修改

1. Fork 仓库并从 `main` 创建分支。
2. 保持改动聚焦，一个 PR 解决一个问题。
3. 不引入运行时第三方依赖；项目只使用 Python 标准库。
4. 新增或修改行为时，补测试。
5. 提交前运行：

```powershell
python -m compileall -q model_dispatch tests tools
python -m unittest discover -s tests -t . -v
python tools/check_repo.py
```

6. 在 PR 中说明改动、测试结果和兼容性影响。

## 代码风格

- 遵循现有模块划分和命名。
- 错误信息不要包含密钥或完整请求头。
- 新增平台适配时，把差异放进配置或适配层，不把平台名写死进调用逻辑。

## 许可

提交的贡献按 Apache License 2.0 授权。
