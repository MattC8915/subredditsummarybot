import datetime
import logging
from urllib.parse import urlencode

import prawcore
from praw.models import Submission, Subreddit

from config_util.config_util import isUnofficialConfig
from db.db_execute import executeSqlFetchOne
from db.message_db_helper import addToRecurringPostTable
from db.premade_config_db_helper import getAllModeratorConfigsForToday, getModeratorConfigForSubreddit
from db.roundup_db_helper import updateRoundupStatus
from reddit.post_to_reddit import sendMessageToRedditor, getSummarybotReddit, getRandomRedditObject, isBannedSub
from roundup.create_and_send_roundup import attachParentsForScorePrefilter, deduplicatePostsById, \
    findMatchesAndCreateRoundup, getRandomKeywords, loadMatcherBundles, matcherBundleContainsType, \
    selectScoreRefreshCandidates, sendRoundup, updatePostScores
from db.db_get_posts import getPostsFromDb
from util import Const
from util.Const import RoundupStatus
from util.logging.log import logMessage
from util.logging.notify import notifyError
from util.misc_util import get_last_x_days


def isSpecialSub(subreddit):
    special = ["hiphopheads"]
    return subreddit.lower() in special


def makeRecurringPosts(sub=None, refreshSession=None):
    logMessage(f'Looking for recurring posts. sub={sub}')
    if sub:
        targeted_config = getModeratorConfigForSubreddit(sub)
        if targeted_config is None:
            logMessage(f'No moderator config found for {sub}; skipping recurring post')
            return
        configs = [targeted_config]
    else:
        configs = getAllModeratorConfigsForToday()
    for mconfig in configs:
        if isSpecialSub(mconfig.subreddit):
            mconfig.is_special = True
        else:
            if isBannedSub(mconfig.subreddit):
                logMessage(f'Skipping {mconfig.subreddit}: banned')
                continue
            if isUnofficialConfig(mconfig):
                logMessage(f'{mconfig.subreddit} is unofficial, so a recap post will not be made')
                continue
        if alreadyMadeRecurringPost(mconfig.config_id):
            logMessage(f'Skipping {mconfig.subreddit}: already made post')
            continue
        submission = None
        if mconfig.post_type == Const.RecurringPostType.SUBMISSION:
            time_to_post = datetime.datetime.now().hour >= mconfig.create_thread_time
        elif mconfig.post_type == Const.RecurringPostType.COMMENT:
            submission = lookForSubmissionToReplyTo(mconfig)
            time_to_post = True
            if submission is None:
                logMessage('No submission found for config {0}'.format(mconfig.premade_name), logging.DEBUG)
                continue
            if alreadyRepliedToPost(submission.id):
                logMessage('Already replied to this post {0}'.format(submission.id), logging.ERROR)
                continue
            try:
                submission.upvote()
            except (prawcore.NotFound, prawcore.Forbidden, prawcore.ServerError) as e:
                logMessage(f'Non-fatal upvote failure for recurring post {submission.id} in {mconfig.subreddit}: {e}', logging.WARNING)
        else:
            notifyError(f'Error: moderator config for {mconfig.subreddit} is neither type COMMENT nor SUBMISSION')
            continue
        if not time_to_post and (not mconfig.is_special):
            logMessage(f'Skipping {mconfig.subreddit}, not time to post')
        else:
            is_daily = mconfig.day_to_post == Const.DayToPost.DAILY.value
            days = get_last_x_days(1 if is_daily else 7)
            post_title = 'Your {0} /r/{1} Recap\n\n'.format('Daily' if is_daily else 'Weekly', mconfig.subreddit)
            logMessage('Finding posts and generating roundup for {0} recurring thread'.format(mconfig.subreddit))
            subreddit = mconfig.subreddit
            loaded_bundles = loadMatcherBundles([mconfig], mconfig.frequency)
            if not loaded_bundles:
                continue
            matcherBundle = loaded_bundles[0][1]
            get_posts = matcherBundleContainsType(matcherBundle, Const.MatcherType.POST)
            get_comments = matcherBundleContainsType(matcherBundle, Const.MatcherType.COMMENT)
            sub_posts = getPostsFromDb(subreddit, days, False) if get_posts else []
            sub_comments = getPostsFromDb(subreddit, days, True) if get_comments else []
            commentPrefilterFailed = sub_comments and (not attachParentsForScorePrefilter(sub_comments, sub_posts))
            sub_posts = updatePostScores(selectScoreRefreshCandidates(sub_posts, [matcherBundle], False), False, refreshSession=refreshSession)
            comment_candidates = deduplicatePostsById(sub_comments) if commentPrefilterFailed else selectScoreRefreshCandidates(sub_comments, [matcherBundle], True)
            sub_comments = updatePostScores(comment_candidates, True, refreshSession=refreshSession)
            roundup, roundup_id = findMatchesAndCreateRoundup(mconfig, sub_posts, sub_comments, matcherBundle=matcherBundle)
            postfix = f"\n\n#####Please let me know if you have suggestions to make this roundup better for /r/{mconfig.premade_name} or if there are other subreddits that you think I should post in. I can search for posts based off keywords in the title, URL and flair - sorted by upvotes, \\# of comments, or awards. And I can also find the top comments overall or in specific threads."
            if Const.SUMMARY_BOT_USERNAME:
                weekly_query = urlencode({'to': Const.SUMMARY_BOT_USERNAME, 'subject': mconfig.premade_name, 'message': 'x'})
                daily_query = urlencode({'to': Const.SUMMARY_BOT_USERNAME, 'subject': mconfig.premade_name + ' daily', 'message': 'x'})
                postfix = f"\n\nIf you would like this roundup sent to your reddit inbox every week [send me a message with the subject '{mconfig.premade_name}'](https://www.reddit.com/message/compose?{weekly_query}). Or if you want a daily roundup, [use the subject '{mconfig.premade_name} daily'](https://www.reddit.com/message/compose?{daily_query}) (<--Click one of the links. The bot can't read chats, you must send a message). " + postfix
            if mconfig.subreddit.lower() == 'jpop':
                postfix = postfix.replace('#####Please', 'Please')
            post = sendRoundup(post_title, roundup, user='moderator sanctioned roundup', config=mconfig, frequency=mconfig.frequency, reply_obj=submission, postfix=postfix, roundup_id=roundup_id)
            if post is None:
                if mconfig.is_special:
                    updateRoundupStatus(roundup_id, RoundupStatus.POSTED)
                logMessage('Recurring post was not made for {0}'.format(mconfig.subreddit))
                continue
            logMessage(f'Recurring post made {post}, {type(post)}')
            timestamp = int(datetime.datetime.now().timestamp())
            if submission is not None:
                post_id = submission.id
                permalink = f'https://reddit.com/comments/{post_id}/_/{post.id}'
            else:
                post_id = post.id
                permalink = f'https://reddit.com/comments/{post_id}'
            try:
                timestamp = int(post.created_utc)
                permalink = 'https://reddit.com' + post.permalink
            except Exception as e:
                logMessage(f'Recurring post metadata fetch failed for {mconfig.subreddit}, config_id={mconfig.config_id}, roundup_id={roundup_id}, post_id={post.id}: {type(e).__name__}: {e}. Recording acknowledged publication with available timestamp and ID-based link {permalink}; not reposting.', logging.WARNING)
            addToRecurringPostTable(mconfig, timestamp, permalink, post_id)
            updateRoundupStatus(roundup_id, RoundupStatus.POSTED)


def alreadyMadeRecurringPost(config_id):
    select = f"SELECT * " \
             f"FROM {Const.RoundupTable.TABLE_NAME} " \
             f"WHERE {Const.RoundupTable.CONFIG_ID_COLUMN} = %s " \
             f"AND {Const.RoundupTable.DATE_COLUMN} = %s"
    data = (config_id, datetime.date.today())
    exist = executeSqlFetchOne(select, data)
    return exist is not None


def alreadyRepliedToPost(post_id):
    select = f"SELECT * " \
             f"FROM {Const.RECURRING_POSTS_TABLE} " \
             f"WHERE {Const.RecurringPostsTable.POST_ID_COLUMN} = %s "
    data = post_id,
    exist = executeSqlFetchOne(select, data)
    return exist is not None


def lookForSubmissionToReplyTo(mconfig):
    logMessage("Looking for recurring submission to reply to [{0}]".format(mconfig.subreddit))
    try:
        for submission in Subreddit(getRandomRedditObject(), mconfig.subreddit).new(limit=1000):
            if mconfig.reply_thread_title.lower() in submission.title.lower():
                if mconfig.reply_thread_author is None or \
                        mconfig.reply_thread_author.lower() == submission.author.name.lower():
                    logMessage("found submission with valid title and author")
                    day_posted = datetime.datetime.fromtimestamp(submission.created_utc)
                    weekday = day_posted.strftime("%A")
                    if (weekday.lower() != mconfig.day_to_post.lower()) and \
                            (mconfig.day_to_post.lower() != "daily"):
                        logMessage("it was posted on the wrong day ({0})".format(weekday))
                        continue
                    difference = datetime.datetime.now() - day_posted
                    if difference.days >= 1:
                        logMessage("it was posted more than a day ago ({})".format(day_posted))
                        continue
                    target = Submission(reddit=getSummarybotReddit(), id=submission.id)
                    target.author = submission.author.name if submission.author else "[deleted]"
                    target.subreddit = mconfig.subreddit
                    return target
    except Exception as e:
        logMessage(f"{str(e)} -- Failed looking in subreddit: " + mconfig.subreddit)
    return None
