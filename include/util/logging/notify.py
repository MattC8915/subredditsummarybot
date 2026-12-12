"""
Centralized error notification module.

Replaces sendMessageToRedditor(Const.OPERATOR_REDDIT_USERNAME, ...) calls throughout the codebase.
Writes error notifications to a dedicated log file for easy monitoring.
"""
import datetime
import logging
import logging.handlers
import os
from util import Const

_ERROR_LOG_PATH = os.path.join(Const.BASE_PATH, "errorlog.log")

_notify_logger: logging.Logger = None


def _getLogger():
    global _notify_logger
    if _notify_logger is None:
        _notify_logger = logging.getLogger("error_notify")
        _notify_logger.setLevel(logging.ERROR)
        handler = logging.handlers.RotatingFileHandler(
            _ERROR_LOG_PATH, maxBytes=10 * 1024 * 1024, backupCount=2
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)
        _notify_logger.addHandler(handler)
    return _notify_logger


def notifyError(subject: str, body: str = ""):
    """
    Log an error notification that previously went to example_operator's Reddit inbox.

    Args:
        subject: Short description of the error (was the Reddit message subject)
        body: Detailed error information (was the Reddit message body)
    """
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = f"SUBJECT: {subject}"
    if body and body not in ("x", "xx", "k"):
        message += f"\nBODY: {body}"
    _getLogger().error(message)
    try:
        from util.logging.log import logMessage
        logMessage(f"[ERROR NOTIFY] {subject}", logging.WARNING)
    except Exception:
        pass
