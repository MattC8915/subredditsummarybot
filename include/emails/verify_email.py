import string
import random
from datetime import datetime, timedelta

from db import db_execute as dbe
from emails.email_util import sendEmail
from util import Const
from util.Const import getBaseUrl
from util.logging.log import logException


def createRandomCode(num_digits=24):
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=num_digits))


def getConfirmationLink(confirm_code):
    return getBaseUrl() + "/confirm/" + confirm_code


def persistConfirmationCode(confirm_code, email_address, user_id):
    insert = f"INSERT INTO {Const.EMAIL_CONFIRMATION_CODE_TABLE} ({Const.EmailConfirmationCode.USER_ID_COLUMN}, " \
             f"{Const.EmailConfirmationCode.CONFIRMATION_CODE_COLUMN}, {Const.EmailConfirmationCode.EMAIL_COLUMN}, " \
             f"{Const.EmailConfirmationCode.TIMESTAMP_COLUMN}) " \
             f"VALUES (%s, %s, %s, %s)"
    data = user_id, confirm_code, email_address, datetime.now()
    dbe.executeSql(insert, data)


def getNumberOfConfirmationEmailsSentRecently(email_address, num_minutes):
    timestamp_x_mins_ago = datetime.now() - timedelta(minutes=num_minutes)
    timestamp_x_mins_ago = timestamp_x_mins_ago.timestamp()
    select = f"SELECT count(*) " \
             f"FROM {Const.SENT_MESSAGES_TABLE} " \
             f"WHERE {Const.SentMessageTable.USER_COLUMN} = %s " \
             f"AND {Const.SentMessageTable.TIMESTAMP_COLUMN} >= %s " \
             f"AND {Const.SentMessageTable.SUBJECT_COLUMN} ilike %s"
    data = email_address, timestamp_x_mins_ago, "Verify your email%"
    result = dbe.executeSqlFetchOne(select, data)
    count = result[0]
    return count


def sendVerificationEmail(email_address, user_id):
    import account_util

    confirm_code = createRandomCode()
    try:
        persistConfirmationCode(confirm_code, email_address, user_id)
    except Exception as e:
        logException(e)
        confirm_code = createRandomCode()
        persistConfirmationCode(confirm_code, email_address, user_id)
    display_name = account_util.getRedditRoundupDisplayName(user_id)
    confirmation_link = getConfirmationLink(confirm_code)
    msg = (f"Hello {display_name},\nThis email address was recently entered as your contact email on "
           f"{getBaseUrl()}. If you did not do this, you can ignore this message. Otherwise please "
           f"verify your email address by clicking on the following link: {confirmation_link}\n"
           f"This link will expire after 24 hours.")
    sendEmail(email_address, "Verify your email for subreddit roundups", msg)




def isConfirmationEmailSent(email, user_id):
    select = f"SELECT * from {Const.EMAIL_CONFIRMATION_CODE_TABLE} " \
             f"WHERE {Const.EmailConfirmationCode.EMAIL_COLUMN} = %s " \
             f"AND {Const.EmailConfirmationCode.USER_ID_COLUMN} = %s"
    data = email, user_id
    result = dbe.executeSqlFetchOne(select, data)
    return result is not None
