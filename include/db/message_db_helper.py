import datetime
import logging
import time

from util import Const
from util.logging.log import logMessage
from util.reddit_message_subject import getSubredditFromMessageSubject as parseSubredditFromMessageSubject


def getUsersThatHaveBeenMessagedToday(frequency, deliveryDate=None):
    if deliveryDate is None:
        deliveryDate = datetime.date.today()
    user_sub_map = {}
    select = f"SELECT roundup.{Const.RoundupTable.USER_COLUMN}, " \
             f"roundup.{Const.RoundupTable.SUBREDDIT_COLUMN} " \
             f"FROM {Const.RoundupTable.TABLE_NAME} AS roundup " \
             f"LEFT JOIN {Const.REDDIT_PM_DELIVERY_ROUNDUP_TABLE} AS association " \
             f"ON association.roundup_id = roundup.{Const.RoundupTable.ID_COLUMN} " \
             f"WHERE roundup.{Const.RoundupTable.DATE_COLUMN} = %s " \
             f"AND roundup.{Const.RoundupTable.FREQUENCY_COLUMN} = %s " \
             f"AND (roundup.{Const.RoundupTable.STATUS_COLUMN} IS NOT NULL " \
             f"OR association.roundup_id IS NOT NULL)"
    data = (deliveryDate, frequency.value)
    result = dbe.executeSqlFetchAll(select, data)
    for user, subreddit in result:
        if user in user_sub_map:
            user_sub_map[user].append(subreddit)
        else:
            user_sub_map[user] = [subreddit]
    return user_sub_map


def logSentMessage(user, subject):
    insert_sql = dbe.getInsertStatement(Const.SENT_MESSAGES_TABLE, [Const.SentMessageTable.USER_COLUMN,
                                                                    Const.SentMessageTable.DATE_STRING_COLUMN,
                                                                    Const.SentMessageTable.TIMESTAMP_COLUMN,
                                                                    Const.SentMessageTable.SUBJECT_COLUMN])
    timestamp = time.time()
    data = (user, datetime.date.today(), timestamp, subject)
    dbe.executeSql(insert_sql, data)


def logSentMessageWithCursor(cursor, user, subject, messageDate=None, timestamp=None):
    if messageDate is None:
        messageDate = datetime.date.today()
    if timestamp is None:
        timestamp = time.time()
    cursor.execute(
        f"INSERT INTO {Const.SENT_MESSAGES_TABLE} "
        f"({Const.SentMessageTable.USER_COLUMN}, {Const.SentMessageTable.DATE_STRING_COLUMN}, "
        f"{Const.SentMessageTable.TIMESTAMP_COLUMN}, {Const.SentMessageTable.SUBJECT_COLUMN}) "
        "VALUES (%s, %s, %s, %s)",
        (user, messageDate, timestamp, subject),
    )


def increment_user_edits(username, column_to_increment):
    """
    Updates the user_edits table, increments the count for the given user
    :param column_to_increment: the column of the db to increment (json, simple, or premade)
    :param username:
    :return:
    """
    select = "SELECT {0} FROM {1} " \
             "WHERE {2} = %s".format(column_to_increment,
                                     Const.NUM_EDITS_TABLE,
                                     Const.NumEditsTable.USERNAME_COLUMN)
    data = username,
    row = dbe.executeSqlFetchOne(select, data)
    if row is not None:
        score = row[0]
        if not score:
            score = 0
        score += 1
        sql = "UPDATE {0} " \
              "SET {1} = %s " \
              "WHERE {2} = %s".format(Const.NUM_EDITS_TABLE,
                                      column_to_increment,
                                      Const.NumEditsTable.USERNAME_COLUMN)
        data = score, username

    else:
        score = 1

        sql = dbe.getInsertStatement(Const.NUM_EDITS_TABLE, [Const.NumEditsTable.USERNAME_COLUMN, column_to_increment])
        data = username, score
    logMessage("Incrementing user_edits for user {0}, column: {1} new count: {2}"
               .format(username, column_to_increment, score))
    dbe.executeSql(sql, data)


def addToRecurringPostTable(mconfig, timestamp, permalink, post_id):
    if mconfig is None or timestamp is None or permalink is None or post_id is None:
        logMessage("Error mconfig or post data is None. Cannot add to recurring post table", logging.ERROR)
        return
    else:
        insert = dbe.getInsertStatement(Const.RECURRING_POSTS_TABLE, [Const.RecurringPostsTable.SUBREDDIT_COLUMN,
                                                                      Const.RecurringPostsTable.TIMESTAMP_COLUMN,
                                                                      Const.RecurringPostsTable.POST_ID_COLUMN,
                                                                      Const.RecurringPostsTable.DATE_COLUMN,
                                                                      Const.RecurringPostsTable.PERMALINK_COLUMN])
        data = (mconfig.subreddit, timestamp, post_id, datetime.date.today(), permalink)
        dbe.executeSql(insert, data)


def isNewMessage(msg):
    """
    Checks if we've already seen the given message. Also makes sure it's a message, instead of a comment reply
    :param msg: the Inbox item
    :return:
    """
    select = "SELECT {1} FROM {0} " \
             "WHERE {1} = %s".format(Const.MESSAGE_INFO_TABLE,
                                     Const.MessageInfoTable.ID_COLUMN)
    data = msg.id,
    new_msg = dbe.executeSqlFetchOne(select, data) is None
    return new_msg


def getDateFromTimestamp(timestamp, get_datetime=False):
    if not timestamp:
        return None
    d = datetime.datetime.fromtimestamp(timestamp)
    return d.date() if not get_datetime else d


def persistMessageInfo(item, is_reply=False):
    """
    Save the message data to the database
    :param is_reply:
    :param item:
    :return:
    """
    ignored = []

    author_name = "N/A"
    if item.author is not None:
        author_name = item.author.name
    if author_name in ignored:
        return

    insert = dbe.getInsertStatement(Const.MESSAGE_INFO_TABLE, [Const.MessageInfoTable.ID_COLUMN,
                                                               Const.MessageInfoTable.USER_COLUMN,
                                                               Const.MessageInfoTable.SUBREDDIT_COLUMN,
                                                               Const.MessageInfoTable.SUBJECT_COLUMN,
                                                               Const.MessageInfoTable.TIMESTAMP_COLUMN,
                                                               Const.MessageInfoTable.DATE_COLUMN])

    try:
        subreddit = getSubredditFromMessageSubject(item.subject)
        date = getDateFromTimestamp(item.created_utc)
        if is_reply:
            subject = item.body
        else:
            subject = item.subject

        data = item.id, author_name, subreddit, subject, int(item.created_utc), date
        if isNewMessage(item):
            logMessage("Saving message info to db. id: {0} user: {1} subject: {2}"
                       .format(item.id, author_name, subject))
            dbe.executeSql(insert, data)

    except Exception:
        logMessage("Error persisting message info to db")


def getSubredditFromMessageSubject(subject):
    logMessage("Determining subreddit from a message subject: {0}".format(subject), logging.DEBUG)
    return parseSubredditFromMessageSubject(subject)


class _LazyDbExecute:
    def __getattr__(self, name):
        from db import db_execute
        return getattr(db_execute, name)


dbe = _LazyDbExecute()
