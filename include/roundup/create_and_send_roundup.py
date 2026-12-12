import datetime
import logging
import random
import re

import praw
import prawcore
import psycopg2
from praw.exceptions import APIException
from praw.models import Submission

import db.db_get_posts
from db import db_execute as dbe
from config_util import config_util
from db import matcher_db_helper as mdbh
from db import message_db_helper
from db import premade_config_db_helper
from db import open_search
from db.roundup_db_helper import markRoundupCompleted, persistRoundupPosts, updateRoundupStatus
from db import user_config_db_helper as ucdb
from emails.email_util import sendEmail, getAllVerifiedEmails
from model import config_models
from model import reddit_entities as red
from reddit import post_to_reddit
from roundup import gather_posts as gp
from roundup import reddit_pm_delivery
from roundup.producer_observability import ProducerReport, observeScoreRefresh
from roundup.roundup_message_renderer import addWebsiteLink, getDayHeader, getDayRangeHeader, \
    getDayRangeHeaderForTitle, renderDefaultPostfix, renderLongRoundupLinkBody, renderRoundupBody, \
    renderRoundupSubject
from roundup.score_refresh import refreshPostScores
from util import Const
from util.Const import RoundupStatus, DayToPost, getBaseUrl
from util.logging import log
from util.misc_util import get_last_x_days
def markRoundupEmpty(user, subject, roundup_id):
    message_db_helper.logSentMessage(user, "empty " + subject)
    updateRoundupStatus(roundup_id, RoundupStatus.EMPTY)
    log.logMessage("Roundup is empty, it will not be sent", logging.INFO)


def sendRoundup(subject, roundup, user, config, frequency: Const.MailFrequency, reply_obj=None, postfix=None, roundup_id=None):
    """
    Mail a roundup to a user (if it's their only roundup today).
    :return:
    """
    select_email = 'SELECT delivery FROM rruser ru join email_accounts ea on ea.user_id = ru.id where ea.username = %s'
    rruser_delivery = dbe.executeSqlFetchOne(select_email, (user,))
    rr_email = rruser_delivery and rruser_delivery[0] and (rruser_delivery[0].lower() == 'email')
    is_email = config and config.delivery_method == Const.DeliveryMethod.EMAIL or rr_email
    if is_email and (not roundup):
        markRoundupEmpty(user, subject, roundup_id)
    if is_email:
        log.logMessage(f'email config, skipping send {config.username}')
        return
    if not postfix:
        postfix = renderDefaultPostfix(frequency, config.subreddit, subject=subject)
    day_range = get_last_x_days(frequency.getNumDays())
    top_level_comment = None
    log.logMessage('Sending roundup to [{0}] for /r/[{1}]'.format(user, config.subreddit), logging.INFO)
    try:
        is_premade = isinstance(config, config_models.ModeratorConfig)
        if not roundup_id and (not is_premade):
            select_rid = 'SELECT id from roundup where config_id = %s order by date desc limit 1'
            rid_result = dbe.executeSqlFetchOne(select_rid, (config.id,))
            roundup_id = rid_result[0]
        sorted_days = sorted(day_range)
        is_premade_submission = is_premade and config.post_type == Const.RecurringPostType.SUBMISSION
        roundup_body = renderRoundupBody(roundup, config, frequency, sorted_days, roundupId=roundup_id, postfix=postfix, isPremade=is_premade, isPremadeSubmission=is_premade_submission, subject=subject)
        if roundup_body is None:
            markRoundupEmpty(user, subject, roundup_id)
            return None
        if is_email:
            log.logMessage('Not sending this roundup. It needs to be emailed')
            return None
        if config.is_special:
            if not Const.OPERATOR_REDDIT_USERNAME:
                log.logMessage("Special roundup ready; configure OPERATOR_REDDIT_USERNAME for notification")
                return None
            special_subject = f'Special roundup: {config.subreddit}'
            special_body = f'{getBaseUrl()}/roundups/{roundup_id}'
            log.logMessage(f'Sending special roundup notification for /r/{config.subreddit} to {Const.OPERATOR_REDDIT_USERNAME}', logging.INFO)
            post_to_reddit.sendMessageToRedditor(Const.OPERATOR_REDDIT_USERNAME, special_subject, special_body, roundup_id=roundup_id)
        elif reply_obj is not None:
            log.logMessage('Sending roundup reply')
            try:
                return post_to_reddit.replyToRedditObject(reply_obj, subject + '\n\n' + roundup_body)
            except prawcore.Forbidden:
                log.logMessage('403!! I might be banned from {0}'.format(config.subreddit))
        elif is_premade_submission:
            log.logMessage('Posting roundup submission')
            try:
                subject = config.create_thread_title
            except AttributeError:
                pass
            try:
                range_for_title = getDayRangeHeaderForTitle(sorted_days[0], frequency.getNumDays())
                return post_to_reddit.createRoundupSubmission(title=subject, body=roundup_body, mod_config=config, reply_comment=postfix.strip(), range_for_title=range_for_title)
            except prawcore.Forbidden:
                log.logMessage('403!! I might be banned from {0}'.format(config.subreddit))
        else:
            if is_email:
                return
            should_send = shouldMailUser(config.username, roundup_body)
            if should_send:
                if len(roundup_body) > 10000:
                    log.logMessage(f'SENDING LONG roundup to {config.username}')
                    reddit_pm_delivery.sendRoundupLinksToUserSynchronously(config.username)
                else:
                    post_to_reddit.sendMessageToRedditor(user, subject, roundup_body, roundup_id=roundup_id)
    except (prawcore.TooLarge, praw.exceptions.APIException) as e:
        log.logMessage('!!ERROR This exception occurred trying to send roundup: ' + str(e))
    return top_level_comment

def sendLongRoundup(roundup, subject, user, reply_obj=None, postfix=None, roundup_id=None):
    """
    Posts the message to the configured roundup dump thread.
    This is done when the message is too long for a PM. The link to
    the comment thread will be sent to the user
    :return: the link to the top comment of this comment thread
    """
    top_level_comment = createLongRoundupComments(roundup, subject)
    response = renderLongRoundupLinkBody(top_level_comment, postfix=postfix)
    if reply_obj:
        post_to_reddit.replyToRedditObject(reply_obj, subject + '\n\n' + response)
        updateRoundupStatus(roundup_id, RoundupStatus.GOOD)
    else:
        post_to_reddit.sendMessageToRedditor(user, subject, response, log_this=True, roundup_id=None)
        updateRoundupStatus(roundup_id, RoundupStatus.GOOD)
    return top_level_comment


class MyException(Exception):
    pass


class RoundupProducerFailure(Exception):
    def __init__(self, frequency, failures):
        self.frequency = frequency
        self.failures = list(failures)
        super().__init__(
            f"{frequency.value} roundup producer failed for {len(self.failures)} failure(s)"
        )


def createLongRoundupComments(roundup, subject):
    log.logMessage('Creating long roundup')
    reply_submission = Submission(reddit=post_to_reddit.getSummarybotReddit(), id=post_to_reddit.getDumpPostId())
    top_level_reply = post_to_reddit.replyToRedditObject(reply_submission, subject)
    reg = '\\/u\\/([\\w\\-\\_]+) said'
    try:
        day_text = ''
        sorted_matchers = config_util.sort_matchers(list(roundup.keys()))
        for matcher in sorted_matchers:
            matcher_body = roundup[matcher]
            matcher_title = matcher.getRoundupText()
            day_text += matcher_title + matcher_body + '\n\n'
        day_text = re.sub(reg, '\\g<1> said', day_text)
        if len(day_text) >= 10000:
            raise MyException('Manual too large exception')
        post_to_reddit.replyToRedditObject(top_level_reply, day_text)
    except (APIException, prawcore.exceptions.TooLarge, MyException):
        sorted_matchers = config_util.sort_matchers(list(roundup.keys()))
        for matcher in sorted_matchers:
            matcher_body = roundup[matcher]
            if matcher_body is None or matcher_body == '':
                continue
            matcher_title = matcher.getRoundupText()
            matcher_section = matcher_title + matcher_body
            matcher_section = re.sub(reg, '\\g<1> said', matcher_section)
            try:
                post_to_reddit.replyToRedditObject(top_level_reply, matcher_section)
            except (APIException, prawcore.exceptions.TooLarge):
                newline_split = matcher_body.split('\n')
                messages = []
                message = ''
                for next_post in newline_split:
                    log.logMessage(f'Current Message length: {len(message)}')
                    msg_next_post = message + next_post + '\n'
                    log.logMessage(f'new Message length: {len(msg_next_post)}')
                    msg_next_post = re.sub(reg, '\\g<1> said', msg_next_post)
                    if len(msg_next_post) >= 9000:
                        log.logMessage(f'APPENDING message length: {len(message)}')
                        messages.append(message)
                        message = next_post + '\n'
                    else:
                        log.logMessage(f'msg_next_post length: {len(msg_next_post)}')
                        message = msg_next_post
                log.logMessage(f'LAST message length: {len(message)}')
                messages.append(message)
                for apt_sized_message in messages:
                    if apt_sized_message:
                        log.logMessage(f'appropriate sized msg: {len(matcher_title + apt_sized_message)}')
                        post_to_reddit.replyToRedditObject(top_level_reply, matcher_title + apt_sized_message)
    return post_to_reddit.getReadRedditObject(top_level_reply).permalink


def alreadySentMailForUserAndSub(user_sub_map, user, sub):
    if user in user_sub_map:
        sub_list = [s.lower() for s in user_sub_map[user]]
        if sub.lower() in sub_list:
            return True
    return False


def shouldMailUser(username, roundup_text):
    """
    Return true if the user only gets 1 roundup today
    @param roundup_text:
    @param username:
    @return:
    """
    return True


def loadMatcherBundles(configs, frequency, sanitizeLogs=False, failures=None, producerReport=None):
    """
    Load each participating config's matchers once for both candidate selection
    and final roundup generation. A broken config remains isolated from the
    other configs in the invocation.
    """
    loadedBundles = []
    for config in configs:
        try:
            matchers, categories = mdbh.getMatchersAndCategoriesForSubreddit(
                config.subreddit, config.username, config.config_id)
            matchers = config_util.sort_matchers(list(matchers))
            loadedBundles.append((config, (matchers, categories)))
        except Exception as e:
            if producerReport is not None and config.delivery_method == Const.DeliveryMethod.REDDIT:
                producerReport.terminal(config, "matcher_load_failure", "matcher_load", e)
            if sanitizeLogs:
                if failures is not None:
                    failures.append(e)
                log.logMessage(
                    f"Scheduled roundup matcher load failure count=1 "
                    f"cadence={frequency.value} state=failed",
                    logging.ERROR,
                )
            else:
                log.logException(e, f"{frequency.value} mail exception for config: {config.config_id}")
    return loadedBundles


def matcherBundleContainsType(matcherBundle, matcherType):
    matchers, _ = matcherBundle
    return any(matcher.matcher_type == matcherType for matcher in matchers)


def deduplicatePostsById(postList):
    deduplicatedPosts = []
    seenIds = set()
    for post in postList:
        if post.id not in seenIds:
            seenIds.add(post.id)
            deduplicatedPosts.append(post)
    return deduplicatedPosts


def selectScoreRefreshCandidates(postList, matcherBundles, theseAreComments, producerReport=None):
    """
    Select the persisted objects whose scores can affect any participating
    config. Catch-all matchers retain the complete eligible entity set.
    """
    completePostList = deduplicatePostsById(postList)
    if not getattr(Const, "SCORE_REFRESH_PREFILTER_ENABLED", True):
        return completePostList
    matcherType = Const.MatcherType.COMMENT if theseAreComments else Const.MatcherType.POST
    matchers = [matcher for matcherBundle in matcherBundles
                for matcher in matcherBundle[0] if matcher.matcher_type == matcherType]
    if not matchers:
        return []
    if any(matcher.category is None for matcher in matchers):
        return completePostList

    try:
        return [post for post in completePostList
                if any(matcherMatchesPostCategory(post, matcher) for matcher in matchers)]
    except Exception as e:
        if producerReport is not None:
            producerReport.recovered("score_refresh", e, "prefilter")
        log.logException(e, f"Score refresh prefilter failed for "
                            f"{'comments' if theseAreComments else 'posts'}; using complete set")
        return completePostList


def attachPersistedParentPostsForComments(subComments, subPosts=None, backoff=5):
    """Attach comment parents from already loaded or OpenSearch data only."""
    return open_search.attachParentPostsForComments(
        subComments, subPosts, backoff, allowRedditFallback=False
    )


def attachParentsForScorePrefilter(subComments, subPosts=None, producerReport=None):
    if not Const.SCORE_REFRESH_PREFILTER_ENABLED:
        open_search.attachParentPostsForComments(subComments, subPosts)
        return True
    try:
        attachPersistedParentPostsForComments(subComments, subPosts)
        return True
    except Exception as error:
        if producerReport is not None:
            producerReport.recovered("shared_fetch", error, "parent_attachment")
        log.logException(error, "Persisted comment parent lookup failed; using complete comment set")
        return False


def createRoundups(user_configs, frequency: Const.MailFrequency, force_send=False, deliveryDate=None, refreshSession=None, deliveryMode=Const.REDDIT_PM_PRODUCER_MODE_LEGACY, producerReport=None):
    """
    Sends mail for every Config that is passed in
    :param force_send:
    :param user_configs:
    :param frequency:
    :return:
    """
    if deliveryDate is None:
        deliveryDate = Const.getEmailDeliveryDate()
    if deliveryMode not in (Const.REDDIT_PM_PRODUCER_MODE_LEGACY, Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE):
        deliveryMode = Const.REDDIT_PM_PRODUCER_MODE_LEGACY
    if deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE and (not force_send):
        producerReport = producerReport or ProducerReport(frequency, deliveryDate)
    else:
        producerReport = None
    reportArgs = {'producerReport': producerReport} if producerReport is not None else {}
    users_that_got_mail = set()
    failures = []
    already_messaged_map = {} if force_send else message_db_helper.getUsersThatHaveBeenMessagedToday(frequency, deliveryDate=deliveryDate)
    configs_to_message = []
    premade_ids = premade_config_db_helper.getAllPremadeConfigIds()
    verified_emails = getAllVerifiedEmails()
    for next_user_config in user_configs:
        if next_user_config.delivery_method == Const.DeliveryMethod.EMAIL and next_user_config.username.lower() not in verified_emails:
            log.logMessage(f'Unverified email, skipping {next_user_config.username}')
            continue
        if next_user_config.config_id not in premade_ids:
            if next_user_config.delivery_method != Const.DeliveryMethod.EMAIL and alreadySentMailForUserAndSub(already_messaged_map, next_user_config.username, next_user_config.subreddit):
                continue
            configs_to_message.append(next_user_config)
    if deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE:
        log.logMessage(f'Scheduled roundup producer count={len(configs_to_message)} cadence={frequency.value}')
    else:
        log.logMessage(f'We will send mail to {len(configs_to_message)} user configs')
        log.logMessage(f'{[str(c) for c in configs_to_message]}')
    if producerReport is not None:
        producerReport.establish([c for c in configs_to_message if c.delivery_method == Const.DeliveryMethod.REDDIT])
        producerReport.start('matcher_load')
    if deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE and (not force_send):
        configs_to_message = reddit_pm_delivery.preflightScheduledRecipients(configs_to_message, frequency, deliveryDate, failures, producerReport)
    loadedConfigBundles = loadMatcherBundles(configs_to_message, frequency, sanitizeLogs=deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE, failures=failures, **reportArgs)
    configs_to_message = [config for config, _ in loadedConfigBundles]
    if producerReport is not None:
        producerReport.loadedConfigs(sum((c.delivery_method == Const.DeliveryMethod.REDDIT for c in configs_to_message)))
        producerReport.stage = 'shared_fetch'
    days = get_last_x_days(frequency.getNumDays())
    subreddit_set = set([c.subreddit.lower() for c in configs_to_message])
    sorted_subreddits = gp.sortSubreddits(list(subreddit_set), configs_to_message)
    for next_subreddit in sorted_subreddits:
        if deliveryMode != Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE:
            log.logMessage(f'Next subreddit: {next_subreddit}')
        configBundlesForSubreddit = [configBundle for configBundle in loadedConfigBundles if configBundle[0].subreddit.lower() == next_subreddit.lower()]
        sharedReport = producerReport if any((c.delivery_method == Const.DeliveryMethod.REDDIT for c, _ in configBundlesForSubreddit)) else None
        reportArgs = {'producerReport': sharedReport} if sharedReport is not None else {}
        matcherBundlesForSubreddit = [matcherBundle for _, matcherBundle in configBundlesForSubreddit]
        get_posts = any((matcherBundleContainsType(bundle, Const.MatcherType.POST) for bundle in matcherBundlesForSubreddit))
        get_comments = any((matcherBundleContainsType(bundle, Const.MatcherType.COMMENT) for bundle in matcherBundlesForSubreddit))
        if producerReport is not None:
            producerReport.stage = 'shared_fetch'
        if sharedReport is not None:
            sharedReport.start('shared_fetch')
        sub_posts = db.db_get_posts.getPostsFromDb(next_subreddit, days, False) if get_posts else []
        sub_comments = db.db_get_posts.getPostsFromDb(next_subreddit, days, True) if get_comments else []
        commentPrefilterFailed = sub_comments and (not attachParentsForScorePrefilter(sub_comments, sub_posts, **reportArgs))
        if producerReport is not None:
            producerReport.stage = 'score_refresh'
        if sharedReport is not None:
            sharedReport.emit('shared_fetch', 'complete', posts=len(sub_posts), comments=len(sub_comments))
            sharedReport.start('score_refresh')
        with observeScoreRefresh(sharedReport):
            sub_posts = updatePostScores(selectScoreRefreshCandidates(sub_posts, matcherBundlesForSubreddit, False, **reportArgs), False, refreshSession=refreshSession)
            comment_candidates = deduplicatePostsById(sub_comments) if commentPrefilterFailed else selectScoreRefreshCandidates(sub_comments, matcherBundlesForSubreddit, True, **reportArgs)
            sub_comments = updatePostScores(comment_candidates, True, refreshSession=refreshSession)
        if sharedReport is not None:
            sharedReport.emit('score_refresh', 'complete', posts=len(sub_posts), comments=len(sub_comments))
        for next_config, matcherBundle in configBundlesForSubreddit:
            shouldEnqueue = deliveryMode == Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE and (not force_send) and (next_config.delivery_method == Const.DeliveryMethod.REDDIT)
            observation = {'stage': 'rendering', 'excluded': [next_config.username, next_config.subreddit]}
            try:
                if next_config.config_id in premade_ids:
                    continue
                formatted_mail_subject = renderRoundupSubject(frequency, next_subreddit, days[0])
                if shouldEnqueue:
                    observation['excluded'].append(formatted_mail_subject)
                    observation['stage'] = 'generation'
                    roundup, matching_posts, matching_comments = buildRoundupForDelivery(next_config, sub_posts, sub_comments, matcherBundle=matcherBundle, sanitizeLogs=True)
                    observation['excluded'].extend((value for value in roundup.values() if isinstance(value, str)))
                    observation['stage'] = 'queue_handoff'
                    handoff = reddit_pm_delivery.handoffScheduledRoundup(next_config, frequency, formatted_mail_subject, roundup, matching_posts, matching_comments, days, deliveryDate=deliveryDate, handoffObservation=observation)
                    if producerReport is not None:
                        producerReport.committed(next_config, handoff)
                    users_that_got_mail.add(next_config.username)
                else:
                    try:
                        roundup, roundup_id = findMatchesAndCreateRoundup(next_config, sub_posts, sub_comments, deliveryDate=deliveryDate, matcherBundle=matcherBundle)
                    except psycopg2.errors.UniqueViolation as e:
                        if 'config_id_date' in str(e) or 'delivery_config' in str(e):
                            log.logMessage(f'Unique violation on table roundup. skipping {next_config}')
                            continue
                        raise e
                    except psycopg2.errors.ForeignKeyViolation as e:
                        log.logMessage(f'ForeignKeyViolation for config {next_config.config_id} (config was likely deleted). skipping. Detail: {e}')
                        dbe.restart_db_connection()
                        continue
                    if isinstance(roundup_id, tuple):
                        roundup_id = roundup_id[0]
                    users_that_got_mail.add(next_config.username)
                    sendRoundup(formatted_mail_subject, roundup, next_config.username, config=next_config, frequency=frequency, roundup_id=roundup_id)
                    if next_config.delivery_method == Const.DeliveryMethod.EMAIL:
                        markRoundupCompleted(roundup_id)
            except Exception as e:
                if shouldEnqueue:
                    failures.append(e)
                    if producerReport is not None:
                        stage = observation['stage']
                        producerReport.terminal(next_config, 'handoff_failure' if stage == 'queue_handoff' else 'generation_failure', stage, e, observation['excluded'])
                else:
                    log.logException(e, f'{frequency.value} mail exception for config: {next_config.config_id}')
    if producerReport is not None:
        producerReport.emit('generation', 'ordinary_finished')
    elif deliveryMode != Const.REDDIT_PM_PRODUCER_MODE_ENQUEUE:
        log.logMessage(f'Just created roundups to {len(users_that_got_mail)} users: {users_that_got_mail}')
    if failures:
        raise RoundupProducerFailure(frequency, failures)


def getPostComments(post):
    return post.num_comments


def getPostScore(post):
    return post.score


def getPostAwards(post):
    return len(post.awards)


def getBestRanking(post):
    return (post.score ** 2 + post.num_comments ** 2) / max(post.score + post.num_comments, 1)


def mergeSortPosts(posts, method):
    if len(posts) > 1:
        mid = len(posts) // 2
        lefthalf = posts[:mid]
        righthalf = posts[mid:]

        mergeSortPosts(lefthalf, method)
        mergeSortPosts(righthalf, method)

        i = 0
        j = 0
        k = 0
        while i < len(lefthalf) and j < len(righthalf):
            if method(lefthalf[i]) > method(righthalf[j]):
                posts[k] = lefthalf[i]
                i += 1
            else:
                posts[k] = righthalf[j]
                j += 1
            k += 1

        while i < len(lefthalf):
            posts[k] = lefthalf[i]
            i += 1
            k += 1

        while j < len(righthalf):
            posts[k] = righthalf[j]
            j += 1
            k += 1


def findMatchesAndCreateRoundup(config, posts, comments, human_readable_format=False, deliveryDate=None, matcherBundle=None):
    """
    Create matcher and category objects from this user's config,
    then loop through all given posts and find which ones are matches
    :param human_readable_format:
    :param comments:
    :param config: Config object
    :param posts: list of Post objects
    :return: the list of matchers
    """
    is_email = config.delivery_method == Const.DeliveryMethod.EMAIL
    user_roundup, matching_posts, matching_comments = buildRoundupForDelivery(config, posts, comments, human_readable_format=human_readable_format, matcherBundle=matcherBundle)
    roundup_id = persistRoundupPosts(matching_posts, config, deliveryDate=deliveryDate if is_email else None)
    if not roundup_id:
        raise Exception('Error saving roundup')
    if comments:
        persistRoundupPosts(matching_comments, config, roundup_id, deliveryDate=deliveryDate if is_email else None)
    return (user_roundup, roundup_id)


def buildRoundupForDelivery(config, posts, comments, human_readable_format=False, matcherBundle=None, sanitizeLogs=False):
    is_email = config.delivery_method == Const.DeliveryMethod.EMAIL
    if sanitizeLogs:
        log.logMessage('Scheduled roundup rendering count=1 state=building')
    else:
        log.logMessage(f'Generating roundup, user [{config.username}] for [/r/{config.subreddit}]')
    if matcherBundle is None:
        matchers, categories = mdbh.getMatchersAndCategoriesForSubreddit(config.subreddit, config.username, config.config_id)
        matchers = config_util.sort_matchers(matchers)
    else:
        matchers, categories = matcherBundle
    user_roundup = {}
    matching_posts = findMatchesForPosts(posts, matchers, these_are_comments=False) if posts else {}
    matching_comments = findMatchesForPosts(comments, matchers, these_are_comments=True) if comments else {}
    for matcher, post_lst in matching_posts.items():
        matcher_roundup = [] if human_readable_format else ''
        for post in post_lst:
            post_text = post.getRoundupText(matcher, human_format=human_readable_format)
            if human_readable_format:
                matcher_roundup.append(post_text)
            else:
                matcher_roundup += post_text
        if not human_readable_format:
            matcher_roundup += '\n\n' if is_email else ''
        user_roundup[matcher] = matcher_roundup
    for matcher, comment_lst in matching_comments.items():
        matcher_roundup = ''
        for comm in comment_lst:
            matcher_roundup += comm.getRoundupText(matcher, human_format=human_readable_format)
        matcher_roundup += '\n\n' if is_email else ''
        user_roundup[matcher] = matcher_roundup
    return (user_roundup, matching_posts, matching_comments)


def updatePostScores(post_list, these_are_comments, force_update=False, refreshSession=None):
    """
    Determines which posts/comments need to be updated. Then queries reddit to get
    the new Submission objects
    @param post_list:
    @param these_are_comments:
    @param force_update:
    :return:
    """
    if refreshSession is not None:
        return refreshPostScores(post_list, these_are_comments, session=refreshSession,
                                 forceUpdate=force_update)

    id_prefix = Const.REDDIT_SUBMISSION_PREFIX if not these_are_comments else Const.REDDIT_COMMENT_PREFIX
    fullnames_to_update = []
    final_post_list = []
    for next_post in post_list:
        if force_update or next_post.shouldUpdateScore():
            fullname = id_prefix + next_post.id
            fullnames_to_update.append(fullname)
        else:
            final_post_list.append(next_post)

    if len(fullnames_to_update) > 0:
        log.logMessage(
            f"Updating scores for {len(fullnames_to_update)} {'comments' if these_are_comments else 'posts'}")
        updated_posts = gp.redditInfoEndpoint(fullnames_to_update,
                                              these_are_comments=these_are_comments)

        for updated_p in updated_posts:
            final_post_list.append(updated_p)
    return final_post_list


def findMatchesForPosts(posts_on_day, matchers, these_are_comments=False):
    """
    Finds the posts that are matched by one of the given matchers
    :param these_are_comments:
    :param posts_on_day:
    :param matchers:
    :return:
    """
    matching_posts = {}
    log.logMessage(f"Checking matches for {len(posts_on_day)} {'comments' if these_are_comments else 'posts'}")

    if these_are_comments:
        matchers_to_look_at = [m for m in matchers if m.matcher_type == Const.MatcherType.COMMENT]
    else:
        matchers_to_look_at = [m for m in matchers if m.matcher_type == Const.MatcherType.POST]

    if not matchers_to_look_at:
        return matching_posts

    for p in posts_on_day:
        submission = p if isinstance(p, red.Post) else None
        for matcher in matchers_to_look_at:
            if matcherMatchesPost(submission, matcher):
                if matcher not in matching_posts:
                    matching_posts[matcher] = [submission]
                else:
                    matching_posts[matcher].append(submission)

    post_ids_that_have_been_matched = []
    for matcher in matchers:
        if these_are_comments and not matcher.matcher_type == Const.MatcherType.COMMENT or \
                not these_are_comments and not matcher.matcher_type == Const.MatcherType.POST:
            continue
        upvotes_needed = matcher.minimum_upvotes
        post_limit = matcher.limit
        sort_type = matcher.sort
        try:
            post_list = matching_posts[matcher]
            if sort_type == Const.MatcherSort.COMMENTS:
                sort_method = getPostComments
            elif sort_type == Const.MatcherSort.UPVOTES:
                sort_method = getPostScore
            elif sort_type == Const.MatcherSort.AWARDS:
                sort_method = getPostAwards
            elif sort_type == Const.MatcherSort.BEST:
                sort_method = getBestRanking
            else:
                raise Exception(f"Bad sort type: {sort_type}")
            mergeSortPosts(post_list, sort_method)
        except KeyError:
            continue
        posts_with_required_upvotes = []
        for post in post_list:
            if sort_type == Const.MatcherSort.AWARDS and len(post.awards) == 0:
                break
            if upvotes_needed is not None and post.score < upvotes_needed and sort_type == Const.MatcherSort.UPVOTES:
                break
            if post.id not in post_ids_that_have_been_matched and (
                    upvotes_needed is None or post.score > upvotes_needed) \
                    and (post_limit is None or len(posts_with_required_upvotes) < post_limit) \
                    and not post.score == Const.REMOVED_SUBMISSION_SCORE:
                posts_with_required_upvotes.append(post)
                post_ids_that_have_been_matched.append(post.id)
        matching_posts[matcher] = posts_with_required_upvotes
        if len(posts_with_required_upvotes) == 0:
            matching_posts.pop(matcher)
    return matching_posts


def getRandomKeywords(num_keywords, subreddit):
    sub_keyword_map = {
        "hiphopheads": ["kanye", "jay z", "gucci mane", "wiz khalifa", "snoop dogg", "50 cent", "future",
                        "brockhampton",
                        "young thug", "rakim", "lil xan", "trippie redd", "chance the rapper", "vic mensa",
                        "nicki minaj",
                        "lil wayne", "drake", "weeknd", "smino", "J.I.D", "earthgang", "based god", "run the jewels",
                        "death grips", "daye jack", "joey purp", "nas", "wu-tang", "ski mask", "shots fired",
                        "freestyle", "recommended if you like", "[original]"],
        "listentothis": ["hip hop", "reggae", "indie", "acoustic", "rnb", "pop"],
        "stocks": ["aapl", "amzn", "googl", "short", "bond", "etf", "news", "ipo"],
        "hockey": ["bruins", "blues", "avalanche", "rangers", "dangle", "silky mitts", "marchand", "islanders",
                   "red wings", "nashville", "marchand is god", "chicago", "toronto", "rat"],
        "baseball": ["dinger", "diving", "red sox", "cubs", "walk off", "pedroia", "altuve", "betts", "orioles",
                     "mets", "white sox", "mariners", "seattle", "dong fest", "brewers", "milwaukee"],
        "nfl": ["new england", "cowboys", "packers", "raiders", "eagles", "AB", "touchdown", "punt return", "diving",
                "tb12", "tom brady", "browns", "steelers"],
        "askhistorians": ["rome", "greece", "united states", "germany", "europe", "asia", "africa"],
        "indieheads": ["Tame Impala", "Vampire Weekend", "Fleet Foxes", "Bon Iver", "Radiohead", "Mushroom Kingdom",
                       "Beach House"],
        "popheads": ["Taylor Swift", "Ariana Grande", "Billie Eilish", "Charli XCX", "Camila Cabello", "Sia",
                     "cupcakke", "Lizzo"],
        "music": ["Metal", "Pop Punk", "Progressive Rock", "Rock", "Alternative", "Hip-Hop", "Folk", "RnB", "Pop",
                  "Beatles", "Clapton", "Grohl"],
        "javascript": ["react", "angular", "vue", "npm", "html", "css", "framework"]
    }
    used_nums = []
    keywords = tuple()
    if subreddit is not None and subreddit in sub_keyword_map:
        word_lst = sub_keyword_map[subreddit]
        while len(keywords) < num_keywords:
            random_num = random.randint(0, len(word_lst) - 1)
            if random_num not in used_nums:
                keywords += word_lst[random_num],
                used_nums.append(random_num)
    else:
        keywords = ("keyword", "example keyphrase", "last example")
    return keywords


def matcherMatchesPostCategory(post, matcher):
    """Match entity type, top-level-comment state, and category fields only."""
    if matcher.matcher_type == Const.MatcherType.COMMENT and not post.is_comment or \
            matcher.matcher_type == Const.MatcherType.POST and post.is_comment:
        return False

    if matcher.category is None:
        return not post.is_comment or post.is_top_level_comment

    if post.is_comment:
        if not post.is_top_level_comment:
            return False
        strings_to_match_on = {Const.KeywordType.LINK: post.parent_url,
                               Const.KeywordType.TITLE: post.parent_title,
                               Const.KeywordType.FLAIR: post.parent_flair,
                               Const.KeywordType.SELFTEXT: None,
                               Const.KeywordType.COMMENT: post.body}
    else:
        strings_to_match_on = {Const.KeywordType.LINK: post.url,
                               Const.KeywordType.TITLE: post.title,
                               Const.KeywordType.FLAIR: post.link_flair_text,
                               Const.KeywordType.SELFTEXT: post.selftext,
                               Const.KeywordType.COMMENT: None}

    return matcher.matches(strings_to_match_on)


def matcherMatchesPost(post: "red.Post", matcher):
    """
    Determine if a matcher matches a post.
    The score is ignored in this method
    :param post: the reddit post object
    :param matcher: the matcher object
    :return: True if a match is found, False if the post is removed or no match is found
    """
    if post.score == Const.REMOVED_SUBMISSION_SCORE:
        return False
    return matcherMatchesPostCategory(post, matcher)
