import logging
import os
import re
import time
from random import sample

import datetime
import praw
from praw import Reddit
from prawcore import Forbidden, ServerError, TooManyRequests
from praw.exceptions import APIException

from db import message_db_helper
from db import db_execute as dbe
from db.roundup_db_helper import updateRoundupStatus
from roundup.gather_posts import getSubreddit, recoverFrom429
from util.Const import isVps, DUMP_POST_ID, RoundupStatus
from util.logging.log import logMessage, logException
from util.logging.notify import notifyError
from util import Const
from reddit_pm_senders import REDDIT_PM_SENDERS

summarybot_reddit: Reddit = None




DELIVERY_BOT_USERNAME = REDDIT_PM_SENDERS[1]
delivery_reddit: Reddit = None


def getDeliveryReddit():
    """Return the optional, account-owned inbox client, never a read-pool client."""
    global delivery_reddit
    fields = ["SUMMARYBOT_DELIVERY_" + name for name in
              ("CLIENT_ID", "CLIENT_SECRET", "USERNAME", "PASSWORD", "USER_AGENT")]
    if not any(name in os.environ for name in fields):
        return None
    missing = [name for name in fields if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError("Incomplete summarybot-delivery configuration: " + ", ".join(missing))
    if os.environ["SUMMARYBOT_DELIVERY_USERNAME"] != DELIVERY_BOT_USERNAME:
        raise ValueError("SUMMARYBOT_DELIVERY_USERNAME must be exactly summarybot-delivery")
    if delivery_reddit is None:
        from reddit.reddit_pm_transport import createRedditPmClientForSender
        delivery_reddit = createRedditPmClientForSender(DELIVERY_BOT_USERNAME).reddit
    return delivery_reddit


def getRandomRedditObject():
    return sample(getAllRedditObjects(), 1)[0]


def getAllRedditObjects():
    return [getReaderReddit()]




def getSummarybotReddit():
    global summarybot_reddit
    if not summarybot_reddit:
        summarybot_reddit = praw.Reddit(client_id=Const.SUMMARYBOT_CLIENT_ID,
                                        client_secret=Const.SUMMARYBOT_CLIENT_SECRET,
                                        password=Const.SUMMARY_BOT_PASSWORD,
                                        user_agent=Const.SUMMARYBOT_USER_AGENT,
                                        username=Const.SUMMARY_BOT_USERNAME)

    return summarybot_reddit






def noLongerSupportedMessage(item_to_reply_to):
    subject = "Sorry, unrecognized command. This function may not be supported through reddit messages anymore. " \
              f"\n\nYou can go to {Const.getBaseUrl()} to modify your roundups " \
              "or create new ones. If you don't already have an account on the site, make sure to connect " \
              "your reddit account after registering."
    support = Const.getSupportMessage()
    if support:
        subject += "\n\n" + support
    replyToRedditObject(item_to_reply_to, subject)


def allowSend(user):
    if isVps():
        return True
    return bool(user and str(user) in Const.REDDIT_TEST_RECIPIENTS)


def sendMessageToRedditor(user, subject, body, log_this=True, raise_exc=False, roundup_id=None, is_retry=False):
    logMessage("Sending message to user [{0}] subject: [{1}]".format(user, subject))
    send_message = allowSend(str(user))
    if send_message:
        try:
            logMessage("Actually sending message for real".format(user, subject))
            getSummarybotReddit().redditor(user).message(subject, body)
            updateRoundupStatus(roundup_id, RoundupStatus.GOOD)
        except TooManyRequests as e:
            recoverFrom429(e, is_retry, sendMessageToRedditor, user, subject, body, log_this,
                           raise_exc, roundup_id, is_retry)
        except Exception as e:
            logMessage(f"Exception sending message to {user}: {str(e)}")
            if "servererror" in str(e).lower():
                time.sleep(60)
                sendMessageToRedditor(user, subject, body, log_this, roundup_id=roundup_id)
            elif "USER_DOESNT_EXIST" in str(e):
                message_db_helper.logSentMessage(user, "noexist " + subject)
                updateRoundupStatus(roundup_id, RoundupStatus.USER_NO_EXIST)
                if raise_exc:
                    raise e
            elif "NOT_WHITELISTED_BY_USER_MESSAGE" in str(e):
                updateRoundupStatus(roundup_id, RoundupStatus.WHITELIST)
                message_db_helper.logSentMessage(user, "whitelist " + subject)
                if raise_exc:
                    raise e
            elif "NO_TEXT" in str(e):
                updateRoundupStatus(roundup_id, RoundupStatus.EMPTY)
                logMessage(str(e), logging.ERROR)
                return
            elif "INVALID_USER" in str(e):
                updateRoundupStatus(roundup_id, RoundupStatus.INVALID_USER)
                message_db_helper.logSentMessage(user, "invalid " + subject)
                if raise_exc:
                    raise e
            elif "RATELIMIT" in str(e):
                recoverFrom429(e, is_retry, sendMessageToRedditor, user, subject, body, log_this, raise_exc, roundup_id, True)
            else:
                raise e
    else:
        logMessage("\tNot really sending")
    if log_this:
        message_db_helper.logSentMessage(user, subject)
    return send_message


def isBannedSub(subreddit):
    select = "SELECT * from banned_subs where LOWER(subreddit) = LOWER(%s)"
    data = subreddit,
    exists = dbe.executeSqlFetchOne(select, data)
    return exists is not None


def setBannedSub(subreddit):
    insert = ("INSERT INTO banned_subs (subreddit, date) VALUES (%s, %s) "
              "ON CONFLICT (subreddit) DO NOTHING")
    data = (subreddit.lower(), datetime.date.today(),)
    dbe.executeSql(insert, data)


def setDumpPostId(pid):
    insert = ("INSERT INTO dump_post (postid, date) values (%s, %s) "
              "ON CONFLICT ON (date) DO NOTHING")
    data = (pid, datetime.date.today())
    dbe.executeSql(insert, data)


def getDumpPostLastUpdated():
    d = getDp()
    return d[1]


def getDumpPostId():
    d = getDp()
    if d:
        return d[0]
    return DUMP_POST_ID


def getDp():
    select = "SELECT postid, date from dump_post"
    return dbe.executeSqlFetchOne(select, None)


def getReadRedditObject(reddit_obj):
    """Fetch post/comment metadata through the read pool, never the owning writer."""
    fullname = reddit_obj.fullname
    for metadata in getRandomRedditObject().info(fullnames=[fullname]):
        if metadata.fullname == fullname:
            return metadata
    raise LookupError(f"No Reddit metadata returned for {fullname}")


def replyToRedditObject(reply_obj, text, is_retry=False):
    """
    Replies to a message/thread/comment object
    :param reply_obj:
    :param text:
    :param is_retry:
    :return:
    """
    if reply_obj is None:
        logMessage("Null reply object, I can't reply to this", logging.WARN)
        return None
    logMessage("Replying to object id: [{0}] type: [{1}]".format(reply_obj, type(reply_obj)))
    override = isVps()
    if not override:
        if isinstance(reply_obj, (praw.models.Submission, praw.models.Comment)) and \
                "author" not in vars(reply_obj):
            metadata = getReadRedditObject(reply_obj)
            reply_obj.author = str(metadata.author) if metadata.author else "[deleted]"
        override = allowSend(reply_obj.author)
    try:
        if override:
            return reply_obj.reply(text)
    except ServerError as e:
        logMessage(f"ServerError (500) when replying to {reply_obj.id}, waiting 30s and retrying once", logging.WARNING)
        time.sleep(30)
        if override:
            try:
                return reply_obj.reply(text)
            except ServerError as e2:
                logMessage(f"ServerError (500) persisted on retry for {reply_obj.id}, marking message as read and skipping", logging.ERROR)
                try:
                    if not isinstance(reply_obj, praw.models.Submission):
                        reply_obj.mark_read()
                except:
                    pass
                return None
    except (TooManyRequests, praw.exceptions.APIException) as e:
        return recoverFrom429(e, is_retry, replyToRedditObject, reply_obj, text, True)
    except Exception as e:
        logMessage("error making reddit reply: " + str(e), logging.ERROR)
        if "TOO_MANY_COMMENTS" in str(e):
            notifyError("TOO_MANY_COMMENTS", "Need to create a new dump post")
            dump_subreddit = os.environ.get("SUMMARYBOT_DUMP_SUBREDDIT", "")
            if re.fullmatch(r"[A-Za-z0-9_]{3,21}", dump_subreddit) is None or not allowSend(None):
                logMessage("Dump post creation disabled: configure SUMMARYBOT_DUMP_SUBREDDIT and enable submission sending")
                raise
            last_updated = getDumpPostLastUpdated()
            if datetime.date.today() - last_updated > datetime.timedelta(days=1):
                sub = getSubreddit(dump_subreddit, getSummarybotReddit())
                dump_post = sub.submit("Roundup Post")
                logMessage("New dump post: " + dump_post.id)
                setDumpPostId(dump_post.id)
        raise e
    return None


def createRoundupSubmission(title: str, body: str, mod_config, reply_comment: str = None,
                            range_for_title=None, is_retry=False):
    subreddit = mod_config.subreddit
    if subreddit == Const.HIPHOPHEADS_SUBREDDIT_NAME:
        return
    if range_for_title and "for the week of" not in title:
        title = "{0} for the week of {1}".format(title.strip(), range_for_title)

    sub = getSubreddit(subreddit, getSummarybotReddit())

    flair_id = None

    try:
        is_flair_required = sub.post_requirements().get("is_flair_required", False)
        if is_flair_required:
            flair_id = getFlairId(mod_config.create_thread_flair, sub)
        if is_flair_required and not flair_id:
            notifyError(f"Didn't find flair id for sub: [{subreddit}] and flair: "
                       f"{mod_config.create_thread_flair}")
    except Forbidden as e:
        logException(e, f"Received 403 from {subreddit} - I am banned")
        setBannedSub(subreddit)
        message_db_helper.addToRecurringPostTable(mod_config, datetime.datetime.now().timestamp(), "", "")
        return None
    except Exception as e:
        logException(e, f"exception getting is_flair_required in {subreddit}")
        message_db_helper.addToRecurringPostTable(mod_config, datetime.datetime.now().timestamp(), "", "")
        return None

    post = None
    try:
        override = allowSend(None)
        if override:
            logMessage(f"submitting post {title} : {body} : {flair_id}")
            if subreddit == "mma":
                title = "[SPOILER] " + title
            post = sub.submit(title, selftext=body, flair_id=flair_id, spoiler=subreddit == "mma")
            post.subreddit = subreddit
            post.author = Const.SUMMARY_BOT_USERNAME
    except (TooManyRequests, praw.exceptions.APIException) as e:
        return recoverFrom429(e, is_retry, createRoundupSubmission, title, body, mod_config, reply_comment, range_for_title, True)
    except Exception as e:
        logMessage("error making roundup submission: " + str(e), logging.ERROR)
        post = None

        if "SUBREDDIT_NOTALLOWED_BANNED" in str(e):
            setBannedSub(subreddit)
            return

        if "SUBMIT_VALIDATION_FLAIR_REQUIRED" in str(e):
            message_db_helper.addToRecurringPostTable(mod_config, datetime.datetime.now().timestamp(),
                                                      "SUBMIT_VALIDATION_FLAIR_REQUIRED", "")
            raise e
    if mod_config.create_thread_flair and post and not flair_id:
        addFlairToSubmission(post, mod_config.create_thread_flair, mod_config.use_flair_template)

    if reply_comment and post:
        try:
            reply = replyToRedditObject(post, reply_comment)
            if subreddit.lower() == "engineeringresumes":
                reply.mod.distinguish(sticky=False)
        except Exception as e:
            logMessage("Unable to reply to roundup submission in {0}".format(subreddit), logging.ERROR)

    try:
        if subreddit.lower() == "engineeringresumes":
            post.mod.distinguish()
    except Exception as e:
        pass

    return post


def getFlairId(flair_text, subreddit_obj):
    flair_obj = None
    if flair_text:
        flair_obj = next((f for f in subreddit_obj.flair.link_templates
                          if f.get("text", "").lower() == flair_text.lower()), None)
        if not flair_obj:
            flair_obj = next((f for f in subreddit_obj.flair.link_templates
                              if flair_text.lower() in f.get("text", "").lower()), None)
    if not flair_obj:
        flair_obj = next((f for f in subreddit_obj.flair.link_templates
                          if f.get("text_editable", False)), None)
    return flair_obj["id"] if flair_obj else None


def addFlairToSubmission(submission_obj, flair, use_flair_template):
    if submission_obj is None:
        return
    choices = submission_obj.flair.choices()
    logMessage("Adding flair [{0}] to submission: {1}".format(flair, str(submission_obj)))

    for flair_choice in choices:
        if use_flair_template:
            flair_choice_text = flair_choice.get("flair_text", "")
            if flair_choice_text.lower() == flair.lower():
                flair_id = flair_choice["flair_template_id"]
                submission_obj.flair.select(flair_id)
                break
        else:
            is_editable = flair_choice.get("flair_text_editable", False)
            if is_editable:
                flair_id = flair_choice["flair_template_id"]
                submission_obj.flair.select(flair_id, flair)
                break


def searchSubreddits(query):
    oauth = getRandomRedditObject()
    result = oauth.subreddits.search(query=query, params={"sort": "relevance"})
    result_by_name = oauth.subreddits.search_by_name(query=query)
    sub_list = [s for s in result]
    sub_list += [s for s in result_by_name]
    dict_list = [{"public_description": r.description, "over18": r.over18, "display_name": r.display_name,
                  "name": r.fullname, "subscribers": r.subscribers, "title": r.title}
                 for r in sub_list if r.subscribers]
    dict_list = [dict(t) for t in {tuple(d.items()) for d in dict_list}]
    return dict_list


reader_reddit = None


def getReaderReddit():
    """Use a dedicated app-only client; never borrow any sender's credentials."""
    global reader_reddit
    fields = ("CLIENT_ID", "CLIENT_SECRET", "USER_AGENT")
    missing = ["READER_REDDIT_" + key for key in fields
               if not os.environ.get("READER_REDDIT_" + key, "").strip()]
    if missing:
        raise ValueError("Incomplete reader configuration: " + ", ".join(missing))
    if reader_reddit is None:
        reader_reddit = praw.Reddit(client_id=os.environ["READER_REDDIT_CLIENT_ID"],
                                   client_secret=os.environ["READER_REDDIT_CLIENT_SECRET"],
                                   user_agent=os.environ["READER_REDDIT_USER_AGENT"])
    return reader_reddit
