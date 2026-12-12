from db import open_search as os
from util.Const import OS_COMMENTS_INDEX, OS_POSTS_INDEX

reddit_usage_map = None


def getPostsFromDb(subreddit, days, get_comments):
    return os.getOsPostsByDay(subreddit, days, OS_COMMENTS_INDEX if get_comments else OS_POSTS_INDEX)


def getPostsSinceTimestamp(subreddit, timestamp, get_comments):
    return os.getPostsSinceTimeStamp(subreddit, timestamp, OS_COMMENTS_INDEX if get_comments else OS_POSTS_INDEX)


def getPostsById(ids, is_comments):
    return os.getPostsById(ids, OS_COMMENTS_INDEX if is_comments else OS_POSTS_INDEX)


def getMostRecentPostForSub(sub, is_comments):
    return os.getMostRecentPostForSub(sub, OS_COMMENTS_INDEX if is_comments else OS_POSTS_INDEX)
