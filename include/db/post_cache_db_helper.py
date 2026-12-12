from db import db_execute

sub_user_count_cache = None


def getNumberUsersForSubs():
    global sub_user_count_cache
    if sub_user_count_cache is not None:
        return dict(sub_user_count_cache)

    select_users = "SELECT UPPER(subreddit) as sub, count(UPPER(subreddit)) as c " \
                   "from config " \
                   "group by sub " \
                   "order by c desc"
    result = db_execute.executeSqlFetchAll(select_users, None)
    sub_user_count_cache = {sub.lower(): count for sub, count in result}
    return dict(sub_user_count_cache)


def clearNumberUsersForSubsCache():
    global sub_user_count_cache
    sub_user_count_cache = None
