import re
import math
import statistics
from datetime import datetime, timedelta
import time
from collections import Counter
from itertools import islice
import praw
import progressbar
from praw.models import MoreComments
from prawcore import Redirect, NotFound, TooManyRequests, Forbidden, ServerError
from praw.exceptions import APIException

from db import db_execute as dbe
from db.alchemy.int_stats_model import IntStats, StatCategoryEnum
from db import metric_stats
from db import open_search
from db.post_cache_db_helper import getNumberUsersForSubs
from db.reddit_poll_checkpoint_db_helper import createCheckpointStore, normalizePollingSubreddit
from model import reddit_entities as red
from reddit import post_to_reddit as ptr
from util import Const
from util.Const import isVps, MatcherType, OS_POSTS_INDEX, REDDIT_SUBMISSION_PREFIX, REDDIT_COMMENT_PREFIX, \
    OS_COMMENTS_INDEX
from util.logging import log

reddit_usage_map = None
all_subs_cache = {}
POLL_OVERLAP_SECONDS = 5 * 60


def getSleepInterval():
    return 5 if isVps() else 1


def chunks(lst, n):
    if lst is None:
        return []
    """Yield successive n-sized chunks from lst."""
    if lst is None:
        return []
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def getAllSubs(matcher_type, sort_them=False):
    if matcher_type not in all_subs_cache:
        select = ("SELECT DISTINCT LOWER(subreddit) from config "
                  "LEFT OUTER JOIN matcher ON config.id = matcher.config_id "
                  "WHERE matcher.matcher_type = %s "
                  "AND config.enabled = 'true'")
        data = (matcher_type,)
        all_subs_cache[matcher_type] = [p[0] for p in dbe.executeSqlFetchAll(select, data)]
    subs = list(all_subs_cache[matcher_type])
    return subs if not sort_them else sortSubreddits(subs)


def clearAllSubsCache():
    all_subs_cache.clear()


def getCommentsFromTopPosts():
    log.logMessage("getCommentsFromTopPosts")
    timestamp = (datetime.now() - timedelta(days=2)).timestamp()
    subs = getAllSubs(MatcherType.COMMENT, sort_them=True)
    sort_subs = sortSubredditsByPosts(subs)[:50]

    for sub in sort_subs:
        log.logMessage(f"Next sub: {sub}")
        posts = open_search.getPostsSinceTimeStamp(sub, timestamp, OS_POSTS_INDEX)

        sorted_submissions = sorted(posts, key=lambda x: x.score, reverse=True)
        sorted_submissions = [p for p in sorted_submissions if p.score > 0]
        submission_score_cutoff = 0
        if len(sorted_submissions) > 1:
            scores = [p.score for p in sorted_submissions]
            score_std_dev = statistics.stdev(scores)
            score_mean = statistics.mean(scores)
            submission_score_cutoff = score_mean + score_std_dev/2

        comment_score_cutoff = 0
        sorted_comments = sorted(posts, key=lambda x: x.num_comments, reverse=True)
        sorted_comments = [p for p in sorted_comments if p.num_comments > 0]
        if len(sorted_comments) > 1:
            comments = [p.num_comments for p in sorted_comments]
            comments_std_dev = statistics.stdev(comments)
            comments_mean = statistics.mean(comments)
            comment_score_cutoff = comments_mean + comments_std_dev/2

        sorted_submissions = [p for p in sorted_submissions if p.score > submission_score_cutoff]
        sorted_comments = [p for p in sorted_comments if p.num_comments > comment_score_cutoff]
        post_set = set()
        post_set.update(sorted_submissions)
        post_set.update(sorted_comments)

        log.logMessage(f"\tLooking at posts with score > {submission_score_cutoff} or comments > {comment_score_cutoff}. "
                       f"Total posts: {len(post_set)}")
        existing_comments = open_search.getPostsSinceTimeStamp(sub, timestamp, OS_COMMENTS_INDEX)
        existing_comments = [ec.id for ec in existing_comments]
        new_comments = 0
        skipped_comments = 0
        num_posts = 0
        comments_to_save = []
        all_comments = []
        for next_post in post_set:
            num_posts += 1
            try:
                op = redditInfoEndpoint([next_post.id], False,
                                        convert_posts=False, skip_logging=True)[0]
            except IndexError:
                continue
            op.comment_sort = "top"
            op.comment_limit = 5
            try:
                comments = op.comments
            except TooManyRequests as e1:
                log.logMessage("Sleeping 10s, 429")
                time.sleep(10)
                comments = op.comments
            except Exception as e:
                log.logMessage(f"\tcaught exc: {e}")
                continue
            for c in comments:
                if str(c) in existing_comments:
                    skipped_comments += 1
                    continue
                if isinstance(c, MoreComments):
                    continue
                comment_obj = red.Comment.from_reddit_submission(c)
                new_comments += 1
                all_comments.append(comment_obj)
                if comment_obj.score > 0:
                    comments_to_save.append(comment_obj)
            if len(comments_to_save) > 500:
                open_search.savePosts(comments_to_save, OS_COMMENTS_INDEX)
                comments_to_save = []
        metric_stats.logGetPosts("getcomments_from_posts", [sub], len(comments_to_save))
        metric_stats.logRedditApiStats(comments_to_save, True)
        open_search.savePosts(comments_to_save, OS_COMMENTS_INDEX)
        log.logMessage(f"Done with {sub}.\n\tNew comments: {new_comments}\n\t"
                       f"Existing: {skipped_comments}\n\tPosts: {num_posts}")


def getPostsOfType(matcher_type, multireddit_size, reverse_sort=False):
    is_comment = matcher_type == MatcherType.COMMENT
    subs = []
    for subreddit in getAllSubs(matcher_type, sort_them=True):
        try:
            subs.append(normalizePollingSubreddit(subreddit))
        except ValueError:
            log.logMessage(f"Skipping invalid polling subreddit: {subreddit!r}")
    if reverse_sort:
        subs.reverse()
    entityType = "comment" if is_comment else "post"
    store = None
    if multireddit_size == 1:
        try:
            store = createCheckpointStore()
        except Exception as error:
            log.logMessage(f"Polling checkpoint unavailable ({type(error).__name__}); scanning full listings")
    try:
        for chunk in chunks(subs, multireddit_size):
            multireddit = "+".join(chunk)
            log.logMessage(f"Praw: Getting {'comments' if is_comment else 'posts'} from multi: [{multireddit}]")
            sub_obj = getSubreddit(multireddit, ptr.getRandomRedditObject())
            checkpoint = None
            if store is not None:
                try:
                    checkpoint = store.getCheckpoint(chunk[0], entityType)
                except Exception as error:
                    log.logMessage(f"Polling checkpoint unavailable ({type(error).__name__}); scanning full listings")
                    store.close()
                    store = None
            try:
                count, newest, complete = scanNewListing(sub_obj, is_comment, checkpoint)
            except (NotFound, Forbidden, Redirect) as error:
                log.logException(error)
                continue
            if store is not None and complete:
                try:
                    store.advanceCheckpoint(chunk[0], entityType, newest)
                    log.logMessage(f"Polling scan completed: {multireddit} {entityType}; checkpoint update submitted: {newest}")
                except Exception as error:
                    log.logMessage(f"Polling checkpoint save failed ({type(error).__name__}); data will be replayed")
                    store.close()
                    store = None
            elif checkpoint is not None and not complete:
                log.logMessage(f"Polling listing empty: {multireddit} {entityType}; checkpoint unchanged")
            metric_stats.logGetPosts(str(matcher_type) + ("_reverse" if reverse_sort else ""), chunk, count)
    finally:
        if store is not None:
            store.close()


def scanNewListing(subreddit, isComment, checkpoint):
    for attempt in range(2):
        try:
            return scanNewListingAttempt(subreddit, isComment, checkpoint)
        except (TooManyRequests, APIException) as error:
            if attempt:
                raise
            recoverFrom429(error)


def scanNewListingAttempt(subreddit, isComment, checkpoint):
    generator = subreddit.comments(limit=None) if isComment else subreddit.new(limit=None)
    iterator = iter(generator)
    cutoff = checkpoint - POLL_OVERLAP_SECONDS if checkpoint is not None else None
    newest = None
    count = 0
    reachedBoundary = False
    while not reachedBoundary:
        rawBatch = list(islice(iterator, 100))
        if not rawBatch:
            break
        retained = []
        for item in rawBatch:
            created = item.created_utc
            if isinstance(created, bool) or not math.isfinite(created) or created <= 0 or created > time.time() + 300:
                raise ValueError("Invalid Reddit listing timestamp")
            newest = max(newest or created, created)
            if cutoff is not None and created < cutoff:
                reachedBoundary = True
                break
            retained.append(item)
        posts = convertCommentBatch(retained) if isComment else [red.Post.from_reddit_submission(p) for p in retained]
        if any(p is None for p in posts):
            raise ValueError("Incomplete Reddit listing conversion")
        if isComment:
            red.persistRedditObjects(posts, True, attachParents=False)
        else:
            red.persistRedditObjects(posts, False)
        metric_stats.logRedditApiStats(posts, isComment)
        count += len(posts)
    if checkpoint is not None and newest is not None and not reachedBoundary:
        log.logMessage(f"Polling listing exhausted before overlap boundary: {subreddit} "
                       f"{'comment' if isComment else 'post'}; available items saved; historical coverage unconfirmed")
    return count, newest, newest is not None


def enrichCommentParents(comments):
    parentMap = {}
    for comment in comments:
        if comment.parent_post is None:
            parentId = comment.parent_post_id.removeprefix(REDDIT_SUBMISSION_PREFIX)
            parentMap.setdefault(parentId, []).append(comment)
    if parentMap:
        parents = redditInfoEndpoint(list(parentMap), False, convert_posts=False,
                                     skip_logging=True, persist=False)
        converted = []
        for parent in parents:
            post = red.Post.from_reddit_submission(parent)
            post.score = parent.score
            converted.append(post)
        open_search.attachParents(converted, parentMap)


def convertCommentBatch(rawComments):
    comments = []
    seen = set()
    for comment in rawComments:
        if comment.parent_id != comment.link_id or comment.id in seen:
            continue
        seen.add(comment.id)
        comments.append(red.Comment.from_reddit_submission(comment, enrichParent=False))
    enrichCommentParents(comments)
    return comments


def convertAndPersistPosts(generator, is_comment, cutoff_id=None, is_retry=False, persist=True):
    if is_comment:
        posts = []
        iterator = iter(generator)
        while True:
            batch = list(islice(iterator, 100))
            if not batch:
                break
            stop = next((i for i, p in enumerate(batch) if p.id == cutoff_id), None)
            converted = convertCommentBatch(batch if stop is None else batch[:stop])
            if persist:
                red.persistRedditObjects(converted, True, attachParents=False)
            metric_stats.logRedditApiStats(converted, True)
            posts.extend(converted)
            if stop is not None:
                break
        return posts
    posts = []
    try:
        for p in generator:
            if not p:
                continue
            if cutoff_id and cutoff_id == p.id:
                log.logMessage(f"I've already seen this post {cutoff_id}")
                break
            try:
                posts.append(red.Post.from_reddit_submission(p))
            except (NotFound, Forbidden):
                log.logMessage(f"NotFound err on individual post")
                continue
    except (NotFound, Forbidden, Redirect) as e:
        log.logMessage(f"[{e}] error on generator. Must be a private or closed subreddit?")
        log.logException(e)
        pass
    except (TooManyRequests, praw.exceptions.APIException, ServerError) as e2:
        log.logMessage(f"Inserting into db after exception - [{'comments' if is_comment else 'posts'}:{len(posts)}]")
        if persist:
            red.persistRedditObjects(posts, is_comment)
        metric_stats.logRedditApiStats(posts, is_comment)
        p2 = recoverFrom429(
            e2, is_retry, convertAndPersistPosts,
            generator, is_comment, cutoff_id, True, persist
        )
        posts.extend(p2)

    log.logMessage(f"Inserting into os - [{'comments' if is_comment else 'posts'}:{len(posts)}]")
    if persist:
        red.persistRedditObjects(posts, is_comment)
    metric_stats.logRedditApiStats(posts, is_comment)
    return posts


def getSubreddit(sub, reddit=None):
    if reddit is None:
        reddit = ptr.getRandomRedditObject()
    try:
        return reddit.subreddit(sub)
    except (TooManyRequests, praw.exceptions.APIException) as e:
        recoverFrom429(e)
        return reddit.subreddit(sub)


def getTopPosts(time_period, max_subs, multi_size, reverse_sort=False, job_identifier=None):
    subs = getAllSubs(matcher_type=MatcherType.POST, sort_them=True)
    if reverse_sort:
        subs.reverse()
    if max_subs:
        subs = subs[:max_subs]
    for next_chunk in chunks(subs, multi_size):
        next_sub = "+".join(next_chunk)
        log.logMessage(f"Getting top posts for {next_sub}")
        sub_obj = getSubreddit(next_sub)
        posts = convertAndPersistPosts(sub_obj.top(time_period, limit=None), False)
        if not job_identifier:
            job_identifier = "topPosts_" + time_period
        metric_stats.logGetPosts(job_identifier, next_chunk, len(posts))


def convertToDatetime(date):
    return datetime.combine(date, datetime.min.time())




def postsFromDb(tuples, subreddit, get_comments):
    post_list = []
    log.logMessage(f"Got {'comments' if get_comments else 'posts'} from db for [{subreddit}], len data: {len(tuples)}")
    for result_tuple in tuples:
        post = red.Comment.from_db(result_tuple) if get_comments else red.Post.from_db(result_tuple)
        post_list.append(post)
    return post_list


def sortSubreddits(subs, configs_to_message=None):
    """
    Sort subs based on
        number of posts in the subreddit and
        number of configs that use each sub
    @param subs:
    @param configs_to_message:
    @return:
    """
    sub_post_count_map = open_search.getNumberPostsForSubs()
    if not configs_to_message:
        sub_user_map = getNumberUsersForSubs()
    else:
        subs_lower = [c.subreddit.lower() for c in configs_to_message]
        sub_user_map = Counter(subs_lower)
    subs = sorted(subs, key=lambda x: sub_post_count_map.get(x.lower(), 20) / sub_user_map.get(x.lower(), 1))
    return subs


def sortSubredditsByPosts(subs):
    """
    Sort subs based on
        number of posts in the subreddit
    @param subs:
    @return:
    """
    sub_post_count_map = open_search.getNumberPostsForSubs()
    subs = sorted(subs, key=lambda x: sub_post_count_map.get(x.lower(), 20), reverse=True)
    return subs


def getRedditUsageMap():
    global reddit_usage_map
    if not reddit_usage_map:
        reddit_usage_map = {reader: None for reader in ptr.getAllRedditObjects()}
    return reddit_usage_map


def getOauthLastUsed(oauth):
    rum = getRedditUsageMap()
    return rum[oauth] or datetime.now() - timedelta(days=5)


def updateRedditUsageMap(next_oauth):
    rum = getRedditUsageMap()
    rum[next_oauth] = datetime.now()


def redditInfo(next_oauth, reddit_fullnames, is_retry=False):
    try:
        return list(next_oauth.info(reddit_fullnames))
    except (TooManyRequests, praw.exceptions.APIException) as e:
        return recoverFrom429(e, is_retry, redditInfo, next_oauth, reddit_fullnames, True)


def recoverFrom429(error, is_retry=False, function=None, *args):
    if "received 429" not in str(error).lower() and "ratelimit" not in str(error).lower():
        log.logMessage("Not a 429 error.. raising")
        raise error
    log.logMessage(f"Recover from 429: {error}")
    log.logDbException(type(error), handledRateLimit=True)
    log.logMessage(vars(error))
    reg = r"RATELIMIT.* Take a break for (\d+) minutes?"
    minute_match = re.search(reg, str(error))
    if minute_match:
        mins_to_wait = minute_match.group(1)
        sleep_time = (int(mins_to_wait) + 1) * 60
        log.logMessage("rate limit, waiting {0} seconds".format(str(sleep_time)))
        time.sleep(sleep_time)
    else:
        reg = r"RATELIMIT.* Take a break for (\d+) seconds?"
        second_match = re.search(reg, str(error))
        if second_match:
            secs_to_wait = second_match.group(1)
            sleep_time = int(secs_to_wait) * 2
            log.logMessage("rate limit, waiting {0} seconds".format(str(sleep_time)))
            time.sleep(sleep_time)
        else:
            log.logMessage(f"Sleeping 30. 429 error regex failed, {str(error)}")
            time.sleep(30)
    if function:
        if is_retry:
            log.logMessage(f"Already retried this function: {function}. Raising e")
            raise error
        return function(*args)


def convertIds(ids, comments):
    if len(ids) == 0:
        return []

    first = ids[0]
    if comments:
        if not first.startswith(REDDIT_COMMENT_PREFIX):
            ids = [REDDIT_COMMENT_PREFIX + i for i in ids]
    else:
        if not first.startswith(REDDIT_SUBMISSION_PREFIX):
            ids = [REDDIT_SUBMISSION_PREFIX + i for i in ids]

    return ids


def redditInfoEndpoint(fullnames, these_are_comments=False, chunk_size=500, convert_posts=True, skip_logging=False,
                       persist=True):
    """
    Calls the reddit /info/ endpoint for the given reddit ids (fullnames)
    of praw reddit objects
    :return:
    """
    if not skip_logging:
        log.logMessage(f"Getting reddit data for {len(fullnames)} {'comments' if these_are_comments else 'posts'}")
    if not fullnames:
        return []
    fullnames = convertIds(fullnames, these_are_comments)
    oauth_objs = sorted(ptr.getAllRedditObjects(), key=getOauthLastUsed)

    bar = None
    if not skip_logging:
        bar = progressbar.ProgressBar(maxval=len(fullnames),
                                      widgets=[progressbar.Bar('=', '<', '>'), ' ',
                                               progressbar.Counter(), ' ',
                                               progressbar.Percentage()])
        bar.start()

    i = 0
    begin = datetime.now()
    oauth_index = 0
    all_reddit_posts = []
    for next_fullnames in chunks(fullnames, chunk_size):
        next_oauth = oauth_objs[oauth_index % len(oauth_objs)]
        oauth_index += 1
        generator = redditInfo(next_oauth, next_fullnames)
        updateRedditUsageMap(next_oauth)
        if not skip_logging:
            print("")  # intentionally empty
        if convert_posts:
            reddit_posts = convertAndPersistPosts(
                generator, is_comment=these_are_comments, persist=persist
            )
        else:
            reddit_posts = [r for r in generator]

        i += len(reddit_posts)
        if not skip_logging:
            bar.update(i)
        all_reddit_posts.extend(reddit_posts)

    if not skip_logging:
        bar.finish()
        end = datetime.now()
        log.logMessage(f"\tTotal time: {end - begin}")
    return all_reddit_posts
