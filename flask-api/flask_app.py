import json
import os
import re

from flask import Flask, request

from account_util import deleteRRUserAccount, sendPasswordReset, getUserSubreddits
from config_util.config_util import convertFrontendToBackendConfig, does_subreddit_exist, \
    createRedditRoundupUsername, createDefaultConfigForSub, editConfig, persistConfigDataFromJson
from db.db_execute import executeSql
from db.premade_config_db_helper import getJsonForPremadeConfig
from db.user_config_db_helper import getJsonForUser, deleteConfigsById, getConfigIdsForUsername, \
    persistRRUserIdUserConfigId, \
    getDeliveryAccountUsernamesForRRUserId, getSubredditNameFromUserConfigId, getUserConfigUsernamesForRRUserId, \
    getJsonForConfigId
from reddit.post_to_reddit import searchSubreddits, sendMessageToRedditor
from util import Const
from util.Const import MailFrequency, JSON_MAIL_TIME, JSON_USERNAME, JSON_CONFIG_ID
from util.logging.log import logException, logMessage
from util.logging.notify import notifyError

app = Flask(__name__)




def httpResponse(json_data, http_code=200):
    return json.dumps(json_data), http_code, {'ContentType': 'application/json'}


def successResponse(success_message, http_code=200):
    return httpResponse({"success": success_message}, http_code)


def errorResponse(error_msg, http_code=500):
    return httpResponse({"error": error_msg}, http_code)


def addRedditAccountError(error_type, username):
    update = f"UPDATE {Const.REDDIT_ACCOUNTS_TABLE} " \
             f"SET {Const.RedditAccounts.ERROR_COLUMN} = %s " \
             f"WHERE {Const.RedditAccounts.USERNAME_COLUMN} = %s"
    data = error_type, username
    executeSql(update, data)


@app.route("/testReddit/<username>", methods=["PUT"])
def testRedditMessage(username):
    try:
        logMessage("Sending test message to " + username)
        message = (f"You just connected this reddit account with {Const.getBaseUrl()}. "
                   "If you did not do this you may want to change your reddit password.")
        support = Const.getSupportMessage()
        if support:
            message += "\n\n" + support
        sendMessageToRedditor(username, "Welcome to subreddit roundups!", message, raise_exc=True)
    except Exception as e:
        logMessage("Error sending message: " + str(e))
        if "NOT_WHITELISTED_BY_USER_MESSAGE" in str(e):
            return errorResponse("NOT_WHITELISTED_BY_USER_MESSAGE")
        elif "INVALID_USER" in str(e):
            return errorResponse("INVALID_USER")
        elif "USER_DOESNT_EXIST" in str(e):
            return errorResponse("INVALID_USER")
        return errorResponse("error")
    return successResponse(True)


@app.route("/userConfig/<config_id>", methods=["DELETE"])
def deleteConfig(config_id):
    try:
        logMessage(f"Deleting config id: [{config_id}]")
        deleteConfigsById((config_id,))
    except Exception as e:
        logException(e)
        return errorResponse("Error deleting user config with id " + config_id, 500)
    return successResponse(config_id)


@app.route("/userConfig/<user_id>", methods=["PUT"])
def setConfig(user_id):
    default_username = createRedditRoundupUsername(user_id)
    user_id = float(user_id)
    config = request.json

    delivery_usernames = getDeliveryAccountUsernamesForRRUserId(user_id)

    if not isinstance(config, list):
        config = [config]
    try:
        backend_config = convertFrontendToBackendConfig(config, default_username, delivery_usernames)
        subs = [s[Const.JSON_NAME_OF_SUBREDDIT] for s in backend_config]
    except Exception as e:
        logException(e)
        notifyError("Error converting frontend to backend", json.dumps(config, indent=2))
        return errorResponse("Unexcpected error")
    try:
        editConfig(backend_config, rr_user_id=user_id)
    except Exception as e:
        logException(e)
        return errorResponse(str(e))
    return httpResponse({"success": subs}, 200)


@app.route("/copyConfig", methods=["PUT"])
def configCopy():
    config_id = request.json.get("config_id")
    user_id = request.json.get("user_id")
    username = getDeliveryAccountUsernamesForRRUserId(user_id)
    if not username:
        username = createRedditRoundupUsername(user_id)
    else:
        username = username[0][0]

    config_json = getJsonForConfigId(config_id)
    config_json[JSON_CONFIG_ID] = None
    config_json[JSON_USERNAME] = None
    config_json[JSON_MAIL_TIME] = 7
    success = persistConfigDataFromJson(config_json, username, user_id)
    if success and len(success) > 0:
        return httpResponse({"success": success[0]})
    return errorResponse("copy failed")


@app.route("/userConfig", methods=["GET"])
def getConfig():
    user_id = float(request.args.get("id"))
    subreddit = request.args.get("subreddit")
    if subreddit and not isinstance(subreddit, list):
        subreddit = [subreddit]
    usernames = getUserConfigUsernamesForRRUserId(user_id)
    json_lst = []
    for next_username in usernames:
        conf_json = getJsonForUser(next_username, subs=subreddit, include_config_id=True)
        if isinstance(conf_json, list):
            json_lst.extend(conf_json)
        else:
            json_lst.append(conf_json)
    return httpResponse(json_lst)


@app.route("/importReddit", methods=["POST"])
def importRedditConfigs():
    try:
        user_id = float(request.args.get("userId"))
        subreddit_map = getUserSubreddits(user_id)
        reddit_name = request.args.get("redditName")
        config_ids = getConfigIdsForUsername(reddit_name, get_multiple=True) or []
        for cid in config_ids:
            subreddit = getSubredditNameFromUserConfigId(cid).lower()
            if subreddit in list(subreddit_map.keys()):
                rr_user_config_id = subreddit_map[subreddit]
                if not rr_user_config_id == cid:
                    deleteConfigsById(cid)
            else:
                persistRRUserIdUserConfigId(cid, user_id)
    except Exception as e:
        logException(e)
        return errorResponse(str(e))
    return successResponse(True)


@app.route("/search", methods=["GET"])
def searchSubredditsEndpoint():
    try:
        query = request.args.get("query")
        reg = r"^[a-zA-Z\_0-9]+$"
        match = re.match(reg, query)
        if not match:
            return successResponse([])
        resp = searchSubreddits(query)
        return successResponse(resp)
    except Exception as e:
        logException(e)
        return errorResponse(str(e))


@app.route("/account", methods=["DELETE"])
def deleteAccount():
    try:
        user_id = request.args.get("id")
        deleteRRUserAccount(user_id)
        return successResponse(True)
    except Exception as e:
        logException(e)
        return errorResponse(str(e))


@app.route("/forgotPassword", methods=["POST"])
def forgotPassword():
    try:
        user_id = float(request.args.get("id"))
        deliver_method = request.args.get("deliver")
        account = request.args.get("account")
        use_email = deliver_method.lower() == Const.DeliveryMethod.EMAIL.lower()
        sendPasswordReset(user_id, use_email, account)
        return successResponse(True)
    except Exception as e:
        logException(e)
        return errorResponse(str(e))


@app.route("/checkSub", methods=["GET"])
def checkSubredditValidity():
    try:
        subreddit = request.args.get("sub")
        exists = does_subreddit_exist(subreddit)
        return successResponse(True) if exists else errorResponse("not found")
    except Exception as e:
        logException(e)
        return errorResponse(str(e))


@app.route("/premade/<sub>/<user_id>", methods=["GET"])
def getPremadeJson(sub, user_id):
    premade_json = getJsonForPremadeConfig(None, sub, convert_to_user_config=True, frequency=Const.MailFrequency.WEEKLY)
    if not premade_json:
        premade_json = createDefaultConfigForSub(sub, MailFrequency.WEEKLY, None)
    username = getUserConfigUsernamesForRRUserId(user_id)
    if not username:
        username = createRedditRoundupUsername(user_id)
    premade_json[Const.JSON_USERNAME] = username
    return httpResponse(premade_json)


if __name__ == '__main__':
    port = int(os.environ.get("FLASK_PORT", 5001))
    app.run(port=port)
