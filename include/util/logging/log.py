import datetime
import os
import logging.handlers
import sys
import traceback

from util import Const
from util.Const import isVps


my_logger: logging.Logger = None


def setupCustomLogger(name):
    global my_logger
    print("Setting up logging .. filename: {0}".format(name))
    os.makedirs(Const.LOGS_PATH, exist_ok=True)
    log_file = Const.LOGS_PATH + "{0}.log".format(name)

    log_file_max_size = 1024 * 1024 * 50
    log_num_backups = 1
    log_format = "%(asctime)s [%(levelname)s]: %(message)s"

    date_format = "%Y-%m-%d %H:%M:%S"

    info_file = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=log_file_max_size, backupCount=log_num_backups)
    info_file.setLevel(logging.INFO)
    formatter = logging.Formatter(log_format, datefmt=date_format)
    info_file.setFormatter(formatter)

    log_file = log_file.replace(".log", "_debug.log")
    debug_file = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=log_file_max_size, backupCount=log_num_backups)
    debug_file.setLevel(logging.DEBUG)
    debug_formatter = logging.Formatter(log_format, datefmt=date_format)
    debug_file.setFormatter(debug_formatter)


    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.DEBUG)
    log_formatter = logging.Formatter(log_format, datefmt=date_format)
    console_handler.setFormatter(log_formatter)

    my_logger = logging.getLogger(name)
    my_logger.setLevel(logging.DEBUG)
    if len(my_logger.handlers) != 3:
        my_logger.addHandler(debug_file)
        my_logger.addHandler(info_file)
        my_logger.addHandler(console_handler)

    return my_logger


"""
create table if not exists flask_log(
    id serial primary key,
    timestamp timestamp,
    log_level log_level,
    message varchar
);
"""


def persistLogMessage(msg, debug_level):
    from db import db_execute

    insert = "INSERT INTO flask_log (timestamp, log_level, message) values(%s, %s, %s)"
    data = datetime.datetime.now().timestamp(), debug_level, msg
    db_execute.executeSql(insert, data)


def logMessage(message, debug_level=logging.INFO):
    global my_logger
    try:
        my_logger.log(debug_level, message)
    except Exception:
        log_name = sys.argv[1] if len(sys.argv) > 1 else sys.argv[0].split("/")[-1].replace(".py", "")
        if log_name == "run" or log_name == "-b":
            log_name = "flask"
        setupCustomLogger(log_name)
        if my_logger is None:
            print(message)
        else:
            my_logger.log(debug_level, message)


def logConfigException(e):
    debug_str = "[CONFIG EXCEPTION]\t" + str(e)
    logMessage(debug_str, logging.ERROR)


def shouldSendExceptionMessage(e):
    """
    :param e:
    :return:
    """
    ignore_strings = ["connection aborted", "NoSuchElementException", "WebDriverException",
                      "timed out", "ConnectionError", "keyboardinterrupt", "HTTPSConnectionPool", "OSError",
                      "ServerError", "received 500", "received 503", "received 504", "received 404", "received 429",
                      "connection broken", "RATELIMIT:", "exceptions.InvalidSessionIdException", "UndefinedTable",
                      "t4_"]
    for ignored in ignore_strings:
        if ignored.lower() in str(e).lower():
            return False
    return True


def logDbException(*args, **kwargs):
    from util.logging.exception_handler import logDbException as persistDbException

    return persistDbException(*args, **kwargs)


def logException(e, subject=None):
    exception_string = getExceptionStackTrace()
    logMessage(exception_string, logging.ERROR)
    logDbException(type(e))
    if subject and shouldSendExceptionMessage(e) and isVps():
        from util.logging.notify import notifyError
        notifyError(subject, exception_string)


def getExceptionStackTrace(exc_type=None, value=None, tb=None):
    if not exc_type:
        exc_type, value, tb = sys.exc_info()
    exc_str = ""
    trace_list = traceback.format_exception(exc_type, value, tb)

    for next_str in trace_list:
        if (Const.BASE_PATH in next_str
                and "/venv/" not in next_str and "/.venv/" not in next_str):
            exc_str += f"**{next_str.strip()}**\n\n"
        else:
            exc_str += f"{next_str}\n"
    return exc_str
