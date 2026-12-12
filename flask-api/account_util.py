from datetime import datetime

from config_util import config_util
from db import db_execute as dbe
from emails.email_util import sendEmail
from emails import verify_email
from reddit.post_to_reddit import sendMessageToRedditor
from util import Const
from util.Const import getBaseUrl


def getUserSubreddits(user_id):
    """
    Returns all of a user's subreddits, mapped to the corresponding user_config_id
    :param user_id:
    :return:
    """
    select = f"select id, {Const.ConfigTable.SUBREDDIT_COLUMN} " \
             f"from {Const.CONFIG_TABLE} " \
             f"WHERE id in " \
             f"(select {Const.RRUserIdUserConfigTable.CONFIG_ID_COLUMN} " \
             f"from {Const.RR_USER_CONFIG_TABLE} " \
             f"where {Const.RRUserIdUserConfigTable.RR_USER_ID_COLUMN} = %s)"
    data = user_id,
    result = dbe.executeSqlFetchAll(select, data)
    the_map = {r[1].lower(): r[0] for r in result}
    return the_map


def getRedditRoundupDisplayName(user_id):
    select = f"SELECT {Const.RRUser.USERNAME_COLUMN} " \
             f"FROM {Const.RR_USER_TABLE} " \
             f"WHERE id = %s"
    data = user_id,
    result = dbe.executeSqlFetchOne(select, data)
    return result[0]


def deleteRRUserAccount(user_id):
    config_util.deleteAllConfigsForRRUser(user_id)
    delete = f"DELETE FROM {Const.RR_USER_TABLE} " \
             f"WHERE id = %s;"
    data = user_id,
    deleted = dbe.executeSql(delete, data)
    return deleted


def insertPasswordResetCode(user_id, code):
    insert = f"INSERT INTO {Const.PASSWORD_RESET_CODE_TABLE} " \
             f"({Const.PasswordResetCode.USER_ID_COLUMN}, {Const.PasswordResetCode.CODE_COLUMN}, " \
             f"{Const.PasswordResetCode.TIMESTAMP_COLUMN}) " \
             f"VALUES (%s, %s, %s)"
    data = user_id, code, datetime.now()
    dbe.executeSql(insert, data)


def sendPasswordReset(user_id, use_email, account_name):
    code = verify_email.createRandomCode()
    url = getBaseUrl() + f"/passwordReset/{code}"
    insertPasswordResetCode(user_id, code)
    subject = "Roundup for Reddit password reset"
    body = f"You recently requested a password reset for Roundup for Reddit. Visit the following link to create " \
           f"a new password.\n\n{url}\n\nThis link will expire after 24 hours."
    if use_email:
        raise Exception("this should be handled by java")
    else:
        sendMessageToRedditor(account_name, subject, body)
