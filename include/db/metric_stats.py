from datetime import datetime


def logMessage(message):
    try:
        from util.logging import log
        log.logMessage(message)
    except Exception:
        print(message)


def logGetPosts(job_id, subs, num_posts):
    data = {"type": job_id, "count": num_posts}
    today = datetime.now()
    if len(subs) > 1:
        data["request_id"] = str(hash(", ".join(subs) + str(today)))
        data["multi"] = subs
    stats = []
    for nextSub in subs:
        stats.append({
            "date": today,
            "stat_category": "sub_requests",
            "value": dict(data),
            "identifier": nextSub
        })
    try:
        from db.open_search import saveJsonStatsDocuments
        saveJsonStatsDocuments(stats)
    except Exception as e:
        logMessage("Error logging get posts stats for {0}: {1}".format(", ".join(subs), str(e)))
        raise


def getStatsForCategory(cat, identifier=None, date=None, session=None):
    from sqlalchemy.exc import NoResultFound
    from db.alchemy.alchemy_engine import getAlchemySession
    from db.alchemy.int_stats_model import IntStats

    sess = session if session else getAlchemySession()
    statement = sess.query(IntStats).filter_by(stat_category=cat)
    if identifier:
        statement = statement.filter_by(identifier=identifier)
    if date:
        statement = statement.filter_by(date=date)

    try:
        return statement.one()
    except NoResultFound as e:
        return None


def logRedditApiStats(post_lst, comments):
    from db.alchemy.alchemy_engine import getAlchemySession
    from db.alchemy.int_stats_model import StatCategoryEnum, IntStats

    submap = {}
    for p in post_lst:
        if p.subreddit in submap:
            submap[p.subreddit] += 1
        else:
            submap[p.subreddit] = 1

    for (subreddit, count) in submap.items():
        cat = StatCategoryEnum.post_requests if not comments else StatCategoryEnum.comment_requests
        stats = IntStats(datetime.now(), cat, count, subreddit)
        try:
            getAlchemySession().merge(stats)
            getAlchemySession().commit()
        except Exception as e:
            logMessage("Error logging reddit API stats for {0}: {1}".format(subreddit, str(e)))
            try:
                getAlchemySession().rollback()
            except Exception:
                pass
        logMessage(f"{subreddit}: {count} {cat.value}")
