import logging
import os
import sys
from datetime import datetime

from db.alchemy.alchemy_engine import getAlchemySession
from db.alchemy.int_stats_model import StatCategoryEnum, IntStats
from db.metric_stats import getStatsForCategory
from util.Const import isVps
from util.logging import log
from util.logging.notify import notifyError
from util.seleniumUtils import closeChromeDriver

MODUS_OPERANDI = None


def setCurrentMode(mode):
    global MODUS_OPERANDI
    MODUS_OPERANDI = mode
    log.logMessage(f"Current mode: {mode}")


def getCurrentMode():
    global MODUS_OPERANDI
    return MODUS_OPERANDI


def logDbException(exc_type, handledRateLimit=False):
    job = os.environ.get("JOB_NAME") or getCurrentMode() or "unknown"
    exc_type = f"{exc_type} | job={job}"
    if handledRateLimit:
        exc_type += " | event=handled_rate_limit"
    log.logMessage("Logging exception in int_stats. Using identifier: " + exc_type)
    session = None
    try:
        session = getAlchemySession()
        try:
            session.rollback()
        except Exception:
            pass
        today = datetime.now()
        cat = StatCategoryEnum.exceptions
        existing: IntStats = getStatsForCategory(cat, date=today, identifier=exc_type, session=session)
        if existing:
            existing.value += 1
        else:
            existing = IntStats(today, cat, 1, exc_type)
        session.merge(existing)
        session.commit()
    except Exception as e:
        log.logMessage("\t failed: " + str(e))
        try:
            session.rollback()
        except Exception:
            pass


def defaultExceptionHandler(exctype, value, tb):
    global MODUS_OPERANDI
    closeChromeDriver()

    log_message = "Uncaught Error. type: [{0}] value:\n[{1}]".format(exctype, value)
    log_message += log.getExceptionStackTrace(exctype, value, tb)
    log.logMessage(log_message, logging.ERROR)
    logDbException(exctype)
    if isVps():
        if log.shouldSendExceptionMessage(log_message):
            notifyError(
                f"Uncaught exception in subredditsummarybot. Current mode: {MODUS_OPERANDI}",
                log_message)
            return
    sys.__excepthook__(exctype, value, tb)
    sys.exit(1)
