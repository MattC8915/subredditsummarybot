import logging

from reddit import post_to_reddit
from util.logging.log import logMessage
from util import Const
warnings_for_users = {}


def addToReplyMessage(warning, username, warning_level=Const.WarningLevel.WARN):
    """
    Add the given warning to this user's list of warnings
    These will all be sent to the user if parsing their json is successful
    :param warning_level:
    :param warning:
    :param username:
    :return:
    """
    global warnings_for_users
    logMessage("Adding message for user {0} msg: {1}".format(username, warning), logging.INFO)
    if username in warnings_for_users:
        warnings_and_infos = warnings_for_users[username]
        if warning_level in warnings_and_infos:
            warnings_and_infos[warning_level].append(warning)
        else:
            warnings_and_infos[warning_level] = [warning]
    else:
        warnings_for_users[username] = {warning_level: [warning]}


def send_warning_reply(user, item_to_reply_to):
    """
    Gets the warnings for this user, and sends them as a reply
    to the given reply object.
    :param user:
    :param item_to_reply_to:
    :return:
    """
    global warnings_for_users
    reply_msg = ""
    logMessage("Sending warning reply to user: {0}".format(user))
    if user in warnings_for_users:
        user_warnings = warnings_for_users.pop(user)
        try:
            warn_list = user_warnings[Const.WarningLevel.WARN]
            for warning in warn_list:
                reply_msg += "[{0}] {1}\n\n".format(Const.WarningLevel.WARN, warning)
        except KeyError:
            pass
        try:
            info_list = user_warnings[Const.WarningLevel.INFO]
            for warning in info_list:
                reply_msg += "{0}\n\n".format(warning)
        except KeyError:
            pass

    try:
        logMessage("msg: {0}".format(reply_msg))
        if len(reply_msg.strip()) > 0:
            post_to_reddit.replyToRedditObject(item_to_reply_to, reply_msg)
    except Exception as e:
        logMessage("Unable to send message to user. Exception type: {0}. Reply: [{1}]".format(type(e), reply_msg),
                   logging.WARN)


def get_warnings_for_users():
    global warnings_for_users
    return warnings_for_users
