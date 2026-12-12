import datetime
import json
import logging
import time
import urllib.parse
import re

import prawcore
from prawcore import ServerError
import psycopg2
import requests
from praw.exceptions import APIException
from tabulate import tabulate
from bs4 import BeautifulSoup

from db import db_execute as dbe
from config_util import config_util
from db import message_db_helper
from db import user_config_db_helper as ucdbh
from reddit import handle_messages
from reddit import post_to_reddit
from roundup import reddit_pm_delivery
from roundup.producer_observability import ProducerReport
from roundup.create_and_send_roundup import createRoundups, RoundupProducerFailure, updatePostScores
from roundup.gather_posts import getSleepInterval, getAllSubs
from roundup.roundup_message_renderer import getDayHeader, getDayRangeHeaderForTitle, \
    renderRoundupLinksMessage
from db.db_get_posts import getPostsSinceTimestamp
from util import Const
from util.Const import isVps, MatcherType, MailFrequency, RoundupTable
from util.logging.log import logMessage, logException
from util.logging.notify import notifyError
from util.misc_util import getRandomTime, sane_lstrip
from util.seleniumUtils import getJsDerivedHtml, findPropertyInSoupList, key_for_returning_item, \
    enterTextIntoHtmlElement, getCurrentChromeDriverSoup, clickOnSoupElement, findByXpath


def addUserToBeta(author):
    logMessage("Adding user [%s] to beta".format(author))
    insert = "INSERT into beta_users (username) values (%s)"
    data = author,
    dbe.executeSql(insert, data)


def attachConfigIdToRRUser(author):
    select = f"SELECT {Const.RedditAccounts.USER_ID_COLUMN} " \
             f"FROM {Const.REDDIT_ACCOUNTS_TABLE} " \
             f"WHERE {Const.RedditAccounts.USERNAME_COLUMN} = %s"
    data = author,
    result = dbe.executeSqlFetchOne(select, data)
    if result:
        user_id = result[0]
        select_uc = f"SELECT id " \
                    f"FROM {Const.CONFIG_TABLE} " \
                    f"WHERE {Const.ConfigTable.USERNAME_COLUMN} = %s"
        config_ids = dbe.executeSqlFetchAll(select_uc, data)
        for cid in config_ids:
            cid = cid[0]
            insert = f"INSERT INTO {Const.RR_USER_CONFIG_TABLE} " \
                     f"({Const.RRUserIdUserConfigTable.RR_USER_ID_COLUMN}, " \
                     f"{Const.RRUserIdUserConfigTable.CONFIG_ID_COLUMN}) " \
                     f"VALUES (%s, %s)"
            data = user_id, cid
            try:
                dbe.executeSql(insert, data)
            except psycopg2.errors.UniqueViolation as e:
                pass


def isDeleteMessage(subject_token):
    subject_token = subject_token.strip()
    return subject_token == "delete" or subject_token == "stop" or subject_token == "unsubscribe"


def isDeleteReply(body):
    return body == "delete" or body == "stop" or body == "unsubscribe"


def shouldIgnoreAuthor(author):
    return bool(author and handle_messages.shouldNotRespond(author))


def shouldGetPostsOfType(subreddit, matcher_type):
    select = "SELECT * FROM config " \
             "LEFT OUTER JOIN matcher ON config.id = matcher.config_id " \
             "WHERE config.subreddit = %s and matcher.matcher_type = %s"
    data = (subreddit, matcher_type)
    result = dbe.executeSqlFetchAll(select, data)
    return result is not None and len(result) > 0


def getSubjectBodyTokens(inbox_msg, subject=None, body=None):
    subject = inbox_msg.subject if subject is None else subject
    subject = subject.lower().strip()
    if subject[:3] == "re:":
        subject = sane_lstrip(subject, "re: ")
    subject = subject.replace("\"", "").replace("'", "").replace("’", "").replace(">", "").replace("<", "") \
        .replace("+", " ")
    subject_tokens = subject.split(" ")
    subject_tokens = [s.lower().strip() for s in subject_tokens]

    body = handle_messages.cleanMessageBody(inbox_msg.body) if body is None else body
    body_tokens = body.split(" ")
    body_tokens = [s.lower().strip() for s in body_tokens]

    return subject, subject_tokens, body, body_tokens


def checkMessages(refreshSession=None, reddit=None, botUsername=None):
    """
    Entry point for checking messages
        set json: message contains json to be parsed
        set <sub name> simple config
        fresh: give this user the fresh config
        get: return this user's json config
        delete: remove this user from db
        delete <sub>: remove this sub from user's config
    :return:
    """
    logMessage(f"Checking messages {botUsername or 'summarybot'}", logging.INFO)
    num_messages = 0
    count = 0
    chat_invites_detected = 0
    chat_invites_processed = 0
    chat_invites_new = 0
    chat_invites_existing = 0
    all_messages = []
    for inbox_msg in handle_messages.getInboxMessages(reddit=reddit):
        all_messages.append(inbox_msg)
    sorted_messages = sorted(all_messages, key=lambda x: int(x.created_utc), reverse=False)
    logMessage(f'Fetched {len(sorted_messages)} messages from inbox', logging.INFO)
    for inbox_msg in sorted_messages:
        count += 1
        logMessage(f'Looking at [{inbox_msg.subject}], from: [{inbox_msg.author}], timestamp: [{str(datetime.datetime.fromtimestamp(inbox_msg.created_utc))}]')
        if inbox_msg.author is None:
            logMessage('Ignoring message without an author. id: [{0}] subject: {1}'.format(inbox_msg.id, inbox_msg.subject))
            continue
        author = inbox_msg.author.name if inbox_msg.author else None
        if shouldIgnoreAuthor(str(author)):
            logMessage(f'ignoring message from {str(author)}')
            continue
        try:
            converted_context = handle_messages.getConvertedRoundupContext(inbox_msg, reddit=reddit, botUsername=botUsername)
            if inbox_msg.subject == '[direct chat room]' and (not converted_context) and (getattr(inbox_msg, 'parent_id', None) or getattr(inbox_msg, 'first_message_name', None) or handle_messages.cleanMessageBody(inbox_msg.body) in ('daily', 'weekly')):
                logMessage('Skipping unverified converted PM reply: {0}'.format(inbox_msg.id), logging.INFO)
                continue
            if converted_context and inbox_msg.body.strip().lower() not in ('daily', 'weekly', 'delete', 'stop', 'unsubscribe') and (not handle_messages.isExplicitDeleteCommand(inbox_msg.body)):
                logMessage('Skipping unsupported converted PM reply: {0}'.format(inbox_msg.id), logging.INFO)
                continue
            already_replied = handle_messages.alreadyReplied(inbox_msg, reddit=reddit, botUsername=botUsername) if converted_context or 'override' not in inbox_msg.body else False
        except KeyError as e:
            parentName = getattr(inbox_msg, 'first_message_name', None)
            if not isinstance(parentName, str) or not re.fullmatch('t4_[a-z0-9]+', parentName) or e.args != (parentName,):
                raise
            logMessage('Skipping unavailable PM context account={0} messageId={1} parent={2}'.format(botUsername, inbox_msg.id, parentName), logging.WARNING)
            continue
        except ServerError as e:
            logMessage('ServerError when checking if already replied for message id: {0}, subject: {1}. Skipping message. Error: {2}'.format(inbox_msg.id, inbox_msg.subject, str(e)), logging.ERROR)
            continue
        if not already_replied and (not converted_context) and handle_messages.isChatInvite(inbox_msg):
            chat_invites_detected += 1
            is_new_msg = message_db_helper.isNewMessage(inbox_msg)
            if is_new_msg:
                chat_invites_new += 1
                logMessage(f"Processing NEW chat invite from {author} (subject: '{inbox_msg.subject}')", logging.INFO)
            else:
                chat_invites_existing += 1
                logMessage(f"Processing EXISTING chat invite from {author} (subject: '{inbox_msg.subject}') - was seen before but not processed as chat invite", logging.INFO)
            subject, subject_tokens, body, body_tokens = getSubjectBodyTokens(inbox_msg)
            if body and len(body.strip()) > 0:
                is_delete = False
                if len(body_tokens) > 0:
                    first_token = body_tokens[0].lower().strip()
                    is_delete = isDeleteMessage(first_token) or first_token in ['delete', 'stop', 'unsubscribe']
                if not is_delete:
                    body_cleaned = body.strip().lower()
                    is_delete = isDeleteReply(body_cleaned) or body_cleaned in ['delete', 'stop', 'unsubscribe']
                if is_delete:
                    logMessage(f'Detected delete command in chat invite from {author}, processing as delete', logging.INFO)
                    handle_messages.delete_message_received(author, body, body_tokens, inbox_msg)
                    chat_invites_processed += 1
                else:
                    try:
                        frequency = MailFrequency(body_tokens[1]) if len(body_tokens) > 1 else MailFrequency.WEEKLY
                    except ValueError:
                        frequency = MailFrequency.WEEKLY
                    subreddit = handle_messages.receivedChatMessage(author, inbox_msg.body)
                    if not subreddit and subject_tokens:
                        subreddit = handle_messages.receivedChatMessage(author, subject)
                    if subreddit:
                        chat_invites_processed += 1
                        logMessage(f'Successfully processed chat invite from {author} for subreddit {subreddit} (frequency: {frequency.value})', logging.INFO)
                        handle_messages.replyToUserSet(inbox_msg, author, subreddit, frequency)
                    else:
                        logMessage(f'Could not process chat invite from {author} with body: {body[:100]}', logging.DEBUG)
            else:
                logMessage(f'Chat invite from {author} has no body content', logging.DEBUG)
            if is_new_msg:
                message_db_helper.persistMessageInfo(inbox_msg)
            inbox_msg.mark_read()
            attachConfigIdToRRUser(author)
            continue
        if message_db_helper.isNewMessage(inbox_msg):
            message_db_helper.persistMessageInfo(inbox_msg)
            if already_replied:
                continue
            logMessage('New message from: {0} subject: {1}'.format(str(inbox_msg.author), inbox_msg.subject), logging.INFO)
            num_messages += 1
            reply_subject = converted_context[0] if converted_context else inbox_msg.subject
            reply_body = inbox_msg.body.strip().lower() if converted_context else None
            subject, subject_tokens, body, body_tokens = getSubjectBodyTokens(inbox_msg, reply_subject, reply_body)
            if author == 'AutoModerator':
                inbox_msg.mark_read()
            if subject == 'comment reply' or subject == 'username mention' or subject == 'post reply':
                continue
            elif subject == 'roundup':
                sendDailyMail(24, author, force_send=True, refreshSession=refreshSession)
            elif subject == 'weekly roundup' or subject == 'week roundup' or subject == 'roundup weekly':
                sendWeeklyMail(24, author, force_send=True, refreshSession=refreshSession)
            elif isDeleteMessage(subject_tokens[0]):
                logMessage(f'Processing delete message from [{author}], message timestamp [{inbox_msg.created_utc}]', logging.INFO)
                handle_messages.delete_message_received(author, subject, subject_tokens, inbox_msg)
            elif isDeleteMessage(body_tokens[0]):
                logMessage(f'Processing delete message from [{author}], message timestamp [{inbox_msg.created_utc}]', logging.INFO)
                if converted_context:
                    handle_messages.delete_message_received(author, body, body_tokens, inbox_msg, exact_targets=True)
                else:
                    handle_messages.delete_message_received(author, body, body_tokens, inbox_msg)
            elif isDeleteReply(body):
                logMessage(f'Processing delete reply from [{author}], message timestamp [{inbox_msg.created_utc}]', logging.INFO)
                subreddit = handle_messages.getSubredditFromMessageSubject(subject)
                del_message = 'delete {0}'.format(subreddit)
                handle_messages.delete_message_received(author, del_message, del_message.split(), inbox_msg)
            elif body_tokens[0] == 'delete':
                logMessage(f'Processing delete message from [{author}], message timestamp [{inbox_msg.created_utc}]', logging.INFO)
                handle_messages.delete_message_received(author, body, body_tokens, inbox_msg)
            elif Const.OPERATOR_REDDIT_USERNAME and author == Const.OPERATOR_REDDIT_USERNAME and 'get ' in subject and (len(subject_tokens) > 1):
                handle_messages.manual_get_message(subject, inbox_msg)
            elif subject == 'get':
                post_to_reddit.noLongerSupportedMessage(inbox_msg)
            elif subject == 'set json':
                post_to_reddit.noLongerSupportedMessage(inbox_msg)
            elif subject_tokens[0] == 'set' or subject_tokens[0] == 'custom':
                post_to_reddit.noLongerSupportedMessage(inbox_msg)
            elif Const.OPERATOR_REDDIT_USERNAME and author == Const.OPERATOR_REDDIT_USERNAME and 'manual set' in subject and (len(subject_tokens) > 1):
                handle_messages.manual_set_message(subject, body, inbox_msg)
            elif not converted_context and handle_messages.lookForPremadeInSubject(subject_tokens, author, inbox_msg):
                logMessage('Saved premade {0} for user {1}'.format(str(subject_tokens), str(author)))
            elif body.strip('.') == 'weekly':
                handle_messages.weeklyReplyReceived(str(inbox_msg.author), reply_subject, inbox_msg, exact_target=bool(converted_context))
            elif body.strip('.') == 'daily':
                handle_messages.dailyReplyReceived(str(inbox_msg.author), reply_subject, inbox_msg, exact_target=bool(converted_context))
            else:
                subreddit_from_re = handle_messages.getSubredditFromMessageSubject(inbox_msg.subject)
                sub_name = None
                if not subreddit_from_re and len(subject_tokens) > 0 and config_util.does_subreddit_exist(subject_tokens[0]):
                    sub_name = subject_tokens[0]
                if not sub_name:
                    sub_name = handle_messages.getSubredditFromMessageBody(inbox_msg.body)
                if sub_name:
                    daily_mail = False
                    if len(subject_tokens) > 1 and subject_tokens[1].lower() == 'daily':
                        daily_mail = True
                    elif len(body_tokens) > 1 and body_tokens[1].lower() == 'daily':
                        daily_mail = True
                    frequency = MailFrequency.DAILY if daily_mail else MailFrequency.WEEKLY
                    logMessage(f'Creating config for user [{author}], subreddit [{sub_name}], frequency [{frequency.value}], message timestamp [{inbox_msg.created_utc}]', logging.INFO)
                    config_util.createDefaultConfigForSub(sub_name, frequency, str(inbox_msg.author))
                    handle_messages.replyToUserSet(inbox_msg, str(inbox_msg.author), sub_name, frequency)
                else:
                    post_to_reddit.noLongerSupportedMessage(inbox_msg)
            inbox_msg.mark_read()
            attachConfigIdToRRUser(author)
        else:
            logMessage(f'\tignoring message')
    logMessage(f'Looked at: [{count}] messages, processed: [{num_messages}] new messages', logging.INFO)
    if chat_invites_detected > 0:
        logMessage(f'Chat invites: [{chat_invites_detected}] detected, [{chat_invites_processed}] successfully processed ([{chat_invites_new}] new, [{chat_invites_existing}] existing)', logging.INFO)


def createMessage(will_send):
    return renderRoundupLinksMessage(will_send)


def sendRoundupLinksToUser(user):
    return reddit_pm_delivery.sendRoundupLinksToUserSynchronously(user)


def sendRoundupLinks():
    """Scheduled links sweep: queue only, scoped to the project delivery date."""
    return reddit_pm_delivery.enqueueLongRoundupLinks(Const.getEmailDeliveryDate())


def sendDailyMail(mail_time, user=None, force_send=False, subs=None, deliveryDate=None, refreshSession=None):
    """
    Called when it's time to send mail, or when a user sends a message requesting a roundup
    :param force_send:
    :param mail_time:
    :param user:
    :return:
    """
    if deliveryDate is None:
        deliveryDate = Const.getEmailDeliveryDate()
    deliveryMode = Const.REDDIT_PM_PRODUCER_MODE_LEGACY if force_send else \
        Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE
    producerReport = ProducerReport(MailFrequency.DAILY, deliveryDate) \
        if deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE and not force_send else None
    try:
        mail_time = int(mail_time)
        if user is None:
            configs = ucdbh.getAllUserConfigs(mail_time, frequency=MailFrequency.DAILY,
                                              deliveryDate=deliveryDate)
        else:
            configs = ucdbh.getConfigsForUser(user, subs=subs)
        failures = []
        try:
            createRoundups(
                configs, frequency=MailFrequency.DAILY, force_send=force_send,
                deliveryDate=deliveryDate, refreshSession=refreshSession,
                deliveryMode=deliveryMode,
                **({"producerReport": producerReport} if producerReport is not None else {}),
            )
        except RoundupProducerFailure as error:
            failures.extend(error.failures)
        _finishScheduledRoundupsAndSweep(
            failures, MailFrequency.DAILY, force_send, deliveryDate, deliveryMode, producerReport
        )

    except RoundupProducerFailure:
        raise
    except Exception as error:
        if producerReport is not None:
            producerReport.abort(error)
        raise
    finally:
        if producerReport is not None:
            producerReport.finalize()


def sendWeeklyMail(mail_time, user=None, force_send=False, deliveryDate=None, refreshSession=None):
    if deliveryDate is None:
        deliveryDate = Const.getEmailDeliveryDate()
    deliveryMode = Const.REDDIT_PM_PRODUCER_MODE_LEGACY if force_send else \
        Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE
    producerReport = ProducerReport(MailFrequency.WEEKLY, deliveryDate) \
        if deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE and not force_send else None
    try:
        mail_time = int(mail_time)
        post_day = deliveryDate.strftime("%A").lower()
        if user is None:
            configs = ucdbh.getAllUserConfigs(mail_time, frequency=MailFrequency.WEEKLY,
                                              day_to_post=post_day, deliveryDate=deliveryDate)
        else:
            configs = [c for c in ucdbh.getConfigsForUser(user, subs=None) if c.day_to_post == post_day]
        failures = []
        try:
            createRoundups(
                configs, frequency=MailFrequency.WEEKLY, force_send=force_send,
                deliveryDate=deliveryDate, refreshSession=refreshSession,
                deliveryMode=deliveryMode,
                **({"producerReport": producerReport} if producerReport is not None else {}),
            )
        except RoundupProducerFailure as error:
            failures.extend(error.failures)
        _finishScheduledRoundupsAndSweep(
            failures, MailFrequency.WEEKLY, force_send, deliveryDate, deliveryMode, producerReport
        )

    except RoundupProducerFailure:
        raise
    except Exception as error:
        if producerReport is not None:
            producerReport.abort(error)
        raise
    finally:
        if producerReport is not None:
            producerReport.finalize()


def _finishScheduledRoundupsAndSweep(failures, frequency, forceSend, deliveryDate,
                                     deliveryMode, producerReport=None):
    if deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE and not forceSend:
        try:
            if producerReport is not None:
                producerReport.start("long_sweep")
            result = reddit_pm_delivery.enqueueLongRoundupLinks(deliveryDate)
            if producerReport is not None:
                producerReport.recordSweep(result)
        except Exception as error:
            failures.append(error)
            if producerReport is not None:
                result = error.result if isinstance(error, reddit_pm_delivery.LongRoundupBatchFailure) else None
                producerReport.recordSweep(result, error)
            else:
                logMessage(f"Scheduled long-roundup sweep failure count=1 cadence={frequency.value}", logging.ERROR)

    if failures:
        raise RoundupProducerFailure(frequency, failures)


def updateFlairAndScore(subreddit, matcher_type, refreshSession=None):
    yesterday = datetime.datetime.now() - datetime.timedelta(days=2)
    is_comments = matcher_type == MatcherType.COMMENT
    subs = getAllSubs(matcher_type, sort_them=True) if not subreddit else [subreddit]
    for next_sub in subs:
        logMessage(f"Update flair next sub: {next_sub}")
        posts = getPostsSinceTimestamp(next_sub, yesterday.timestamp(), is_comments)
        posts = [p for p in posts if p is not None and p.shouldUpdateScore(only_update_day_old_posts=True)]
        updatePostScores(posts, is_comments, refreshSession=refreshSession)


def getNewChatButton():
    html = getCurrentChromeDriverSoup()
    chat = [a for a in html.findAll(class_="bPfokxkLQnfjblVa1ZloK") if a.text == "Chat"]
    if chat and len(chat) > 0:
        return chat[0]
    return None


def getBearerToken(html):
    """
    Extract Matrix bearer token from chat.reddit.com page.
    The token may be in:
    - rs-app element's token attribute (old method, no longer works)
    - localStorage after JavaScript execution
    - window/global JavaScript variables
    - Network requests
    """
    try:
        app = html.find("rs-app")
        if app and "token" in app.attrs:
            token_str = app.attrs["token"]
            logMessage(f"Found token in rs-app attribute: {token_str[:50]}...", logging.DEBUG)
            token_json = json.loads(token_str)
            return token_json["token"]
        else:
            logMessage("rs-app element found but no token attribute", logging.DEBUG)
    except Exception as e:
        logMessage(f"Error extracting token from rs-app: {str(e)}", logging.DEBUG)
    
    try:
        from util.seleniumUtils import getChromeDriver
        chrome_driver = getChromeDriver()
        
        logMessage("Waiting for JavaScript to load Matrix client...", logging.DEBUG)
        time.sleep(8)  # Increased wait time
        
        try:
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC
            from selenium.webdriver.common.by import By
            WebDriverWait(chrome_driver, 10).until(
                EC.presence_of_element_located((By.TAG_NAME, "rs-matrix-client"))
            )
            logMessage("rs-matrix-client element found, waiting additional time for token...", logging.DEBUG)
            time.sleep(5)
        except Exception as e:
            logMessage(f"Could not wait for rs-matrix-client: {str(e)}", logging.DEBUG)
        
        try:
            token_from_storage = chrome_driver.execute_script(
                """
                var keys = Object.keys(localStorage);
                for (var i = 0; i < keys.length; i++) {
                    var key = keys[i];
                    var value = localStorage.getItem(key);
                    if (value && (key.toLowerCase().includes('token') || key.toLowerCase().includes('matrix') || 
                        key.toLowerCase().includes('chat') || key.toLowerCase().includes('access'))) {
                        if (value.length > 20) {
                            return value;
                        }
                    }
                }
                return null;
                """
            )
            if token_from_storage:
                logMessage(f"Found token in localStorage: {token_from_storage[:50]}...", logging.INFO)
                return token_from_storage
        except Exception as e:
            logMessage(f"Error accessing localStorage: {str(e)}", logging.DEBUG)
        
        try:
            token_from_session = chrome_driver.execute_script(
                """
                var keys = Object.keys(sessionStorage);
                for (var i = 0; i < keys.length; i++) {
                    var key = keys[i];
                    var value = sessionStorage.getItem(key);
                    if (value && (key.toLowerCase().includes('token') || key.toLowerCase().includes('matrix') || 
                        key.toLowerCase().includes('chat') || key.toLowerCase().includes('access'))) {
                        if (value.length > 20) {
                            return value;
                        }
                    }
                }
                return null;
                """
            )
            if token_from_session:
                logMessage(f"Found token in sessionStorage: {token_from_session[:50]}...", logging.INFO)
                return token_from_session
        except Exception as e:
            logMessage(f"Error accessing sessionStorage: {str(e)}", logging.DEBUG)
        
        try:
            token_from_window = chrome_driver.execute_script(
                """
                // Try various window properties
                if (window.matrixToken) return window.matrixToken;
                if (window.redditChatToken) return window.redditChatToken;
                if (window.__REDDIT_CHAT_TOKEN__) return window.__REDDIT_CHAT_TOKEN__;
                if (window.__MATRIX_TOKEN__) return window.__MATRIX_TOKEN__;
                if (window.app && window.app.token) return window.app.token;
                if (window.rsApp && window.rsApp.token) return window.rsApp.token;
                
                // Try to access Matrix client directly
                var matrixClient = document.querySelector('rs-matrix-client');
                if (matrixClient) {
                    // Try to get the client instance
                    if (matrixClient._matrixClient) {
                        var client = matrixClient._matrixClient;
                        if (client.getAccessToken) return client.getAccessToken();
                        if (client.accessToken) return client.accessToken();
                    }
                    // Try shadow DOM
                    if (matrixClient.shadowRoot) {
                        var shadow = matrixClient.shadowRoot;
                        // Look for any token-like data
                    }
                }
                
                // Try to find Matrix client in window
                if (window.matrixClient) {
                    if (window.matrixClient.getAccessToken) return window.matrixClient.getAccessToken();
                    if (window.matrixClient.accessToken) return window.matrixClient.accessToken();
                }
                
                // Search all window properties for token-like values
                for (var prop in window) {
                    try {
                        var val = window[prop];
                        if (val && typeof val === 'object') {
                            if (val.accessToken && typeof val.accessToken === 'string' && val.accessToken.length > 20) {
                                return val.accessToken;
                            }
                            if (val.token && typeof val.token === 'string' && val.token.length > 20) {
                                return val.token;
                            }
                        }
                    } catch(e) {}
                }
                
                return null;
                """
            )
            if token_from_window:
                logMessage(f"Found token in window variable: {token_from_window[:50]}...", logging.INFO)
                if isinstance(token_from_window, dict):
                    return token_from_window.get("token") or token_from_window.get("access_token")
                return token_from_window
        except Exception as e:
            logMessage(f"Error accessing window variables: {str(e)}", logging.DEBUG)
        
        try:
            token_from_js = chrome_driver.execute_script(
                """
                var app = document.querySelector('rs-app');
                if (!app) return null;
                
                // Try attribute
                var attrToken = app.getAttribute('token');
                if (attrToken) return attrToken;
                
                // Try property
                if (app.token) return app.token;
                
                // Try to access internal properties
                if (app._token) return app._token;
                if (app.__token) return app.__token;
                
                // Try to get from shadow DOM if it exists
                if (app.shadowRoot) {
                    var shadow = app.shadowRoot;
                    // Look for token in shadow DOM
                }
                
                return null;
                """
            )
            if token_from_js:
                logMessage(f"Found token via JavaScript query: {token_from_js[:50]}...", logging.INFO)
                try:
                    token_json = json.loads(token_from_js)
                    return token_json.get("token") if isinstance(token_json, dict) else token_from_js
                except:
                    return token_from_js
        except Exception as e:
            logMessage(f"Error querying rs-app via JavaScript: {str(e)}", logging.DEBUG)
        
        try:
            cookies = chrome_driver.get_cookies()
            for cookie in cookies:
                if 'token' in cookie['name'].lower() or 'matrix' in cookie['name'].lower():
                    if len(cookie.get('value', '')) > 20:
                        logMessage(f"Found potential token in cookie {cookie['name']}: {cookie['value'][:50]}...", logging.INFO)
                        return cookie['value']
        except Exception as e:
            logMessage(f"Error checking cookies: {str(e)}", logging.DEBUG)
        
        try:
            matrix_client = html.find("rs-matrix-client")
            if matrix_client:
                for attr_name, attr_value in matrix_client.attrs.items():
                    if "token" in attr_name.lower() or attr_name.lower() in ["token", "accesstoken", "access_token"]:
                        logMessage(f"Found token in rs-matrix-client.{attr_name}: {attr_value[:50]}...", logging.INFO)
                        return attr_value
        except Exception as e:
            logMessage(f"Error checking rs-matrix-client: {str(e)}", logging.DEBUG)
        
        try:
            scripts = html.find_all("script")
            for script in scripts:
                if script.string:
                    import re
                    token_patterns = [
                        r'"token"\s*:\s*"([^"]+)"',
                        r"'token'\s*:\s*'([^']+)'",
                        r'matrix.*token["\']?\s*[:=]\s*["\']([^"\']+)["\']',
                    ]
                    for pattern in token_patterns:
                        matches = re.findall(pattern, script.string, re.IGNORECASE)
                        if matches:
                            potential_token = matches[0]
                            if len(potential_token) > 20:
                                logMessage(f"Found potential token in script tag: {potential_token[:50]}...", logging.INFO)
                                return potential_token
        except Exception as e:
            logMessage(f"Error searching script tags: {str(e)}", logging.DEBUG)
            
    except Exception as e:
        logMessage(f"Error in JavaScript-based token extraction: {str(e)}", logging.WARNING)
        logException(e, "Error extracting token via JavaScript")
    
    logMessage("Could not find Matrix bearer token in any expected location", logging.WARNING)
    return None


def getUsernameFromChat(e):
    return e.get("content", {}).get("displayname")


def getUserFromMessage(msgg, oth_users):
    """
    @rtype: str
    """
    usr = oth_users.get(msgg.get("sender"))
    logMessage(f"\tMessage [{msgg.get('content', {}).get('body')}] is from [{'me' if not usr else usr}]")
    return usr


def tryBearerAgain():
    soup = getCurrentChromeDriverSoup()
    enterTextIntoHtmlElement(soup.find(id='login-username'), Const.SUMMARY_BOT_USERNAME)
    time.sleep(10)
    enterTextIntoHtmlElement(soup.find(id='login-password'), Const.SUMMARY_BOT_PASSWORD, press_enter_after=True)
    time.sleep(10)
    token = getBearerToken(getCurrentChromeDriverSoup())
    return token


def acceptInvitesByApi(new_rooms, headers):
    """
    Accept all chat invites via Matrix API.
    
    :param new_rooms: Dictionary of room_id -> room_data for pending invites
    :param headers: HTTP headers with authorization token
    :return: List of room IDs that were successfully accepted
    """
    successfully_accepted = []
    failed_accepts = []
    
    logMessage(f"Attempting to accept {len(new_rooms)} invites...", logging.INFO)
    
    for room_id, data in new_rooms.items():
        username = "<unknown>"
        try:
            username = [a for a in data["invite_state"]["events"] if a["type"] == "m.room.member"][0]["content"][
                "displayname"]
            logMessage(f"Accepting invite from {username} (room: {room_id[:20]}...)", logging.DEBUG)
        except Exception as e:
            logMessage(f"Could not extract username from invite data: {str(e)}", logging.DEBUG)
            logMessage(f"Accepting invite from <unknown> (room: {room_id[:20]}...)", logging.DEBUG)
        
        try:
            resp = requests.post(f"https://matrix.redditspace.com/_matrix/client/v3/join/{room_id}", headers=headers)
            time.sleep(2)
            
            if resp.status_code == 200:
                successfully_accepted.append(room_id)
                logMessage(f"\tSuccessfully accepted invite from {username} (room: {room_id[:20]}...)", logging.DEBUG)
            else:
                failed_accepts.append((room_id, resp.status_code, username))
                logMessage(f"\tFailed to accept invite from {username} (room: {room_id[:20]}...): HTTP {resp.status_code}", logging.WARNING)
                try:
                    error_content = resp.json()
                    logMessage(f"\tError response: {error_content}", logging.DEBUG)
                except:
                    logMessage(f"\tError response (non-JSON): {resp.text[:200]}", logging.DEBUG)
        except Exception as e:
            failed_accepts.append((room_id, "exception", username))
            logMessage(f"\tException while accepting invite from {username} (room: {room_id[:20]}...): {str(e)}", logging.ERROR)
            logException(e, f"Exception accepting invite for room {room_id}")
    
    if failed_accepts:
        logMessage(f"Failed to accept {len(failed_accepts)} invites. Details: {failed_accepts[:5]}...", logging.WARNING)
    
    logMessage(f"Acceptance summary: {len(successfully_accepted)} succeeded, {len(failed_accepts)} failed", logging.INFO)
    
    return successfully_accepted


def acceptInvitesByClick():
    pass


def processRoomMessages(room_id, headers, room_data=None):
    """
    Process messages from a chat room and create configs if needed.
    
    :param room_id: The Matrix room ID
    :param headers: HTTP headers with authorization token
    :param room_data: Optional room data from sync (for existing rooms). If None, will fetch room state.
    :return: True if messages were processed, False otherwise
    """
    try:
        time.sleep(getSleepInterval())
        logMessage(f'Processing room {room_id[:20]}...', logging.DEBUG)
        if room_data:
            try:
                events = room_data.get('timeline', {}).get('events', [])
                prev_batch = room_data.get('timeline', {}).get('prev_batch')
                logMessage(f'Using room_data timeline with {len(events)} events', logging.DEBUG)
            except Exception as e:
                logMessage(f'Error extracting events from room_data: {str(e)}', logging.ERROR)
                logException(e, f'Error processing room_data for {room_id}')
                return False
        else:
            try:
                state_resp = requests.get(f'https://matrix.redditspace.com/_matrix/client/v3/rooms/{room_id}/state', headers=headers)
                if state_resp.status_code != 200:
                    logMessage(f'Failed to fetch room state for {room_id[:20]}...: HTTP {state_resp.status_code}', logging.WARNING)
                    try:
                        error_content = state_resp.json()
                        logMessage(f'Error response: {error_content}', logging.DEBUG)
                    except:
                        logMessage(f'Error response (non-JSON): {state_resp.text[:200]}', logging.DEBUG)
                    return False
                state_events = state_resp.json().get('events', [])
                logMessage(f'Fetched {len(state_events)} state events for room {room_id[:20]}...', logging.DEBUG)
            except requests.RequestException as e:
                logMessage(f'Request exception fetching room state for {room_id[:20]}...: {str(e)}', logging.ERROR)
                logException(e, f'Request exception fetching room state for {room_id}')
                return False
            except Exception as e:
                logMessage(f'Unexpected error fetching room state for {room_id[:20]}...: {str(e)}', logging.ERROR)
                logException(e, f'Unexpected error fetching room state for {room_id}')
                return False
            try:
                messages_resp = requests.get(f'https://matrix.redditspace.com/_matrix/client/v3/rooms/{room_id}/messages?limit=100&dir=b', headers=headers)
                if messages_resp.status_code != 200:
                    logMessage(f'Failed to fetch messages for {room_id[:20]}...: HTTP {messages_resp.status_code}', logging.WARNING)
                    try:
                        error_content = messages_resp.json()
                        logMessage(f'Error response: {error_content}', logging.DEBUG)
                    except:
                        logMessage(f'Error response (non-JSON): {messages_resp.text[:200]}', logging.DEBUG)
                    return False
                messages_data = messages_resp.json()
                message_events = messages_data.get('chunk', [])
                prev_batch = messages_data.get('end', None)
                logMessage(f'Fetched {len(message_events)} message events for room {room_id[:20]}...', logging.DEBUG)
            except requests.RequestException as e:
                logMessage(f'Request exception fetching messages for {room_id[:20]}...: {str(e)}', logging.ERROR)
                logException(e, f'Request exception fetching messages for {room_id}')
                return False
            except Exception as e:
                logMessage(f'Unexpected error fetching messages for {room_id[:20]}...: {str(e)}', logging.ERROR)
                logException(e, f'Unexpected error fetching messages for {room_id}')
                return False
            events = state_events + message_events
        try:
            other_users = {e['sender']: getUsernameFromChat(e) for e in events if e.get('type') == 'm.room.member' and (not shouldIgnoreAuthor(getUsernameFromChat(e)))}
        except Exception as e:
            logMessage(f'Error extracting users from events: {str(e)}', logging.ERROR)
            logException(e, f'Error extracting users from events for {room_id}')
            return False
        if not other_users:
            if prev_batch:
                try:
                    time.sleep(1)
                    prev_resp = requests.get(f'https://matrix.redditspace.com/_matrix/client/v3/rooms/{room_id}/messages?limit=100&dir=b&from={prev_batch}', headers=headers)
                    logMessage(f'\tFetching previous messages, response: {prev_resp.status_code}', logging.DEBUG)
                    if prev_resp.status_code == 200:
                        prev_events = prev_resp.json().get('chunk', [])
                        events += prev_events
                        other_users = {e['sender']: getUsernameFromChat(e) for e in events if e.get('type') == 'm.room.member' and (not shouldIgnoreAuthor(getUsernameFromChat(e)))}
                        logMessage(f'\tAdded {len(prev_events)} previous events, found {len(other_users)} users', logging.DEBUG)
                    else:
                        logMessage(f'\tFailed to fetch previous messages: HTTP {prev_resp.status_code}', logging.WARNING)
                except Exception as e:
                    logMessage(f'Error fetching previous messages: {str(e)}', logging.ERROR)
                    logException(e, f'Error fetching previous messages for {room_id}')
        if not other_users:
            logMessage(f'\tNo other users found in room {room_id[:20]}...', logging.DEBUG)
            return False
        logMessage(f'\tFound {len(other_users)} other users: {list(other_users.values())[:3]}...', logging.DEBUG)
        try:
            sorted_msgs = sorted([e for e in events if e.get('type') == 'm.room.message'], key=lambda x: x.get('origin_server_ts', 0))
        except Exception as e:
            logMessage(f'Error sorting messages: {str(e)}', logging.ERROR)
            logException(e, f'Error sorting messages for {room_id}')
            return False
        if not sorted_msgs:
            logMessage(f'\tNo messages found in room {room_id[:20]}...', logging.DEBUG)
            return False
        try:
            if getUserFromMessage(sorted_msgs[-1], other_users) is None:
                logMessage('\tMost recent message was sent by me, skipping', logging.DEBUG)
                return False
        except Exception as e:
            logMessage(f'Error checking most recent message sender: {str(e)}', logging.DEBUG)
        try:
            incoming_msgs = [sm for sm in sorted_msgs if getUserFromMessage(sm, other_users) is not None]
        except Exception as e:
            logMessage(f'Error filtering incoming messages: {str(e)}', logging.ERROR)
            logException(e, f'Error filtering incoming messages for {room_id}')
            return False
        if not incoming_msgs:
            logMessage(f'\tNo incoming messages found in room {room_id[:20]}...', logging.DEBUG)
            return False
        logMessage(f'\tProcessing {len(incoming_msgs)} incoming messages', logging.DEBUG)
        main_user = None
        success_configs = set()
        already_saw_count = 0
        try:
            for e in incoming_msgs:
                try:
                    user = getUserFromMessage(e, other_users)
                    if not main_user:
                        main_user = user
                    event_id = e.get('event_id')
                    message = e.get('content', {}).get('body')
                    sub_success = createConfigFromChat(user, message, None, success_configs, event_id)
                    if not sub_success:
                        already_saw_count += 1
                except Exception as e:
                    logMessage(f'Error processing individual message: {str(e)}', logging.WARNING)
                    logException(e, f'Error processing message in {room_id}')
                    already_saw_count += 1
        except Exception as e:
            logMessage(f'Error in message processing loop: {str(e)}', logging.ERROR)
            logException(e, f'Error in message processing loop for {room_id}')
            return False
        if already_saw_count + len(success_configs) < len(incoming_msgs):
            try:
                msg = f"{'summarybot'} couldn't parse chat from {main_user}"
                notifyError(msg, msg)
            except Exception as e:
                logMessage(f'Error in notification: {str(e)}', logging.WARNING)
                logException(e, f'Error notifying about {room_id}')
        chat_resp = None
        if success_configs:
            chat_resp = 'You will now get roundups for ' + ', '.join(success_configs)
            logMessage(f'\tCreated configs for: {success_configs}', logging.INFO)
        if chat_resp and (isVps() or (Const.OPERATOR_REDDIT_USERNAME and main_user == Const.OPERATOR_REDDIT_USERNAME)):
            try:
                data = json.dumps({'body': chat_resp, 'msgtype': 'm.text'})
                resp = requests.put(f'https://matrix.redditspace.com/_matrix/client/v3/rooms/{room_id}/send/m.room.message/m{round(datetime.datetime.now().timestamp(), 1)}', data=data, headers=headers)
                time.sleep(2)
                if resp.status_code == 200:
                    logMessage(f'\tSuccessfully sent response to {main_user}', logging.DEBUG)
                else:
                    logMessage(f'\tFailed to send response: HTTP {resp.status_code}', logging.WARNING)
                    try:
                        error_content = resp.json()
                        logMessage(f'\tError response: {error_content}', logging.DEBUG)
                    except:
                        logMessage(f'\tError response (non-JSON): {resp.text[:200]}', logging.DEBUG)
            except Exception as e:
                logMessage(f'Error sending response: {str(e)}', logging.ERROR)
                logException(e, f'Error sending response for {room_id}')
        return True
    except Exception as e:
        logMessage(f'Unexpected error in processRoomMessages for {room_id[:20]}...: {str(e)}', logging.ERROR)
        logException(e, f'Unexpected error in processRoomMessages for {room_id}')
        return False


def doNewChats():
    """
    Process chat invites and messages using Matrix API (or Reddit API if available).
    
    This function currently uses Matrix API which requires a bearer token extracted from chat.reddit.com.
    In the future, this can be refactored to use Reddit's chat API directly via PRAW OAuth tokens,
    eliminating the need for Selenium scraping.
    """
    bot_name = 'summarybot'
    expected_invites = 67
    logMessage(f'=== Starting doNewChats() for {bot_name} ===', logging.INFO)
    logMessage('Navigating to chat.reddit.com to extract Matrix bearer token...', logging.INFO)
    soup = getJsDerivedHtml('https://chat.reddit.com')
    logMessage('Waiting for JavaScript to execute and load Matrix client token...', logging.INFO)
    time.sleep(10)
    from util.seleniumUtils import getChromeDriver
    chrome_driver = getChromeDriver()
    try:
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.common.by import By
        WebDriverWait(chrome_driver, 15).until(lambda driver: driver.execute_script('return document.readyState') == 'complete')
        logMessage('Page fully loaded, waiting additional time for Matrix client...', logging.DEBUG)
        time.sleep(5)
    except Exception as e:
        logMessage(f'Could not wait for page load: {str(e)}, continuing anyway', logging.DEBUG)
        time.sleep(5)
    soup = BeautifulSoup(chrome_driver.page_source, features='html.parser')
    token = getBearerToken(soup)
    if not token:
        logMessage('Previous login failed, trying again', logging.WARNING)
        token = tryBearerAgain()
        if not token:
            logMessage(getCurrentChromeDriverSoup())
            logMessage('Null bearer token quitting', logging.ERROR)
            return
    headers = {'Authorization': f'Bearer {token}'}
    logMessage(f'Using bearer token {token[:20]}...', logging.DEBUG)
    q_filter = urllib.parse.quote_plus('{"room":{"timeline":{"limit":10}}}')
    q_string = f'https://matrix.redditspace.com/_matrix/client/v3/sync?filter={q_filter}&timeout=0'
    logMessage('Fetching chat rooms from Matrix sync API...', logging.INFO)
    chat_rooms = requests.get(q_string, headers=headers)
    time.sleep(2)
    if chat_rooms.status_code != 200:
        logMessage(f'Non 200 response: {chat_rooms.status_code}', logging.ERROR)
        logMessage(f'Content: {chat_rooms.content}', logging.ERROR)
        return
    chat_json = chat_rooms.json()
    next_batch = chat_json.get('next_batch')
    if next_batch:
        logMessage(f'WARNING: Matrix sync returned next_batch token: {next_batch[:50]}... - there may be more data available', logging.WARNING)
    else:
        logMessage('No next_batch token in sync response - all data should be included', logging.INFO)
    all_rooms = chat_json.get('rooms', {})
    existing_rooms = all_rooms.get('join', [])
    new_rooms = all_rooms.get('invite', [])
    logMessage(f'Matrix sync results: [{len(new_rooms)}] new rooms (invites), [{len(existing_rooms)}] existing rooms', logging.INFO)
    logMessage(f'Expected invites for {bot_name}: {expected_invites}, Found: {len(new_rooms)}', logging.INFO)
    if len(new_rooms) < expected_invites:
        logMessage(f'WARNING: Found fewer invites ({len(new_rooms)}) than expected ({expected_invites}). Matrix API may be limiting results.', logging.WARNING)
    elif len(new_rooms) > expected_invites:
        logMessage(f'INFO: Found more invites ({len(new_rooms)}) than expected ({expected_invites}). This is normal if new invites arrived.', logging.INFO)
    logMessage(f'Sync response structure - rooms keys: {list(all_rooms.keys())}', logging.DEBUG)
    if new_rooms:
        sample_room_id = list(new_rooms.keys())[0]
        logMessage(f"Sample invite room structure keys: {(list(new_rooms[sample_room_id].keys()) if isinstance(new_rooms[sample_room_id], dict) else 'not a dict')}", logging.DEBUG)
    logMessage(f'Accepting {len(new_rooms)} invites...', logging.INFO)
    successfully_accepted = acceptInvitesByApi(new_rooms, headers)
    logMessage(f'Successfully accepted {len(successfully_accepted)} out of {len(new_rooms)} invites', logging.INFO)
    acceptInvitesByClick()
    logMessage(f'Processing messages from {len(successfully_accepted)} newly accepted rooms...', logging.INFO)
    processed_count = 0
    failed_count = 0
    for room_id in successfully_accepted:
        logMessage(f'Processing newly accepted room: {room_id}', logging.DEBUG)
        try:
            if processRoomMessages(room_id, headers, room_data=None):
                processed_count += 1
            else:
                failed_count += 1
        except Exception as e:
            logMessage(f'Error processing room {room_id}: {str(e)}', logging.ERROR)
            logException(e, f'Error in processRoomMessages for room {room_id}')
            failed_count += 1
    logMessage(f'Processed {processed_count} newly accepted rooms, {failed_count} failed', logging.INFO)
    logMessage(f'Processing messages from {len(existing_rooms)} existing rooms...', logging.INFO)
    existing_processed = 0
    existing_failed = 0
    for room_id, room_data in existing_rooms.items():
        try:
            if processRoomMessages(room_id, headers, room_data=room_data):
                existing_processed += 1
            else:
                existing_failed += 1
        except Exception as e:
            logMessage(f'Error processing existing room {room_id}: {str(e)}', logging.ERROR)
            logException(e, f'Error in processRoomMessages for existing room {room_id}')
            existing_failed += 1
    logMessage(f'Processed {existing_processed} existing rooms, {existing_failed} failed', logging.INFO)
    logMessage(f'=== Completed doNewChats() for {bot_name} - Total: {processed_count + existing_processed} processed, {failed_count + existing_failed} failed ===', logging.INFO)


def createConfigFromChat(chat_username, chat_text, chat_text_elem, success_configs, event_id=None):
    if not chat_text:
        return None
    if not event_id:
        event_id = ""
    chat_text = chat_text.strip("\"").strip("\'").strip("`").strip(".").strip(",").strip(" ")
    chat_text = chat_text.replace("\\", "")
    chat_tokens = chat_text.split(" ")

    if handle_messages.didISendThisChat(chat_text_elem, chat_username):
        logMessage("This chat was sent by me: {0}".format(chat_text))
        return None
    if handle_messages.alreadySawChat(chat_username, event_id + chat_text):
        logMessage("Already looked at this chat message: {0}, {1}".format(chat_username, chat_text))
        return None
    
    if len(chat_tokens) == 0:
        return None
    
    subreddit = chat_tokens[0].lower()
    
    if isDeleteMessage(subreddit) or isDeleteReply(chat_text.strip()):
        logMessage(f"Detected delete command '{subreddit}' in chat message from {chat_username}, processing as delete", logging.INFO)
        handle_messages.delete_message_received(chat_username, chat_text, chat_tokens, None)
        handle_messages.persistSawChat(chat_username, event_id + chat_text)
        return "delete_processed"

    select = f"SELECT {Const.ConfigTable.USERNAME_COLUMN}, {Const.ConfigTable.SUBREDDIT_COLUMN} " \
             f"FROM {Const.CONFIG_TABLE} " \
             f"WHERE {Const.ConfigTable.USERNAME_COLUMN} = %s " \
             f"AND {Const.ConfigTable.SUBREDDIT_COLUMN} ilike %s"
    data = chat_username, subreddit.replace("\\", "")
    existing_config = dbe.executeSqlFetchAll(select, data)

    handle_messages.persistSawChat(chat_username, event_id + chat_text)

    if not existing_config:
        subreddit = handle_messages.receivedChatMessage(chat_username, chat_text)
        if subreddit:
            logMessage(f"Created config for {subreddit}")
            success_configs.add(subreddit)
            return subreddit
        else:
            logMessage(f"Failed to create config for {chat_text}")
            return "failed_to_create"
    else:
        logMessage(f"User [{chat_username}] already has a config for [{subreddit}]")
        return None


def doLegacyChats():
    sleep_interval = getSleepInterval()
    time.sleep(getSleepInterval())
    html = getCurrentChromeDriverSoup()
    legacy_button = html.find(class_='bPfokxkLQnfjblVa1ZloK _3HTKIOq1e2qjalMs_2jRtw')
    if legacy_button:
        html = clickOnSoupElement(legacy_button, return_new_soup_after=True, time_to_wait=getSleepInterval())
    tooltip_container = html.find(id='tooltip-container')
    all_chats = tooltip_container.findAll('a') if tooltip_container else []
    old_chat_limit = 50
    old_chat_index = 0
    for user_chat in all_chats:
        time.sleep(getSleepInterval())
        href = user_chat['href'] if 'href' in user_chat.attrs else None
        if not href or not href.startswith('/chat'):
            continue
        try:
            chat_soup = clickOnSoupElement(user_chat, return_new_soup_after=True, time_to_wait=sleep_interval)
        except Exception as e:
            continue
        accept_button = chat_soup.find('button', text='Accept')
        if accept_button:
            chat_soup = clickOnSoupElement(accept_button, return_new_soup_after=True, time_to_wait=sleep_interval)
        else:
            old_chat_index += 1
            if old_chat_index > old_chat_limit:
                logMessage("ok, i've seen enough old chats, quitting now")
                break
        try:
            chat_nav = findByXpath("//*[@id='tooltip-container']/div/div[2]/div/nav")
            if not chat_nav:
                chat_nav = findByXpath('/html/body/div[32]/div/div/main/div[2]/div/nav')
        except Exception as e:
            accept_button = chat_soup.find('button', text='Accept')
            chat_soup = clickOnSoupElement(accept_button, return_new_soup_after=True, time_to_wait=sleep_interval)
            chat_nav = findByXpath('//main/div/div/nav/span/span')
        chat_username = chat_nav.text
        if not chat_username:
            logMessage("Couldn't find username in chat window", logging.ERROR)
            continue
        success_configs = set()
        already_saw_count = 0
        chat_soup = chat_soup.find(id='tooltip-container')
        all_messages = chat_soup.findAll('pre')
        for chat_text_elem in all_messages:
            chat_text = chat_text_elem.text
            sub_success = createConfigFromChat(chat_username, chat_text, chat_text_elem, success_configs)
            if not sub_success:
                already_saw_count += 1
        if already_saw_count + len(success_configs) < len(all_messages):
            msg = "{0} couldn't parse chat from {1}".format('summarybot', chat_username)
            notifyError(msg, msg)
        chat_textarea = chat_soup.findAll('textarea')
        if len(chat_textarea) > 1:
            chat_textarea = list(filter(lambda x: x.attrs.get('aria-label') == 'Message #chat', chat_textarea))
        textarea = None
        if chat_textarea and chat_textarea[0]:
            textarea = chat_textarea[0]
        msg = None
        if success_configs:
            msg = 'You will now get roundups for ' + ', '.join(success_configs)
        enterTextIntoHtmlElement(textarea, msg, press_enter_after=isVps())


def testRedditChatAPI():
    """
    Test if Reddit chat API endpoints are accessible via PRAW OAuth token.
    Returns True if chat API is accessible, False otherwise.
    """
    try:
        reddit = post_to_reddit.getSummarybotReddit()
        access_token = None
        try:
            access_token = reddit._core._authorizer.access_token
            logMessage('Got access token via _core._authorizer.access_token', logging.DEBUG)
        except (AttributeError, Exception) as e:
            logMessage(f'Method 1 failed: {str(e)}', logging.DEBUG)
            try:
                access_token = reddit._core._requestor._http.headers.get('Authorization', '').replace('bearer ', '').replace('Bearer ', '')
                if access_token:
                    logMessage('Got access token via _core._requestor._http.headers', logging.DEBUG)
            except (AttributeError, Exception) as e2:
                logMessage(f'Method 2 failed: {str(e2)}', logging.DEBUG)
                try:
                    reddit._core._authorizer.refresh()
                    access_token = reddit._core._authorizer.access_token
                    logMessage('Got access token after refresh', logging.DEBUG)
                except (AttributeError, Exception) as e3:
                    logMessage(f'Method 3 failed: {str(e3)}', logging.DEBUG)
                    try:
                        if hasattr(reddit, '_authorizer'):
                            access_token = reddit._authorizer.access_token
                            logMessage('Got access token via _authorizer', logging.DEBUG)
                    except (AttributeError, Exception) as e4:
                        logMessage(f'Method 4 failed: {str(e4)}', logging.DEBUG)
        if not access_token:
            logMessage('No access token available from PRAW after trying all methods', logging.WARNING)
            try:
                logMessage(f'PRAW _core attributes: {dir(reddit._core)[:10]}', logging.DEBUG)
            except:
                pass
            return False
        headers = {'Authorization': f'Bearer {access_token}', 'User-Agent': reddit.user_agent}
        test_endpoints = ['https://oauth.reddit.com/api/v1/chat/invites', 'https://oauth.reddit.com/api/chat/invites', 'https://www.reddit.com/api/v1/chat/invites', 'https://www.reddit.com/api/chat/invites', 'https://oauth.reddit.com/chat/invites', 'https://www.reddit.com/chat/invites']
        for endpoint in test_endpoints:
            try:
                logMessage(f'Testing Reddit chat API endpoint: {endpoint}', logging.DEBUG)
                resp = requests.get(endpoint, headers=headers, timeout=10)
                logMessage(f'Endpoint {endpoint} returned status {resp.status_code}', logging.DEBUG)
                if resp.status_code == 200:
                    logMessage(f'SUCCESS: Reddit chat API accessible at {endpoint}', logging.INFO)
                    logMessage(f'Response: {resp.text[:500]}', logging.DEBUG)
                    return True
                elif resp.status_code == 404:
                    logMessage(f'Endpoint {endpoint} not found (404)', logging.DEBUG)
                elif resp.status_code == 403:
                    logMessage(f'Endpoint {endpoint} forbidden (403) - may need different scopes', logging.DEBUG)
                else:
                    logMessage(f'Endpoint {endpoint} returned {resp.status_code}: {resp.text[:200]}', logging.DEBUG)
            except Exception as e:
                logMessage(f'Error testing endpoint {endpoint}: {str(e)}', logging.DEBUG)
        logMessage('Reddit chat API endpoints not accessible via OAuth token', logging.INFO)
        return False
    except Exception as e:
        logMessage(f'Error testing Reddit chat API: {str(e)}', logging.ERROR)
        logException(e, 'Error testing Reddit chat API')
        return False


def checkChats():
    bot_name = 'summarybot'
    logMessage(f'=== Starting checkChats() for {bot_name} ===', logging.INFO)
    logMessage('Testing if Reddit chat API is accessible via PRAW OAuth...', logging.INFO)
    chat_api_available = testRedditChatAPI()
    if chat_api_available:
        logMessage('Reddit chat API is accessible! Attempting to use it instead of Selenium.', logging.INFO)
        logMessage('Reddit chat API test passed. Full implementation pending endpoint confirmation.', logging.INFO)
    else:
        logMessage('Reddit chat API not accessible via OAuth. Using Matrix API with minimal Selenium.', logging.INFO)
    sleep_interval = getSleepInterval()
    from util.seleniumUtils import getChromeDriver
    chrome_driver = getChromeDriver()
    current_url = chrome_driver.current_url if chrome_driver else ''
    if 'reddit.com' not in current_url:
        logMessage('Not on Reddit, logging in via old.reddit.com...', logging.INFO)
        reddit_html = getJsDerivedHtml('https://old.reddit.com')
        all_inputs = reddit_html.findAll('input')
        username_field = findPropertyInSoupList(all_inputs, 'user', 'name', key_for_returning_item)
        password_field = findPropertyInSoupList(all_inputs, 'passwd', 'name', key_for_returning_item)
        enterTextIntoHtmlElement(username_field, Const.SUMMARY_BOT_USERNAME)
        enterTextIntoHtmlElement(password_field, Const.SUMMARY_BOT_PASSWORD, press_enter_after=True)
        time.sleep(sleep_interval)
        logMessage('Navigating to new.reddit.com...', logging.INFO)
        reddit_html = getJsDerivedHtml('https://new.reddit.com/r/all')
        close_button = reddit_html.find(class_='_1m0iFpls1wkPZJVo38-LSh')
        if close_button:
            close_button = close_button.find('button')
            if close_button:
                clickOnSoupElement(close_button)
        time.sleep(sleep_interval)
    else:
        logMessage(f'Already on Reddit ({current_url}), skipping login steps', logging.INFO)
    doNewChats()
    logMessage(f'=== Completed checkChats() for {bot_name} ===', logging.INFO)


def printStats(rrusers_only=False):
    select_userconfig = f"SELECT {Const.ConfigTable.USERNAME_COLUMN}, {Const.ConfigTable.SUBREDDIT_COLUMN}, " \
                        f"{Const.ConfigTable.MAIL_FREQUENCY_COLUMN}, id " \
                        f"FROM {Const.CONFIG_TABLE} " \
                        f"WHERE {Const.ConfigTable.USERNAME_COLUMN} NOT ILIKE '%{Const.PREMADE_USERNAME.format('')}'"
    if rrusers_only:
        select_userconfig += f" AND id in " \
                             f"(SELECT {Const.RRUserIdUserConfigTable.CONFIG_ID_COLUMN} " \
                             f"FROM {Const.RR_USER_CONFIG_TABLE})"

    all_user_configs = dbe.executeSqlFetchAll(select_userconfig, None)

    total_count = 0
    total_daily = 0
    total_weekly = 0
    total_monthly = 0
    subreddit_count = {}
    daily_sub_count = {}
    weekly_sub_count = {}
    for c in all_user_configs:
        total_count += 1
        subreddit = c[1].lower()
        frequency = c[2]
        addToCountingMap(subreddit_count, subreddit)
        if frequency == MailFrequency.DAILY:
            total_daily += 1
            addToCountingMap(daily_sub_count, subreddit)
        elif frequency == MailFrequency.WEEKLY:
            total_weekly += 1
            addToCountingMap(weekly_sub_count, subreddit)
        elif frequency == MailFrequency.MONTHLY:
            total_monthly += 1

    sorted_configs = []
    while len(subreddit_count.keys()) > 0:
        highest_count = 0
        next_sub = -1
        for sub in subreddit_count.keys():
            count = subreddit_count[sub]
            if count > highest_count:
                highest_count = count
                next_sub = sub
        subreddit_count.pop(next_sub)
        sorted_configs.append({next_sub: highest_count})
    final_data_lst = []
    for sub in sorted_configs:
        item = sub.popitem()
        sub_name = item[0]
        try:
            daily_users = daily_sub_count[sub_name]
        except Exception as e:
            daily_users = 0
        try:
            weekly_users = weekly_sub_count[sub_name]
        except Exception as e:
            weekly_users = 0
        count = item[1]
        final_data_lst.append((sub_name, daily_users, weekly_users, count))
        if not daily_users + weekly_users == count:
            pass
    final_data_lst.append(("Total", total_daily, total_weekly, total_count))
    table_str = tabulate(final_data_lst, headers=("Subreddit", "Daily", "Weekly", "Total"))
    logMessage("\n" + table_str)


def userHasReceivedRoundup(user):
    select = f"SELECT count(*) FROM {Const.SENT_MESSAGES_TABLE} " \
             f"WHERE {Const.SentMessageTable.USER_COLUMN} = %s " \
             f"AND {Const.SentMessageTable.SUBJECT_COLUMN} not like %s " \
             f"AND {Const.SentMessageTable.SUBJECT_COLUMN} not like %s " \
             f"AND {Const.SentMessageTable.SUBJECT_COLUMN} not like %s ;"
    data = user, "empty%", "invalid%", "whitelist%"
    result = dbe.executeSqlFetchOne(select, data)
    return result[0] > 0


def getBetaUsers():
    select = "SELECT username from beta_users"
    users = dbe.executeSqlFetchAll(select, None)
    return [u[0] for u in users]






def getRoundupTextTmp(roundup):
    """
    DO NOT USE THIS METHOD
    THIS IS ONLY USED FOR createMusicPremades()
    :param roundup:
    :return:
    """
    sorted_matchers = config_util.sort_matchers(list(roundup.keys()))
    body = ""
    for matcher in sorted_matchers:
        matcher_roundup = roundup[matcher]
        body += matcher.get_title() + "\n\n"
        body += tabulate(matcher_roundup, headers=("score", "comments", "title", "link"))
        body += "\n\n"
    return body


def createSubmissionPremade(subreddit, mail_day, mail_time, top_x_posts, top_x_commented):
    return Const.SUBMISSION_TEMPLATE.format(subreddit, mail_day, mail_time, top_x_posts, top_x_commented)


def createReplyPremade(subreddit, day_to_post, thread_title, top_x_posts, top_x_commented):
    return Const.REPLY_TEMPLATE.format(subreddit, day_to_post, thread_title,
                                       top_x_posts, top_x_commented)




def addToCountingMap(the_map, subreddit):
    if subreddit in the_map:
        the_map[subreddit] += 1
    else:
        the_map[subreddit] = 1
