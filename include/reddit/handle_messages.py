import os
import datetime
import json
import logging
import re

from praw.models import ListingGenerator, Submission
from prawcore import ServerError

from config_util import config_util
from db import db_execute as dbe
from db import premade_config_db_helper
from db import user_config_db_helper as ucdb
from reddit import post_to_reddit as ptr
from reddit import reply_warnings as rw
from util.Const import isVps, MailFrequency, ROUNDUP_SUBJECT, ROUNDUP_SUBJECT_SINGULAR
from util.config_exception import ConfigException
from util.logging import log
from util.logging.notify import notifyError
from util.reddit_message_subject import getSubredditFromMessageSubject as parseSubredditFromMessageSubject
from util import Const


def replyToUserSet(item_to_reply_to, user, subreddit, frequency):
    """
    :param subreddit:
    :param item_to_reply_to:
    :param user:
    :param frequency:
    """
    log.logMessage("Replying to user set. user: {0}, subs: {1}".format(user, subreddit))
    reply_message = f"You will now get {frequency.value} roundups for {subreddit}"
    if user == "RemindMeBot":
        log.logMessage("Skipping message to RemindMeBot")
        return
    if user in rw.get_warnings_for_users():
        rw.addToReplyMessage(reply_message, user, Const.WarningLevel.INFO)
        rw.send_warning_reply(user, item_to_reply_to)
    else:
        ptr.replyToRedditObject(item_to_reply_to, reply_message)


def look_at_sub_to_delete(sub, user_subs, author, delete_list):
    sub = sub.lower().strip().replace("/r/", "").replace("r/", "")
    if config_util.does_subreddit_exist(sub):
        if sub not in user_subs:
            rw.addToReplyMessage(f"You are not subscribed to roundups for {sub}", author,
                                 Const.WarningLevel.INFO)
        else:
            if sub not in delete_list:
                delete_list.append(sub)
                rw.addToReplyMessage(f"You will no longer get messages for {sub}", author,
                                     Const.WarningLevel.INFO)
    else:
        rw.addToReplyMessage(f"Couldn't delete subreddit: {sub}\n\n"
                             "Are you sure it's spelled correctly?", author)


def delete_message_received(author, subject, subject_tokens, item, exact_targets=False):
    """
    Called when a "delete" message is sent to the bot on reddit
    Deletes all the given subs for this user. Or if no subs are given - deletes all subs
    :param author:
    :param subject:
    :param subject_tokens:
    :param item:
    :param exact_targets: Use only for validated converted PM commands; preserve
                          one literal target (or the advertised bare delete-all).
    :return:
    """
    delete_subs = []

    user_configs = ucdb.getConfigsForUser(author, subs=None)
    subreddits = [x.subreddit.lower() for x in user_configs]
    log.logMessage("Received delete message. User: {0}, subject: {1}, found {2} existing configs"
                   .format(author, subject, len(user_configs)), logging.INFO)
    subject_lower = subject.lower().strip() if subject else ""
    if subject_lower == "delete" or subject_lower == "stop" or subject_lower == "unsubscribe":
        for config in user_configs:
            delete_subs.append(config.subreddit)
            rw.addToReplyMessage("You will no longer get messages for {0}".format(config.subreddit),
                                 author, Const.WarningLevel.INFO)
    elif exact_targets:
        sub = re.sub(r"^/?r/", "", subject_tokens[1].lower())
        if sub in subreddits:
            delete_subs.append(sub)
            rw.addToReplyMessage(f"You will no longer get messages for {sub}", author,
                                 Const.WarningLevel.INFO)
        else:
            rw.addToReplyMessage(f"You are not subscribed to roundups for {sub}", author,
                                 Const.WarningLevel.INFO)
    else:
        for token in subject_tokens[1:]:
            token_lower = token.lower().strip()
            if token_lower == "delete" or token_lower == "stop" or token_lower == "unsubscribe":
                continue
            for sub in token.split(","):
                look_at_sub_to_delete(sub, subreddits, author, delete_subs)

    log.logMessage("Deleting {0} config(s) for user [{1}]: {2}".format(len(delete_subs), author, delete_subs),
                   logging.INFO)
    if exact_targets:
        config_util.deleteExistingConfigsForUser(None, author, delete_subs, exact_targets=True)
    else:
        config_util.deleteExistingConfigsForUser(None, author, delete_subs)

    if item is not None:
        rw.send_warning_reply(author, item)


def manual_set_message(subject, body, item):
    """
    Called when the configured operator messages the bot.
    The title should be 'manual set <username>'
    the body should be <subreddit>, <subreddit daily> or should contain json
    :return:
    """
    try:
        log.logMessage("received manual set from configured operator, subject: {0}, body: {1}".format(subject, body))
        manual_author = subject.split()[2]
        if body == "fresh" or body == "fresh.":
            premade_config_db_helper.setPremadeConfigForUser(Const.HIPHOPHEADS_CONFIG_NAME, manual_author,
                                                             Const.MailFrequency.DAILY)
        else:
            body_tokens = body.split(" ")
            body_tokens = [s.lower().strip() for s in body_tokens]
            sub_name = body_tokens[0]
            if sub_name and config_util.does_subreddit_exist(sub_name):
                frequency = MailFrequency.DAILY if " daily" in body else MailFrequency.WEEKLY
                config_util.createDefaultConfigForSub(sub_name, frequency, str(manual_author))
            else:
                config_util.setJson(body, manual_author)
        ptr.replyToRedditObject(item, "Successfully saved configuration for {0}".format(manual_author))
        manual_get_message("get " + manual_author, item)
    except ConfigException as e:
        ptr.replyToRedditObject(item, "Failed to save configuration\n\n" + e.to_str(long_form=True))


def manual_get_message(subject, item):
    """
    Called when the configured operator sends a 'get <username>' message
    or 'get <config_id> config'
    :param subject:
    :param item:
    :return:
    """
    log.logMessage("received manual get from configured operator, subject: {0}".format(subject))
    author_or_id = subject.split()[1]
    if " config" in subject:
        json_obj = ucdb.getJsonForConfigId(author_or_id)
    else:
        json_obj = ucdb.getJsonForUser(author_or_id)

    if json_obj:
        send_json_to_user("json configuration for someone else:",
                          json_obj, Const.OPERATOR_REDDIT_USERNAME, item)
    else:
        ptr.replyToRedditObject(item, "They don't have a config")


def receivedSetPremadeMessage(premade, author, item, frequency):
    """
    Called when a user sends a message with subject 'fresh' or 'fresh weekly'
    :param premade:
    :param author:
    :param item:
    :param frequency:
    """
    try:
        log.logMessage("Received set premade message. Premade: {0} User: {1}, daily: {2}, msg id: {3}"
                       .format(premade, author, frequency, item.id), logging.INFO)
        premade_config_db_helper.setPremadeConfigForUser(premade, author, frequency)
        replyToUserSet(item, author, premade, frequency)
    except ConfigException as e:
        log.logConfigException(e)
        ptr.replyToRedditObject(item, "Failed to save your configuration\n\n" + e.to_str(long_form=True))


def _getAllMessagesInThread(message, reddit_api, visited_ids=None):
    """
    Recursively get all messages in a thread (message and all replies)
    :param message: The message to start from
    :param reddit_api: Reddit API instance
    :param visited_ids: Set of message IDs already visited (to avoid infinite loops)
    :return: List of all messages in the thread
    """
    if visited_ids is None:
        visited_ids = set()

    if message.id in visited_ids:
        return []
    visited_ids.add(message.id)

    all_messages = [message]

    try:
        replies_list = list(message.replies)
        for reply in replies_list:
            all_messages.extend(_getAllMessagesInThread(reply, reddit_api, visited_ids))
    except Exception as e:
        log.logMessage(f"Error getting replies for message {message.id}: {str(e)}", logging.DEBUG)

    return all_messages


def getConvertedRoundupContext(msg, reddit=None, botUsername=None):
    """Recover a known roundup header from a trusted direct PM parent.

    Reddit can replace the PM subject with a chat label and prepend the original
    subject as a bold header (split around /r/ links). A shared conversation root
    alone is insufficient: require the roundup itself to be the direct parent.
    Link batches authorize explicit-target deletion only, never a subreddit guess.
    Return (original subject, parent) without replacing the bound inbox object.
    """
    if False or getattr(msg, 'subject', None) != '[direct chat room]':
        return None
    bot = botUsername if botUsername is not None else Const.SUMMARY_BOT_USERNAME
    if bot.lower() not in (Const.SUMMARY_BOT_USERNAME.lower(), getattr(Const, 'SUMMARYBOT_DELIVERY_USERNAME', 'summarybot-delivery').lower()):
        return None
    parent_name = getattr(msg, 'parent_id', None)
    if not isinstance(parent_name, str) or not re.fullmatch('t4_[a-z0-9]+', parent_name) or parent_name != getattr(msg, 'first_message_name', None) or (getattr(msg, 'fullname', None) != 't4_' + msg.id) or (parent_name == msg.fullname) or getattr(msg, 'was_comment', False) or (not msg.author) or (str(msg.author).lower() == bot.lower()) or (str(getattr(msg, 'dest', '')).lower() != bot.lower()):
        return None
    reddit_api = reddit if reddit is not None else ptr.getSummarybotReddit()
    if getattr(msg, '_reddit', None) is not reddit_api:
        return None
    parent = reddit_api.inbox.message(parent_name[3:])
    if parent.id != parent_name[3:] or parent.fullname != parent_name or getattr(parent, '_reddit', None) is not reddit_api or (getattr(parent, 'first_message_name', None) is not None) or (getattr(parent, 'parent_id', None) is not None) or getattr(parent, 'was_comment', False) or (str(parent.author).lower() != bot.lower()) or (str(getattr(parent, 'dest', '')).lower() != str(msg.author).lower()) or (parent.subject != '[direct chat room]') or (not parent.created_utc < msg.created_utc):
        return None
    month = '(?:January|February|March|April|May|June|July|August|September|October|November|December)'
    day = '(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)'
    date = month + ' [0-9]{2}'
    links_header = re.match('\\A\\*\\*((?:' + re.escape(ROUNDUP_SUBJECT) + '|' + re.escape(ROUNDUP_SUBJECT_SINGULAR) + ')\\. ' + day + ', ' + date + ' [0-9]{4})\\*\\*\\n\\n', parent.body or '')
    if links_header:
        if isExplicitDeleteCommand(msg.body):
            return (links_header.group(1), parent)
        return None
    header = re.match('\\A\\*\\*Your (Daily|Weekly) \\*\\*/r/([A-Za-z0-9_]+)\\*\\* Roundup([^*\\n]*)\\*\\*\\n\\n', parent.body or '')
    if not header:
        return None
    suffix = header.group(3)
    dated_suffix = ' for ' + day + ', ' + date + ' [0-9]{4}' if header.group(1) == 'Daily' else ' for the week of ' + date + ' - ' + date + ', [0-9]{4}'
    if suffix and (not re.fullmatch(dated_suffix, suffix)):
        return None
    subject = 'Your {0} /r/{1} Roundup{2}'.format(*header.groups())
    if getSubredditFromMessageSubject(subject) != header.group(2).lower():
        return None
    return (subject, parent)


def alreadyReplied(msg, reddit=None, botUsername=None):
    """
    Checks if the message has already been replied to by me
    :param msg:
    :return:
    """
    username_of_bot = botUsername if botUsername is not None else Const.SUMMARY_BOT_USERNAME
    reddit_api = reddit
    if reddit_api is None:
        reddit_api = ptr.getSummarybotReddit()
    log.logMessage('Checking if bot has replied to this msg: {0}'.format(msg.id), logging.DEBUG)
    if msg.fullname.startswith(Const.REDDIT_COMMENT_PREFIX):
        log.logMessage("It's a comment", logging.DEBUG)
        return True
    replies_list = list(msg.replies)
    for reply in replies_list:
        if reply.author == username_of_bot:
            log.logMessage('It has replied', logging.DEBUG)
            return True
    converted_context = getConvertedRoundupContext(msg, reddit=reddit_api, botUsername=username_of_bot)
    if converted_context:
        for thread_msg in _getAllMessagesInThread(converted_context[1], reddit_api):
            if str(thread_msg.author).lower() == username_of_bot.lower() and thread_msg.created_utc > msg.created_utc:
                return True
        return False
    if len(replies_list) == 0 and msg.author != username_of_bot:
        log.logMessage('Message has 0 replies and bot is not the author, returning False', logging.DEBUG)
        return False
    first_message_name = msg.first_message_name
    if first_message_name:
        first_message_name = msg.first_message_name[3:]
    else:
        first_message_name = msg.id
    if first_message_name == msg.id:
        log.logMessage('Already at first message, checking directly', logging.DEBUG)
        if msg.author == username_of_bot:
            subreddit_group_match = re.findall(Const.ROUNDUP_MESSAGE_SUBJECT_PATTERN, msg.subject)
            if len(subreddit_group_match) == 0 and Const.BETA_MESSAGE not in msg.subject and (Const.ROUNDUP_SUBJECT not in msg.subject):
                log.logMessage('I created the thread', logging.DEBUG)
                return True
        try:
            all_thread_messages = _getAllMessagesInThread(msg, reddit_api)
            current_timestamp = msg.created_utc
            for thread_msg in all_thread_messages:
                if thread_msg.author == username_of_bot and thread_msg.created_utc > current_timestamp:
                    log.logMessage(f'Bot sent message after this one (bot msg timestamp: {thread_msg.created_utc}, current msg timestamp: {current_timestamp}), returning True', logging.DEBUG)
                    return True
        except Exception as e:
            log.logMessage(f'Error checking for later bot messages: {str(e)}', logging.DEBUG)
        log.logMessage('No replies from me', logging.DEBUG)
        return False
    try:
        first_message = reddit_api.inbox.message(first_message_name)
    except ServerError as e:
        log.logMessage('ServerError when checking if already replied. msg id: {0}, first_message_name: {1}, error: {2}'.format(msg.id, first_message_name, str(e)), logging.ERROR)
        raise
    if first_message.author == username_of_bot:
        subreddit_group_match = re.findall(Const.ROUNDUP_MESSAGE_SUBJECT_PATTERN, first_message.subject)
        if len(subreddit_group_match) == 0 and Const.BETA_MESSAGE not in first_message.subject and (Const.ROUNDUP_SUBJECT not in first_message.subject):
            log.logMessage('I created the thread', logging.DEBUG)
            return True
    try:
        all_thread_messages = _getAllMessagesInThread(first_message, reddit_api)
        current_timestamp = msg.created_utc
        for thread_msg in all_thread_messages:
            if thread_msg.author == username_of_bot and thread_msg.created_utc > current_timestamp:
                log.logMessage(f'Bot sent message after this one (bot msg timestamp: {thread_msg.created_utc}, current msg timestamp: {current_timestamp}), returning True', logging.DEBUG)
                return True
    except Exception as e:
        log.logMessage(f'Error checking for later bot messages: {str(e)}', logging.DEBUG)
    for thread_reply in first_message.replies:
        if thread_reply.author == username_of_bot:
            log.logMessage('It has', logging.DEBUG)
            return True
    log.logMessage('No replies from me', logging.DEBUG)
    return False


def getSubredditFromMessageSubject(subject):
    """
    Determine what subreddit the given message is regarding
    :param subject:
    :return:
    """
    log.logMessage("Determining subreddit from a message subject: {0}".format(subject), logging.DEBUG)
    return parseSubredditFromMessageSubject(subject)


def getSubredditFromMessageBody(body):
    """
    Try to parse a subreddit name from the message body
    :param body: The message body text
    :return: Subreddit name if found and valid, None otherwise
    """
    log.logMessage("Determining subreddit from a message body", logging.DEBUG)
    if not body:
        return None

    cleaned_body = cleanMessageBody(body)
    body_tokens = cleaned_body.split(" ")

    if len(body_tokens) == 0:
        return None

    subreddit = body_tokens[0].lower()

    if _isDeleteCommand(subreddit):
        log.logMessage(f"Subreddit name is a delete command, ignoring: [{subreddit}]", logging.DEBUG)
        return None

    match = re.match(r"[a-zA-Z0-9\-_]+", subreddit)
    if not match:
        log.logMessage(f"Invalid subreddit name format in body: [{subreddit}]", logging.DEBUG)
        return None

    if subreddit in COMMON_WORDS_IN_MESSAGES:
        log.logMessage(f"Subreddit name is a common word, ignoring: [{subreddit}]", logging.DEBUG)
        return None

    if not config_util.does_subreddit_exist(subreddit):
        log.logMessage(f"Subreddit from body does not exist: [{subreddit}]", logging.DEBUG)
        return None

    log.logMessage(f"Found valid subreddit in body: [{subreddit}]", logging.DEBUG)
    return subreddit


def lookForPremadeInSubject(subject_tokens, author, inbox_msg):
    premade_found = False
    daily = True if len(subject_tokens) > 1 and subject_tokens[1].lower() == "daily" else False

    subj_lower = inbox_msg.subject.lower()
    if ROUNDUP_SUBJECT.lower() in subj_lower or ROUNDUP_SUBJECT_SINGULAR.lower() in subj_lower:
        return False

    for premade in premade_config_db_helper.getAllPremadeConfigNames():
        if premade.lower() == subject_tokens[0].lower():
            premade_found = True
            receivedSetPremadeMessage(premade, author, inbox_msg,
                                      MailFrequency.DAILY if daily else MailFrequency.WEEKLY)
            break
    return premade_found


def changeDailyOrWeeklyMail(user, subreddit, mail_frequency, exact_target=False):
    subreddit_match = (f"LOWER({Const.ConfigTable.SUBREDDIT_COLUMN}) = LOWER(%s)"
                       if exact_target else f"{Const.ConfigTable.SUBREDDIT_COLUMN} ilike %s")
    select_config_id = f"SELECT id " \
                       f"FROM {Const.CONFIG_TABLE} " \
                       f"WHERE {subreddit_match} " \
                       f"AND {Const.ConfigTable.USERNAME_COLUMN} = %s"
    select_data = subreddit, user
    result = dbe.executeSqlFetchOne(select_config_id, select_data)
    if not result:
        log.logMessage(f"User [{user}] doesn't have a config for {subreddit}")
        return False
    config_id = result[0]

    log.logMessage(f"Updating config [{config_id}] for user [{user}] to {'daily' if mail_frequency else 'weekly'}")
    update_config = f"UPDATE {Const.CONFIG_TABLE} " \
                    f"SET {Const.ConfigTable.DAY_TO_POST_COLUMN} = %s " \
                    f"WHERE id = %s"

    day_to_post = mail_frequency.getAppropriateDayToPost().value
    config_data = day_to_post, config_id
    dbe.executeSql(update_config, config_data)

    update_uc = f"UPDATE {Const.CONFIG_TABLE} " \
                f"SET {Const.ConfigTable.MAIL_FREQUENCY_COLUMN} = %s " \
                f"WHERE id = %s"
    uc_data = mail_frequency.value, config_id
    dbe.executeSql(update_uc, uc_data)
    return True


def dailyReplyReceived(author, subject, inbox_msg, exact_target=False):
    """
    The user wants to convert a weekly roundup to a daily one
    :param author:
    :param subject:
    :param inbox_msg:
    :return:
    """
    subreddit = getSubredditFromMessageSubject(subject)
    changed_it = changeDailyOrWeeklyMail(author, subreddit, mail_frequency=Const.MailFrequency.DAILY,
                                       exact_target=exact_target)
    if changed_it:
        ptr.replyToRedditObject(inbox_msg, f"You will now get daily recaps of {subreddit}")
    else:
        ptr.replyToRedditObject(inbox_msg, f"You don't have a config for {subreddit}")


def weeklyReplyReceived(author, subject, inbox_msg, exact_target=False):
    """
    The user wants to convert a daily roundup to a weekly one
    :param author:
    :param subject:
    :param inbox_msg:
    :return:
    """
    subreddit = getSubredditFromMessageSubject(subject)
    changed_it = changeDailyOrWeeklyMail(author, subreddit, mail_frequency=MailFrequency.WEEKLY,
                                       exact_target=exact_target)
    if changed_it:
        ptr.replyToRedditObject(inbox_msg, f"You will now get weekly recaps of {subreddit} on Sundays")
    else:
        ptr.replyToRedditObject(inbox_msg, f"You don't have a config for {subreddit}")


def alreadySawChat(chat_username: str, chat_text: str):
    if chat_text.lower().startswith("you will now get") or chat_text.lower().startswith("beep boop"):
        return True
    select = "SELECT * FROM chat " \
             "WHERE username=%s and text=%s"
    data = chat_username, chat_text
    result = dbe.executeSqlFetchOne(select, data)
    return result is not None


def persistSawChat(username, text):
    insert = dbe.getInsertStatement(Const.CHAT_TABLE, [Const.ChatTable.USERNAME_COLUMN,
                                                       Const.ChatTable.TEXT_COLUMN, Const.ChatTable.TIMESTAMP_COLUMN])
    data = username, text, datetime.datetime.now().timestamp()
    dbe.executeSql(insert, data)


COMMON_WORDS_IN_MESSAGES = ["delete", "stop", "unsubscribe", "thanks", "thank", "good", "great", "cool", "hi", "hey",
                            "hello", "can", "your", "for",
                            "get", "set", "custom", "no", "what", "whats", "that", "thats", "this", "and"]


def _isDeleteCommand(token):
    """
    Check if a token is a delete command (delete, stop, or unsubscribe)
    :param token: The token to check
    :return: True if it's a delete command, False otherwise
    """
    token = token.strip().lower() if token else ""
    return token == "delete" or token == "stop" or token == "unsubscribe"


def isExplicitDeleteCommand(body):
    """Validate the raw target without merging punctuation-separated names."""
    tokens = body.strip().lower().split(" ")
    return (len(tokens) == 2 and _isDeleteCommand(tokens[0])
            and re.fullmatch(r"(?:/?r/)?[a-z0-9_]+", tokens[1]) is not None)


def receivedChatMessage(chat_username, chat_text):
    log.logMessage("Looking at chat from user: [{0}] with text: {1}".format(chat_username, chat_text))
    chat_text = cleanMessageBody(chat_text)
    chat_tokens = chat_text.split(" ")

    if len(chat_tokens) == 0:
        return None

    subreddit = chat_tokens[0].lower()

    if _isDeleteCommand(subreddit):
        log.logMessage(f"Detected delete command '{subreddit}' in chat message, not processing as subreddit",
                       logging.INFO)
        return None

    match = re.match(r"([a-zA-Z0-9\-_]+)", subreddit)
    if not match:
        log.logMessage(f"Invalid subreddit name: [{subreddit}]")
        return None
    subreddit = match.group(1)
    try:
        frequency = Const.MailFrequency(chat_tokens[1]) if len(chat_tokens) > 1 else Const.MailFrequency.WEEKLY
    except ValueError:
        frequency = MailFrequency.WEEKLY
    if _isDeleteCommand(subreddit):
        log.logMessage(f"Safety check: Detected delete command '{subreddit}' in receivedChatMessage, not processing as subreddit",
                        logging.INFO)
        return None
    
    premade_exists = premade_config_db_helper.doesPremadeExist(subreddit)
    if not premade_exists and config_util.does_subreddit_exist(subreddit) \
            and subreddit.lower() not in COMMON_WORDS_IN_MESSAGES:
        log.logMessage("Premade doesn't exist: {0}, giving them the default json".format(subreddit))
        config_util.createDefaultConfigForSub(subreddit, frequency, chat_username)
        return subreddit
    elif premade_exists:
        premade_config_db_helper.setPremadeConfigForUser(subreddit, chat_username, frequency)
        log.logMessage("Saved config for user and sub: {0}, {1}".format(chat_username, subreddit))
        return subreddit
    return None


def shouldNotRespond(author):
    return author.lower() in {Const.SUMMARY_BOT_USERNAME.lower(),
                             getattr(Const, "SUMMARYBOT_DELIVERY_USERNAME", "summarybot-delivery").lower(),
                             "automoderator", "redditcareresources", "reddit"}


def isChatInvite(inbox_msg):
    """
    Determine if an inbox message is a chat invite.
    Chat invites typically have:
    - Empty or very short subjects (or None)
    - Subject matching "[direct chat room]" pattern
    - Body content that looks like a chat message (subreddit name)
    - Not a comment reply, username mention, or post reply
    
    :param inbox_msg: PRAW inbox message object
    :return: True if this appears to be a chat invite, False otherwise
    """
    if inbox_msg is None:
        return False

    raw_subject = inbox_msg.subject
    if raw_subject is None:
        raw_subject = ""

    subject_stripped = raw_subject.strip()
    subject_lower = subject_stripped.lower()

    if "[direct chat room]" in subject_lower:
        log.logMessage(f"Detected chat invite: subject matches '[direct chat room]' pattern: '{subject_stripped}'",
                       logging.DEBUG)
        return True

    if len(subject_stripped) == 0:
        if inbox_msg.body and len(inbox_msg.body.strip()) > 0:
            body = inbox_msg.body.strip()
            body_tokens = body.split()
            if len(body_tokens) > 0:
                first_token = body_tokens[0].lower()
                if re.match(r"^[a-zA-Z0-9\-_]+$", first_token):
                    if first_token not in COMMON_WORDS_IN_MESSAGES:
                        log.logMessage(f"Detected chat invite: empty subject, body starts with '{first_token}'",
                                       logging.DEBUG)
                        return True

    if 0 < len(subject_stripped) <= 10:
        if subject_lower not in ["comment reply", "username mention", "post reply", "roundup",
                                 "weekly roundup", "week roundup", "roundup weekly", "get", "set json"]:
            if inbox_msg.body and len(inbox_msg.body.strip()) > 0:
                body = inbox_msg.body.strip()
                body_tokens = body.split()
                if len(body_tokens) > 0:
                    first_token = body_tokens[0].lower()
                    if re.match(r"^[a-zA-Z0-9\-_]+$", first_token) and first_token not in COMMON_WORDS_IN_MESSAGES:
                        log.logMessage(
                            f"Detected chat invite: short subject '{subject_stripped}', body starts with '{first_token}'",
                            logging.DEBUG)
                        return True

    return False


def didISendThisChat(chat_text_elem, chat_username):
    if chat_username and shouldNotRespond(chat_username):
        return True
    if not chat_text_elem:
        return False

    previous_elem = chat_text_elem.previous_element
    is_other_user = "_1bCd4DBKF0Osr6neFkpLF3" in previous_elem.attrs["class"]
    is_me = "_33X8hGUdBNhl9th7LARwP1" in previous_elem.attrs["class"]
    if not is_me and not is_other_user:
        notifyError("chat code is broken", "Modify the code in didISendThisChat")
    return is_me


def getInboxMessages(reddit=None):
    """
    Fetch all unread messages from Reddit inbox.
    Uses limit=None to fetch all unread messages, which is necessary to catch
    all chat invites that may have been missed in previous runs.
    """
    if reddit is None:
        reddit = ptr.getSummarybotReddit()
    return reddit.inbox.unread(limit=None)


def cleanMessageBody(old_body):
    body = old_body

    override_reg = r"[\"\'\(]*override[\"\'\)]*"
    body = re.sub(override_reg, "", body)

    body = body.strip().lower().replace("\"", "").replace("\'", "").replace("`", "").replace("'", "").replace("'", "") \
        .replace(".", "").replace(",", "").replace("<", "").replace(">", "").replace("\\", "").strip()

    return body


def send_json_to_user(subject, json_obj, user, item_to_reply_to, message=None):
    """
    Sends a message to a user
    :param message:
    :param item_to_reply_to: self explanatory
    :param json_obj:
    :param subject: the first line of the message
    :param user:
    :return:
    """
    json_str = json_to_string(json_obj, user, Const.REDDIT_CHARACTER_LIMIT, subject)
    log.logMessage("Sending json to user [{0}] Subject: [{1}]".format(user, subject, json_str), logging.INFO)
    dumping_ground_post = Submission(reddit=ptr.getRandomRedditObject(), id=ptr.getDumpPostId())
    reply = ptr.replyToRedditObject(dumping_ground_post, json_str)
    if reply:
        if message:
            message += " Here's your json: https://reddit.com"
        else:
            message = "Here's your json: https://reddit.com"
        ptr.replyToRedditObject(item_to_reply_to, message + reply.permalink)


def json_to_string(json_obj, user, char_limit, subject=""):
    """
    Creates a well-formatted markdown string of a json object
    :param json_obj:
    :param user:
    :param char_limit:
    :param subject:
    :return:
    """
    indent = 4
    log.logMessage("Turning json to well-formatted markdown string", logging.INFO)
    json_str = subject + "\n\n" + json.dumps(json_obj, ensure_ascii=True, indent=indent, sort_keys=True)
    json_str = "\n\t".join(json_str.split("\n"))
    log.logMessage(json_str, logging.INFO)

    while len(json_str) > char_limit:
        if indent == -1:
            notifyError("json for /u/{0} is too long".format(user))
            return "Your json was too long to send in a reddit message. " \
                   "I haven't written code to deal with this scenario yet. Please contact the operator for assistance"
        if indent == 1:
            json_str = "You can paste this into https://www.jsonformatter.org and press " \
                       "the 'format / beautify' button to make it readable\n\n" + \
                       subject + "\n\n" + json.dumps(json_obj, ensure_ascii=True, sort_keys=True, separators=(',', ':'))
            indent = -1
        else:
            indent = int(indent / 2)
            json_str = subject + "\n\n" + json.dumps(json_obj, ensure_ascii=True, indent=indent, sort_keys=True)

        json_str = "\n\t".join(json_str.split("\n"))

    return json_str
