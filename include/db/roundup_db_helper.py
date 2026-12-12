"""

"""
import datetime

from util import Const
from util.Const import RoundupPostsTable
from util.logging.notify import notifyError
from db.roundup_cleanup_db_helper import ROUNDUP_LIFECYCLE_LOCK_KEY




def needsMoreInfo(post):
    if not post or post.is_comment or not post.url:
        return False
    url = post.url
    bc_match = "bandcamp.com" in url and "search_item_id" not in url
    yt_match = "youtube.com/clip" in url
    return bc_match or yt_match


def getEmailRoundup(configId, deliveryDate):
    selectRoundup = (f"SELECT {Const.RoundupTable.ID_COLUMN}, {Const.RoundupTable.COMPLETED_AT_COLUMN} "
                     f"FROM {Const.RoundupTable.TABLE_NAME} "
                     f"WHERE {Const.RoundupTable.DELIVERY_CONFIG_ID_COLUMN} = %s "
                     f"AND {Const.RoundupTable.DATE_COLUMN} = %s")
    return dbe.executeSqlFetchOne(selectRoundup, (configId, deliveryDate))


def markRoundupCompleted(roundupId):
    updateRoundup = (f"UPDATE {Const.RoundupTable.TABLE_NAME} "
                     f"SET {Const.RoundupTable.COMPLETED_AT_COLUMN} = CURRENT_TIMESTAMP "
                     f"WHERE {Const.RoundupTable.ID_COLUMN} = %s "
                     f"AND {Const.RoundupTable.COMPLETED_AT_COLUMN} IS NULL")
    dbe.executeSql(updateRoundup, (roundupId,))


def updateRoundupStatus(roundupId, status):
    if not roundupId:
        return
    update = (f"UPDATE {Const.RoundupTable.TABLE_NAME} "
              f"SET {Const.RoundupTable.STATUS_COLUMN} = %s "
              f"WHERE {Const.RoundupTable.ID_COLUMN} = %s")
    dbe.executeSql(update, (status.value, roundupId))


def updateRoundupStatusesWithCursor(cursor, roundupIds, status):
    statusValue = status.value if hasattr(status, "value") else str(status)
    cursor.execute(
        f"UPDATE {Const.RoundupTable.TABLE_NAME} "
        f"SET {Const.RoundupTable.STATUS_COLUMN} = %s::roundup_status "
        f"WHERE {Const.RoundupTable.ID_COLUMN} = ANY(%s) "
        f"AND {Const.RoundupTable.STATUS_COLUMN} IS NULL "
        f"RETURNING {Const.RoundupTable.ID_COLUMN}",
        (statusValue, list(roundupIds)),
    )
    return [row[0] for row in cursor.fetchall()]


def insertScheduledRoundupWithCursor(cursor, config, roundupDate=None):
    if roundupDate is None:
        roundupDate = datetime.date.today()
    cursor.execute(
        f"INSERT INTO {Const.RoundupTable.TABLE_NAME} "
        f"({Const.RoundupTable.DATE_COLUMN}, {Const.RoundupTable.USER_COLUMN}, "
        f"{Const.RoundupTable.SUBREDDIT_COLUMN}, {Const.RoundupTable.FREQUENCY_COLUMN}, "
        f"{Const.RoundupTable.CONFIG_ID_COLUMN}) "
        "VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT ON CONSTRAINT config_id_date DO UPDATE "
        f"SET {Const.RoundupTable.CONFIG_ID_COLUMN} = EXCLUDED.{Const.RoundupTable.CONFIG_ID_COLUMN} "
        f"RETURNING {Const.RoundupTable.ID_COLUMN}, (xmax = 0) AS inserted",
        (roundupDate, config.username, config.subreddit.lower(),
         config.frequency.value, config.config_id),
    )
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("Scheduled roundup insert did not return an ID")
    return row[0], bool(row[1]) if len(row) > 1 else True


def persistRoundupPostAssociationsWithCursor(cursor, matchingPosts, roundupId):
    cursor.execute(f"SELECT pg_advisory_xact_lock_shared({ROUNDUP_LIFECYCLE_LOCK_KEY})")
    for matcher, posts in matchingPosts.items():
        for post in posts:
            cursor.execute(
                f"INSERT INTO {RoundupPostsTable.TABLE_NAME} "
                f"({RoundupPostsTable.ROUNDUP_ID_COLUMN}, {RoundupPostsTable.POST_ID_COLUMN}, "
                f"{RoundupPostsTable.COMMENT_ID_COLUMN}, {RoundupPostsTable.MATCHER_ID_COLUMN}, "
                f"{RoundupPostsTable.NEED_INFO_COLUMN}) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT ON CONSTRAINT "
                "roundup_posts_roundup_id_post_id_comment_id_matcher_id_key DO NOTHING",
                (roundupId, post.getPostId(), post.getCommentId(), matcher.matcher_id,
                 needsMoreInfo(post)),
            )


def persistRoundupPosts(matching_posts_dict, config, roundup_id=None, deliveryDate=None):
    """
    Persist a roundup and it's matching posts
    :param matching_posts_dict: dict with Matcher objects as keys and their respective matching posts as values
    :param config: the user's Config object
    :param roundup_id: This is given if we already persisted this roundup and we just want to add to it
    """
    matchers = [m for m in matching_posts_dict.keys()]
    isEmailRoundup = deliveryDate is not None and config.delivery_method == Const.DeliveryMethod.EMAIL
    if isEmailRoundup:
        existingRoundup = getEmailRoundup(config.config_id, deliveryDate)
        if existingRoundup:
            roundup_id = existingRoundup[0]
            if existingRoundup[1] is not None:
                return roundup_id

    if not roundup_id:

        if not config.config_id:
            notifyError("null config id persistRoundupPosts", config.username)
        roundupColumns = [Const.RoundupTable.DATE_COLUMN,
                          Const.RoundupTable.USER_COLUMN,
                          Const.RoundupTable.SUBREDDIT_COLUMN,
                          Const.RoundupTable.FREQUENCY_COLUMN,
                          Const.RoundupTable.CONFIG_ID_COLUMN]
        roundupDate = datetime.date.today()
        ir_data = (roundupDate, config.username, config.subreddit.lower(),
                   config.frequency.value, config.config_id)
        if isEmailRoundup:
            roundupColumns.append(Const.RoundupTable.DELIVERY_CONFIG_ID_COLUMN)
            roundupDate = deliveryDate
            ir_data = (roundupDate, config.username, config.subreddit.lower(),
                       config.frequency.value, config.config_id, config.config_id)
        insert_roundup = dbe.getInsertStatement(Const.RoundupTable.TABLE_NAME, roundupColumns, "id")
        if isEmailRoundup:
            insert_roundup = insert_roundup.replace(" RETURNING id",
                                                    " ON CONFLICT DO NOTHING RETURNING id")

        insertedRoundup = dbe.executeSqlFetchOne(insert_roundup, ir_data)
        if insertedRoundup:
            roundup_id = insertedRoundup[0]
        elif isEmailRoundup:
            concurrentRoundup = getEmailRoundup(config.config_id, deliveryDate)
            roundup_id = concurrentRoundup[0] if concurrentRoundup else None
        if not roundup_id:
            raise Exception("Something went wrong")

    irp_data = ()
    if not matchers:
        return roundup_id
    for m in matchers:
        matched_posts = matching_posts_dict[m]
        for post in matched_posts:
            need_more_info = needsMoreInfo(post)
            irp_data += (roundup_id, post.getPostId(), post.getCommentId(), m.matcher_id, need_more_info),

    args_str = ','.join(dbe.doMogrify("(%s,%s,%s,%s,%s)", x) for x in irp_data)
    roundupPostColumns = (f"{RoundupPostsTable.ROUNDUP_ID_COLUMN}, {RoundupPostsTable.POST_ID_COLUMN}, "
                          f"{RoundupPostsTable.COMMENT_ID_COLUMN}, {RoundupPostsTable.MATCHER_ID_COLUMN}, "
                          f"{RoundupPostsTable.NEED_INFO_COLUMN}")
    if isEmailRoundup:
        insert_rp = (f"WITH cleanup_lock AS (SELECT pg_advisory_xact_lock_shared("
                     f"{ROUNDUP_LIFECYCLE_LOCK_KEY}) AS held), "
                     f"open_roundup AS (SELECT {Const.RoundupTable.ID_COLUMN} "
                     f"FROM {Const.RoundupTable.TABLE_NAME} "
                     f"WHERE {Const.RoundupTable.ID_COLUMN} = {roundup_id} "
                     f"AND {Const.RoundupTable.COMPLETED_AT_COLUMN} IS NULL FOR UPDATE) "
                     f"INSERT INTO {RoundupPostsTable.TABLE_NAME} ({roundupPostColumns}) "
                     f"SELECT pending.* FROM (VALUES {args_str}) AS pending ({roundupPostColumns}) "
                     f"JOIN open_roundup ON open_roundup.{Const.RoundupTable.ID_COLUMN} = "
                     f"pending.{RoundupPostsTable.ROUNDUP_ID_COLUMN} "
                     f"CROSS JOIN cleanup_lock "
                     f"ON CONFLICT ON CONSTRAINT "
                     f"roundup_posts_roundup_id_post_id_comment_id_matcher_id_key DO NOTHING")
    else:
        insert_rp = (f"WITH cleanup_lock AS (SELECT pg_advisory_xact_lock_shared("
                     f"{ROUNDUP_LIFECYCLE_LOCK_KEY}) AS held) "
                     f"INSERT INTO {RoundupPostsTable.TABLE_NAME} ({roundupPostColumns}) "
                     f"SELECT pending.* FROM (VALUES {args_str}) AS pending ({roundupPostColumns}) "
                     f"CROSS JOIN cleanup_lock "
                     f"ON CONFLICT ON CONSTRAINT "
                     f"roundup_posts_roundup_id_post_id_comment_id_matcher_id_key DO NOTHING")
    dbe.executeSql(insert_rp, data=None)
    return roundup_id


class _LazyDbExecute:
    def __getattr__(self, name):
        from db import db_execute
        return getattr(db_execute, name)


dbe = _LazyDbExecute()
