"""命令行入口：quota / balance / models。"""

from __future__ import annotations

import argparse
import os
import sys

from .client import Dispatcher
from .config import DEFAULT_CONFIG_FILENAME, DispatchConfig
from .errors import ConfigError, DispatchError, MissingAPIKey


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="model-dispatch",
        description=(
            "按“平台:模型”前缀调用多个 OpenAI 兼容平台；"
            "quota 查看今天的本地用量。"
        ),
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="配置文件路径（默认取 MODEL_DISPATCH_CONFIG，再退回 config.json）",
    )
    parser.add_argument(
        "--log",
        metavar="PATH",
        help="usage 日志路径，覆盖配置文件和 MODEL_DISPATCH_LOG",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="出错时打印完整堆栈，便于排查",
    )
    commands = parser.add_subparsers(dest="command")

    commands.add_parser("quota", help="按今天的 usage 日志统计各平台调用和 token")

    balance = commands.add_parser("balance", help="查询平台余额")
    balance.add_argument("--provider", metavar="NAME", help="平台名，默认用 default_provider")

    models = commands.add_parser("models", help="列出平台的可用模型")
    models.add_argument("--provider", metavar="NAME", help="平台名，默认用 default_provider")
    models.add_argument(
        "--filter",
        dest="contains",
        metavar="TEXT",
        help="只显示模型 ID 里包含该文本的项（不区分大小写）",
    )
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        config_path = (
            args.config
            or os.environ.get("MODEL_DISPATCH_CONFIG")
            or DEFAULT_CONFIG_FILENAME
        )
        config = DispatchConfig.from_file(config_path)
        dispatcher = Dispatcher(config, log_path=args.log)
        command = args.command or "quota"

        if command == "quota":
            print(dispatcher.quota_table())
        elif command == "balance":
            provider = args.provider or config.default_provider
            amount, _ = dispatcher.balance(provider)
            provider_config = config.providers[provider]
            currency = provider_config.balance.currency
            print(f"余额 {amount:.2f} {currency}")
        elif command == "models":
            provider = args.provider or config.default_provider
            names = dispatcher.models(provider, contains=args.contains)
            print(f"平台 {provider}：{len(names)} 个模型")
            for name in names:
                print(name)
        else:  # pragma: no cover - argparse 已经拦住未知命令
            parser.error(f"未知命令 {command}")
        return 0
    except (ConfigError, MissingAPIKey) as exc:
        if args.debug:
            raise
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except DispatchError as exc:
        if args.debug:
            raise
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
