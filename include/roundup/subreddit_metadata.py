from db import db_execute as dbe


def getAllMusicSubreddits():
    select = "SELECT * FROM music_subs"
    result = dbe.executeSqlFetchAll(select, None, dbe.getSummarybotCursor())
    return [r[0] for r in result]


def isSubredditAMusicOne(subreddit):
    return subreddit.lower() in [sub.lower() for sub in getAllMusicSubreddits()]
