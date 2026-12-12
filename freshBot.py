"""
Bot for creating daily/weekly roundups of a subreddit based on user-defined keywords
"""
import datetime
import json
import logging
import os
import sys
import time


_QUEUE_LOG_FORMAT = "%(levelname)s %(name)s %(message)s"


def _configureRedditPmQueueLogging():
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(_QUEUE_LOG_FORMAT))
    for loggerName in ("roundup.reddit_pm_queue", "roundup.reddit_pm_delivery",
                       "reddit.reddit_pm_transport"):
        queueLogger = logging.getLogger(loggerName)
        if not queueLogger.handlers:
            queueLogger.addHandler(handler)
        queueLogger.setLevel(logging.INFO)
        queueLogger.propagate = False


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "removeold":
    from top_level_commands.remove_old import main as removeOldMain
    sys.exit(removeOldMain())

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "reddit-pm-cutover-reconcile":
    _configureRedditPmQueueLogging()
    from roundup.reddit_pm_delivery import cutoverReconciliationMain
    sys.exit(cutoverReconciliationMain(sys.argv[2:]))

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] in {
        "reddit-pm-dispatch", "reddit-pm-status", "reddit-pm-requeue"}:
    _configureRedditPmQueueLogging()
    from roundup.reddit_pm_queue import queueCommandMain
    sys.exit(queueCommandMain(sys.argv[1], sys.argv[2:]))

from config_util.config_util import deleteExistingConfigsForUser, getAllPremadeFiles
from db.alchemy.alchemy_engine import getAlchemySession
from db.alchemy.int_stats_model import StatCategoryEnum, IntStats
from db.db_get_posts import getPostsById
from db.rr_db_helper import cleanUpCodes
from reddit.post_to_reddit import getSummarybotReddit, getDeliveryReddit, DELIVERY_BOT_USERNAME
from roundup.gather_posts import redditInfoEndpoint, getAllSubs, getPostsOfType, chunks, getTopPosts, getSubreddit, \
    getCommentsFromTopPosts
from roundup.score_refresh import createScoreRefreshSession
from util.Const import MatcherType, summarybot_dbname, RoundupPostsTable

from db.db_execute import close_db_connection, setupDbConnection, executeSqlFetchOne, executeSql, executeSqlFetchAll
from db.premade_config_db_helper import reloadPremade
from db.user_config_db_helper import getJsonForUser, getAllUsernames
from top_level_commands.commands import checkMessages, checkChats, updateFlairAndScore, \
    sendDailyMail, sendWeeklyMail, printStats, sendRoundupLinks

from top_level_commands.recurring_posts import makeRecurringPosts
from util.logging.exception_handler import defaultExceptionHandler, setCurrentMode, getCurrentMode
from util.logging.log import setupCustomLogger, logMessage, logException
from util.seleniumUtils import closeChromeDriver, initializeWebDriver, runWithChromeDriverCleanup
from util import Const




def doStats():
    printStats(False)
    printStats(True)

    select = f"SELECT count(*) FROM {Const.RR_USER_TABLE}"
    result = executeSqlFetchOne(select, None)
    logMessage(f"RR users: [{result[0]}]")

    usernames = getAllUsernames()
    logMessage(f"Unique usernames: [{len(usernames)}]")


def persistRuntime(runtime, mode):
    int_stats = IntStats(datetime.datetime.now(), StatCategoryEnum.runtime, runtime.seconds, mode)
    getAlchemySession().merge(int_stats)
    getAlchemySession().commit()


def updateMulti(name, sub):
    insert = ("insert into multireddit (name, subreddit) VALUES (%s, %s) "
              "ON CONFLICT ON CONSTRAINT multireddit_name_subreddit_key DO NOTHING")
    data = (name, sub)
    executeSql(insert, data)


def getSubsForMulti(name):
    select = "SELECT subreddit from multireddit where name = %s"
    result = executeSqlFetchAll(select, (name,))
    return [r[0].lower() for r in result]


def createMulti(matcher_type):
    if not Const.SUMMARY_BOT_USERNAME:
        raise ValueError("Configure SUMMARYBOT_USERNAME before creating a multireddit")
    reddit = getSummarybotReddit()
    multi = None
    if matcher_type == MatcherType.POST:
        multi_name = "p2"
        multi = reddit.multireddit(redditor=Const.SUMMARY_BOT_USERNAME, name=multi_name)
    else:
        multi_name = "comments"
    existing_subs = getSubsForMulti(multi_name)
    subs_to_add = [s for s in getAllSubs(matcher_type) if s.lower() not in existing_subs]
    for next_chunk in chunks(subs_to_add, 10):
        next_subs = []
        for s in next_chunk:
            try:
                sub_obj = getSubreddit(s).subscribers
                next_subs.append(s)
            except Exception as e:
                logMessage(f"failed to create {s}")
                continue

        logMessage(f"Adding {len(next_subs)} new subreddits to multi: {[s for s in next_subs]}")
        if not multi:
            multi = reddit.multireddit.create(display_name=multi_name, subreddits=next_subs)
            for sub in next_subs:
                updateMulti(multi_name, sub)
        else:
            for sub in next_subs:
                logMessage("next: " + sub)
                multi.add(subreddit=sub)
                updateMulti(multi_name, sub)
        time.sleep(5)


def savePremadesToJson():
    premades = getAllPremadeFiles()
    target = os.environ.get("SUMMARYBOT_PREMADES_EXPORT_PATH", os.path.join(Const.BASE_PATH, "premades.json"))
    with open(target, "w") as output:
        json.dump(premades, output)


def closeScoreRefreshSession(refreshSession):
    if refreshSession is None:
        return
    try:
        refreshSession.close()
    except Exception as e:
        logException(e, "exception closing score refresh session")


def checkDeliveryMessages(refreshSession=None):
    reddit = getDeliveryReddit()
    if reddit is not None:
        checkMessages(refreshSession=refreshSession, reddit=reddit, botUsername=DELIVERY_BOT_USERNAME)


def main():
    sys.excepthook = defaultExceptionHandler
    start_time = datetime.datetime.now()
    started_str = f'started at {start_time}'
    producerError = None
    setupCustomLogger(sys.argv[1])
    if len(sys.argv) < 1:
        logMessage('NO ARGUMENTS WERE GIVEN')
        return
    setupDbConnection(summarybot_dbname, True)
    logMessage('Command line args: {0}'.format(sys.argv), logging.INFO)
    setCurrentMode(sys.argv[1])
    if sys.argv[1] == 'topdaily':
        getTopPosts('day', None, 5, reverse_sort=True)
    if sys.argv[1] == 'topdaily_smallsubs':
        getTopPosts('day', None, 5, reverse_sort=False, job_identifier='topPosts_day_smallsubs')
    elif sys.argv[1] == 'tophourly':
        getTopPosts('hour', None, 20, reverse_sort=False)
    elif sys.argv[1] == 'getcomments':
        getPostsOfType(MatcherType.COMMENT, 1)
    elif sys.argv[1] == 'getcomments_reverse':
        getPostsOfType(MatcherType.COMMENT, 1, reverse_sort=True)
    elif sys.argv[1] == 'getcomments_from_posts':
        getCommentsFromTopPosts()
    elif sys.argv[1] == 'getposts':
        getPostsOfType(MatcherType.POST, 1)
    elif sys.argv[1] == 'getposts_reverse':
        getPostsOfType(MatcherType.POST, 1, reverse_sort=True)
    elif sys.argv[1] == 'messages':
        setCurrentMode('check messages')
        refreshSession = createScoreRefreshSession()
        try:
            inboxErrors = []
            for account, pollInbox in (('summarybot', lambda: checkMessages(refreshSession=refreshSession)), (DELIVERY_BOT_USERNAME, lambda: checkDeliveryMessages(refreshSession=refreshSession))):
                try:
                    pollInbox()
                except Exception as error:
                    inboxErrors.append(error)
                    logException(error, f'exception checking {account} inbox')
            if inboxErrors:
                raise inboxErrors[0]
        finally:
            closeScoreRefreshSession(refreshSession)
    elif sys.argv[1] == 'chats':
        setCurrentMode('Check chats')
        initializeWebDriver(True)
        try:
            checkChats()
        finally:
            closeChromeDriver()
    elif sys.argv[1] == 'cleanup':
        cleanUpCodes()
    elif sys.argv[1] == 'recurring':
        setCurrentMode('recurring posts')
        try:
            sub = sys.argv[2]
        except Exception:
            sub = None
        refreshSession = createScoreRefreshSession()
        try:
            makeRecurringPosts(sub, refreshSession=refreshSession)
        finally:
            closeScoreRefreshSession(refreshSession)
    elif sys.argv[1] == 'get-json':
        try:
            user = sys.argv[2]
        except Exception:
            user = input('Enter a username')
        the_json = getJsonForUser(user)
        if the_json:
            logMessage(json.dumps(the_json, indent=4, sort_keys=True))
        else:
            logMessage('User has no config')
    elif sys.argv[1] == 'updateflair':
        try:
            subreddit = sys.argv[2]
        except IndexError:
            subreddit = None
        refreshSession = createScoreRefreshSession()
        try:
            updateFlairAndScore(subreddit, MatcherType.POST, refreshSession=refreshSession)
            updateFlairAndScore(subreddit, MatcherType.COMMENT, refreshSession=refreshSession)
        finally:
            closeScoreRefreshSession(refreshSession)
    elif sys.argv[1] == 'help':
        logMessage('TODO document the different commands', logging.INFO)
    elif sys.argv[1] == 'sendmail':
        sendRoundupLinks()
        pass
    elif sys.argv[1] == 'dailymail':
        deliveryDate = Const.getEmailDeliveryDate()
        mail_time = datetime.datetime.now().hour
        mail_time += 2
        logMessage(f'MAIL DAILY ENTRY POINT. mail time: {mail_time}', logging.INFO)
        refreshSession = createScoreRefreshSession()
        try:
            try:
                if len(sys.argv) > 2:
                    try:
                        subs = sys.argv[3:]
                    except Exception:
                        subs = None
                    sendDailyMail(mail_time, user=sys.argv[2], subs=subs, deliveryDate=deliveryDate, refreshSession=refreshSession)
                else:
                    sendDailyMail(mail_time, deliveryDate=deliveryDate, refreshSession=refreshSession)
            except Exception as e:
                logException(e, 'exception mailing daily')
                producerError = e
        finally:
            closeScoreRefreshSession(refreshSession)
    elif sys.argv[1] == 'weeklymail':
        deliveryDate = Const.getEmailDeliveryDate()
        mail_time = datetime.datetime.now().hour + 2
        logMessage(f'MAIL WEEKLY ENTRY POINT. mail time: {mail_time}', logging.INFO)
        refreshSession = createScoreRefreshSession()
        try:
            try:
                if len(sys.argv) > 2:
                    sendWeeklyMail(mail_time, user=sys.argv[2], deliveryDate=deliveryDate, refreshSession=refreshSession)
                else:
                    sendWeeklyMail(mail_time, deliveryDate=deliveryDate, refreshSession=refreshSession)
            except Exception as e:
                logException(e, 'exception mailing weekly')
                producerError = e
        finally:
            closeScoreRefreshSession(refreshSession)
    elif sys.argv[1] == 'automod':
        logMessage('Oops nothing happened')
    elif sys.argv[1] == 'save_premades_js':
        savePremadesToJson()
    elif sys.argv[1] == 'create-premades':
        pass
    elif sys.argv[1] == 'stats':
        logMessage('STATS ENTRY POINT', logging.INFO)
        doStats()
    elif sys.argv[1] == 'test':
        setCurrentMode('test')
    elif sys.argv[1] == 'ingest':
        ids = [arg for arg in sys.argv[2:]]
        redditInfoEndpoint(ids)
    elif sys.argv[1] == 'ingest_comment':
        ids = [arg for arg in sys.argv[2:]]
        redditInfoEndpoint(ids, True)
    elif sys.argv[1] == 'regex':
        pass
    elif sys.argv[1] == 'reload':
        try:
            premade_name = sys.argv[2]
            setCurrentMode('reload ' + premade_name)
        except Exception:
            premade_name = None
        reloadPremade(premade_name)
    else:
        logMessage('unknown argument given: {0}'.format(str(sys.argv)))
    runtime = datetime.datetime.now() - start_time
    logMessage(f'Done for now. {started_str}. Runtime: [{runtime}]')
    logMessage('\n')
    persistRuntime(runtime, getCurrentMode())
    close_db_connection()
    if producerError is not None:
        raise producerError


if __name__ == '__main__':
    main()

