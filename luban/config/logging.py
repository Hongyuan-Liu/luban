"""按运行目录隔离的文件日志配置与自动密钥脱敏模块。

本模块为 `luban` 命名空间日志器配置文件输出处理器，并通过脱敏过滤器与脱敏格式化器
在消息正文、异常堆栈（traceback）和调用栈文本写入磁盘前统一掩码敏感凭据，防止 `.env`
中的密钥或常见 API Token 泄露到日志文件。
"""

from __future__ import annotations

import logging
from typing import Any

from luban.config.loader import load_env_secrets, redact_secrets
from luban.config.paths import LubanPaths

LOGGER_NAME = "luban"


class SecretRedactingFilter(logging.Filter):
    """在日志记录格式化阶段对消息与异常文本执行原地脱敏的日志过滤器。

    Attributes:
        extra_secrets: 需要额外精确匹配的明文密钥元组，通常来源于当前运行目录的 `.env` 文件。
    """

    def __init__(self, extra_secrets: tuple[str, ...] = ()) -> None:
        """初始化日志脱敏过滤器。

        Args:
            extra_secrets: 需要额外精确脱敏的明文密钥元组，默认为空元组。
        """
        super().__init__()
        self.extra_secrets = extra_secrets

    def filter(self, record: logging.LogRecord) -> bool:
        """原地脱敏日志记录的格式化消息和已缓存的异常堆栈文本。

        先展开 `record.getMessage()` 并脱敏回写至 `record.msg`，同时清空 `record.args` 避免
        后续重复格式化；若已存在 `record.exc_text` 也会同步脱敏。方法始终返回 `True` 以放行记录。

        Args:
            record: 标准库 `logging` 传入的单条日志记录对象。

        Returns:
            bool: 始终返回 `True`，表示仅执行脱敏而不丢弃该条日志。
        """
        rendered = record.getMessage()
        record.msg = redact_secrets(rendered, self.extra_secrets)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text, self.extra_secrets)
        return True


class SecretRedactingFormatter(logging.Formatter):
    """在格式化阶段覆盖正文、异常堆栈与调用栈信息的全链路脱敏格式化器。

    相比仅在过滤阶段处理消息，该格式化器同时拦截 `formatException`、`formatStack` 与
    `format`，确保异常回溯在缓存到 `LogRecord` 之前就已完成脱敏，避免多处理器复用
    `exc_text` 时发生密钥泄露。

    Attributes:
        extra_secrets: 需要额外精确匹配的明文密钥元组。
    """

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        *,
        extra_secrets: tuple[str, ...] = (),
    ) -> None:
        """初始化日志脱敏格式化器。

        Args:
            fmt: 日志消息格式模板字符串，传给父类 `logging.Formatter`。
            datefmt: 时间格式字符串，传给父类 `logging.Formatter`。
            extra_secrets: 需要额外精确脱敏的明文密钥元组，默认为空元组。
        """
        super().__init__(fmt=fmt, datefmt=datefmt)
        self.extra_secrets = extra_secrets

    def formatException(self, ei: Any) -> str:
        """格式化异常回溯信息并在返回前执行密钥脱敏。

        Args:
            ei: 标准 `sys.exc_info()` 风格的异常信息三元组。

        Returns:
            str: 已脱敏的异常回溯文本。
        """
        return redact_secrets(super().formatException(ei), self.extra_secrets)

    def formatStack(self, stack_info: str) -> str:
        """格式化调用栈文本并在返回前执行密钥脱敏。

        Args:
            stack_info: 原始调用栈字符串。

        Returns:
            str: 已脱敏的调用栈文本。
        """
        return redact_secrets(super().formatStack(stack_info), self.extra_secrets)

    def format(self, record: logging.LogRecord) -> str:
        """渲染整条日志记录并对最终输出字符串执行密钥脱敏。

        Args:
            record: 待格式化的日志记录对象。

        Returns:
            str: 已脱敏的最终单条日志文本。
        """
        return redact_secrets(super().format(record), self.extra_secrets)


def setup_logging(
    paths: LubanPaths,
    *,
    level: str = "INFO",
    include_gateway: bool = False,
) -> logging.Logger:
    """配置 `luban` 日志器的文件输出处理器并启用自动密钥脱敏。

    功能描述：
        1. 确保 `paths.logs_dir` 目录存在，并从 `paths.env_file` 收集长度不少于 4 的密钥值
           构造共享的 `SecretRedactingFormatter`；
        2. 清空并关闭 `luban` 日志器上已挂载的旧处理器，关闭向上级 root 日志器传播，防止
           重复输出或句柄泄漏；
        3. 默认挂载 `agent.log`（按 `level` 级别记录）与 `errors.log`（仅记录 `WARNING` 及
           以上级别），在 `include_gateway=True` 时额外挂载 `gateway.log`。

    Args:
        paths: Luban 运行时路径集合，决定日志目录与 `.env` 密钥来源。
        level: 日志级别名称字符串（不区分大小写，如 `"INFO"`、`"DEBUG"`），无效值回退为 `INFO`。
        include_gateway: 是否额外创建写入 `gateway.log` 的文件处理器，默认关闭。

    Returns:
        logging.Logger: 已完成配置的 `luban` 日志器实例。
    """
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    secrets = tuple(v for v in load_env_secrets(paths).values() if len(v) >= 4)
    formatter = SecretRedactingFormatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        extra_secrets=secrets,
    )

    logger = logging.getLogger(LOGGER_NAME)
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    logger.setLevel(numeric_level)
    logger.propagate = False

    def _add_file_handler(filename: str, handler_level: int) -> None:
        """为 `luban` 日志器创建并挂载带脱敏格式化器的 UTF-8 文件处理器。"""
        handler = logging.FileHandler(paths.logs_dir / filename, encoding="utf-8")
        handler.setLevel(handler_level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    _add_file_handler("agent.log", numeric_level)
    _add_file_handler("errors.log", logging.WARNING)
    if include_gateway:
        _add_file_handler("gateway.log", numeric_level)

    return logger
