import logging

import psycopg2

from config_util import category_util
from db import category_db_helper
from db import db_execute as dbe
from db import user_config_db_helper
from model import config_models
from reddit import post_to_reddit as ptr
from util import Const
from util.config_exception import ConfigException
from util.logging.log import logMessage
from util.logging.notify import notifyError


def getMatchersAndCategoriesForSubreddit(subreddit, user, config_id=None):
    """
    Build all matcher objects that belong to the given subreddit
    Also build all category objects that belong to each matcher
    Ignore matchers without categories
    By default this returns data for all users - unless a user is given.
    :return: a list of Matcher objects, sorted by priority ascending
    """
    if not config_id:
        select_for_user = f"SELECT DISTINCT id " \
                          f"FROM {Const.CONFIG_TABLE} " \
                          f"WHERE LOWER({Const.ConfigTable.USERNAME_COLUMN}) = LOWER(%s) " \
                          f"AND LOWER({Const.ConfigTable.SUBREDDIT_COLUMN}) = LOWER(%s)"
        data = user, subreddit
        config_ids = dbe.executeSqlFetchOne(select_for_user, data)

        if config_ids is None:
            notifyError("config not found",
                       f"matcher_db_helper line 29. user: {user}, subreddit: {subreddit}")
            return None
        config_id = config_ids[0]

    categories = category_db_helper.getSingularCategoryObjectsForConfigId(config_id)

    logMessage(f"Getting all matchers for config id: {config_id}, {(subreddit, user)} from db, and creating Matcher "
               f"objects", logging.DEBUG)
    select_from_matcher = f"SELECT id, {Const.MatcherTable.CATEGORY_ID_COLUMN}, " \
                          f"{Const.MatcherTable.MIN_UPVOTES_COLUMN}, {Const.MatcherTable.CONFIG_ID_COLUMN}, " \
                          f"{Const.MatcherTable.CATEGORY_COMBO_COLUMN}, {Const.MatcherTable.PRIORITY_COLUMN}, " \
                          f"{Const.MatcherTable.NICKNAME_COLUMN}, {Const.MatcherTable.SORT_COLUMN}, " \
                          f"{Const.MatcherTable.LIMIT_COLUMN}, {Const.MatcherTable.TYPE_COLUMN}, " \
                          f"{Const.MatcherTable.DISPLAY_FLAIR_COLUMN} " \
                          f"FROM {Const.MATCHER_TABLE} " \
                          f"WHERE {Const.MatcherTable.CONFIG_ID_COLUMN} = %s " \
                          f"ORDER BY {Const.MatcherTable.PRIORITY_COLUMN}"
    data = config_id,
    matcher_tuples = dbe.executeSqlFetchAll(select_from_matcher, data)
    matcher_objs = makeMatchersFromDb(matcher_tuples, categories)

    logMessage(f"\tmatcher ids: {[m.matcher_id for m in matcher_objs]}", logging.DEBUG)
    return matcher_objs, categories


def getUsernameForMatcher(m_id):
    select_from_matcher = f"SELECT {Const.MatcherTable.CONFIG_ID_COLUMN} " \
                          f"FROM {Const.MATCHER_TABLE} " \
                          f"WHERE id = %s"
    data = m_id,
    config_id = dbe.executeSqlFetchOne(select_from_matcher, data)
    if config_id is None:
        return None
    return user_config_db_helper.getUsernameForConfigId(config_id[0])


def makeMatchersFromDb(matcher_tuples, categories):
    """
    Make all matcher objects given the list of matcher tuples from the db
    :param matcher_tuples: matcher tuples
    :param categories: all singular category objects for this user
    :param username:
    :return: all matcher objects. They contain a reference to their Category objects
    """
    obj_lst = []

    for m in matcher_tuples:
        m_id = m[0]
        category_id = m[1]
        min_upvotes = m[2]
        config_id = m[3]
        category_combo = m[4]
        priority = m[5]
        nickname = m[6]
        sort = m[7]
        limit = m[8]
        matcher_type = m[9]
        display_flair = m[10]

        if category_id == Const.COMBO_CATEGORY_CATEGORY_ID_VALUE:
            category_for_this_matcher = category_util. \
                create_combo_category(category_str=category_combo, single_categories=categories, config_id=None)

            if category_for_this_matcher is None:
                raise ConfigException("Error parsing combo category",
                                      offending_json=category_combo)
        elif category_id == Const.TYPE_ALL_CATEGORY_ID_VALUE:
            category_for_this_matcher = None
        else:
            find_category = [c for c in categories if c.id == category_id]
            category_for_this_matcher = find_category[0]

        if category_for_this_matcher is not None:
            c_str = category_for_this_matcher.name
        else:
            c_str = "{0} upvotes".format(min_upvotes)

        this_matcher = config_models.Matcher(category=category_for_this_matcher, minimum_upvotes=min_upvotes,
                                             matcher_id=m_id, category_str=c_str, nickname=nickname,
                                             config_id=config_id, priority=priority, sort=sort, limit=limit,
                                             matcher_type=matcher_type, display_flair=display_flair)
        obj_lst.append(this_matcher)
    return obj_lst


def commentMatcherExists(sub):
    """
    Determines if there is a comment matcher in the db for the given subreddit
    :param sub:
    :return:
    """
    select = "SELECT * FROM matcher, config where matcher.config_id = config.id " \
             "AND config.subreddit ilike %s " \
             "AND matcher.matcher_type = 'comment'"
    data = str(sub).lower(),
    result = dbe.executeSqlFetchOne(select, data)
    return True if result else None


def persistMatchersFromJson(matchers, config_id, single_categories):
    """
    Creates all matchers from the given json list
    Inserts rows into matcher
    :param single_categories: all the single categories this user has
    :param matchers: json list of matchers
    :param config_id: the id of the user_subreddit_config in the database
    :return:
    """
    matcher_obj_lst = []
    priority = 1
    for matcher_json in matchers:
        matcher = config_models.Matcher.from_json(matcher_json, config_id)
        if not matcher.priority:
            matcher.priority = priority
        else:
            priority = matcher.priority
        matcher_obj_lst.append(matcher)

        if matcher.category is not None:
            if category_util.is_singular_category(matcher.category):
                category_id = category_db_helper.getCategoryIdIfExists(matcher.category, config_id)

                if category_id is None:
                    raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_MATCHER,
                                          reason="Matcher references a category that was not found",
                                          offending_json=matcher_json)

                insert_matcher_sql = dbe.INSERT_NINE_VALS_RETURNING.format(Const.MATCHER_TABLE,
                                                                           Const.MatcherTable.CATEGORY_ID_COLUMN,
                                                                           Const.MatcherTable.MIN_UPVOTES_COLUMN,
                                                                           Const.MatcherTable.CONFIG_ID_COLUMN,
                                                                           Const.MatcherTable.PRIORITY_COLUMN,
                                                                           Const.MatcherTable.NICKNAME_COLUMN,
                                                                           Const.MatcherTable.SORT_COLUMN,
                                                                           Const.MatcherTable.LIMIT_COLUMN,
                                                                           Const.MatcherTable.TYPE_COLUMN,
                                                                           Const.MatcherTable.DISPLAY_FLAIR_COLUMN,
                                                                           "id")
                matcher_data = (category_id, matcher.minimum_upvotes, config_id, priority, matcher.nickname,
                                matcher.sort.val, matcher.limit, matcher.matcher_type, matcher.display_flair)
                logMessage("Saving matcher to db category id: [{0}] upvotes: [{1}] config: [{2}] nickname: [{3}]"
                           .format(category_id, matcher.minimum_upvotes, config_id, matcher.nickname))
            else:
                matcher.combo_category = category_util.create_combo_category(matcher.category, single_categories,
                                                                             config_id=config_id)

                insert_matcher_sql = dbe.INSERT_TEN_VALS_RETURNING.format(Const.MATCHER_TABLE,
                                                                          Const.MatcherTable.CATEGORY_ID_COLUMN,
                                                                          Const.MatcherTable.CATEGORY_COMBO_COLUMN,
                                                                          Const.MatcherTable.MIN_UPVOTES_COLUMN,
                                                                          Const.MatcherTable.CONFIG_ID_COLUMN,
                                                                          Const.MatcherTable.PRIORITY_COLUMN,
                                                                          Const.MatcherTable.NICKNAME_COLUMN,
                                                                          Const.MatcherTable.SORT_COLUMN,
                                                                          Const.MatcherTable.LIMIT_COLUMN,
                                                                          Const.MatcherTable.TYPE_COLUMN,
                                                                          Const.MatcherTable.DISPLAY_FLAIR_COLUMN,
                                                                          "id")
                matcher_data = (Const.COMBO_CATEGORY_CATEGORY_ID_VALUE, matcher.category, matcher.minimum_upvotes,
                                config_id, priority, matcher.nickname, matcher.sort.val, matcher.limit,
                                matcher.matcher_type, matcher.display_flair)
                logMessage("Saving combo matcher to db. Combo string: [{0}] upvotes: {1} config: {2} nickname: {3}"
                           .format(matcher.category, matcher.minimum_upvotes, config_id, matcher.nickname))

        else:
            insert_matcher_sql = dbe.INSERT_NINE_VALS_RETURNING.format(Const.MATCHER_TABLE,
                                                                       Const.MatcherTable.CATEGORY_ID_COLUMN,
                                                                       Const.MatcherTable.MIN_UPVOTES_COLUMN,
                                                                       Const.MatcherTable.CONFIG_ID_COLUMN,
                                                                       Const.MatcherTable.PRIORITY_COLUMN,
                                                                       Const.MatcherTable.NICKNAME_COLUMN,
                                                                       Const.MatcherTable.SORT_COLUMN,
                                                                       Const.MatcherTable.LIMIT_COLUMN,
                                                                       Const.MatcherTable.TYPE_COLUMN,
                                                                       Const.MatcherTable.DISPLAY_FLAIR_COLUMN,
                                                                       "id")
            matcher_data = (Const.TYPE_ALL_CATEGORY_ID_VALUE, matcher.minimum_upvotes, config_id, priority,
                            matcher.nickname, matcher.sort.val, matcher.limit, matcher.matcher_type,
                            matcher.display_flair)
            logMessage("Saving type ALL matcher to db. upvotes: [{0}] nickname: [{1}]"
                       .format(matcher.minimum_upvotes, matcher.nickname))
        try:
            matcher_id = dbe.executeSqlFetchOne(insert_matcher_sql, matcher_data)
            matcher.matcher_id = matcher_id[0]
        except psycopg2.DataError as e:
            dbe.restart_db_connection()
            raise e
        except psycopg2.ProgrammingError as e:
            dbe.restart_db_connection()
        priority += 1
    return matcher_obj_lst


def updateMatcher(matcher_json, config_id, single_categories):
    matcher = config_models.Matcher.from_json(matcher_json, config_id)

    if matcher.category is not None:
        if category_util.is_singular_category(matcher.category):
            category_id = category_db_helper.getCategoryIdIfExists(matcher.category, config_id)

            if category_id is None:
                raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_MATCHER,
                                      reason="Matcher references a category that was not found",
                                      offending_json=matcher_json)
            update_sql = f"UPDATE {Const.MATCHER_TABLE} " \
                         f"SET {Const.MatcherTable.CATEGORY_ID_COLUMN} = %s, " \
                         f"{Const.MatcherTable.MIN_UPVOTES_COLUMN} = %s, " \
                         f"{Const.MatcherTable.CONFIG_ID_COLUMN} = %s, " \
                         f"{Const.MatcherTable.PRIORITY_COLUMN} = %s, " \
                         f"{Const.MatcherTable.NICKNAME_COLUMN} = %s, " \
                         f"{Const.MatcherTable.SORT_COLUMN} = %s, " \
                         f"{Const.MatcherTable.LIMIT_COLUMN} = %s, " \
                         f"{Const.MatcherTable.TYPE_COLUMN} = %s, " \
                         f"{Const.MatcherTable.DISPLAY_FLAIR_COLUMN} = %s " \
                         f"WHERE id = %s"
            matcher_data = (category_id, matcher.minimum_upvotes, config_id, matcher.priority, matcher.nickname,
                            matcher.sort.val, matcher.limit, matcher.matcher_type, matcher.display_flair,
                            matcher.matcher_id)
            logMessage(f"Updating matcher to db category id: [{category_id}] upvotes: [{matcher.minimum_upvotes}] "
                       f"config: [{config_id}] nickname: [{matcher.nickname}]")
        else:
            matcher.combo_category = category_util.create_combo_category(matcher.category, single_categories,
                                                                         config_id=config_id)

            update_sql = f"UPDATE {Const.MATCHER_TABLE} " \
                         f"SET {Const.MatcherTable.CATEGORY_ID_COLUMN} = %s, " \
                         f"{Const.MatcherTable.CATEGORY_COMBO_COLUMN} = %s, " \
                         f"{Const.MatcherTable.MIN_UPVOTES_COLUMN} = %s, " \
                         f"{Const.MatcherTable.CONFIG_ID_COLUMN} = %s, " \
                         f"{Const.MatcherTable.PRIORITY_COLUMN} = %s, " \
                         f"{Const.MatcherTable.NICKNAME_COLUMN} = %s, " \
                         f"{Const.MatcherTable.SORT_COLUMN} = %s, " \
                         f"{Const.MatcherTable.LIMIT_COLUMN} = %s, " \
                         f"{Const.MatcherTable.TYPE_COLUMN} = %s, " \
                         f"{Const.MatcherTable.DISPLAY_FLAIR_COLUMN} = %s " \
                         f"WHERE id = %s"
            matcher_data = (Const.COMBO_CATEGORY_CATEGORY_ID_VALUE, matcher.category, matcher.minimum_upvotes,
                            config_id, matcher.priority, matcher.nickname, matcher.sort.val, matcher.limit,
                            matcher.matcher_type, matcher.display_flair, matcher.matcher_id)
            logMessage(f"Updating combo matcher to db. id: [{matcher.matcher_id}] Combo string: [{matcher.category}] "
                       f"upvotes: {matcher.minimum_upvotes} config: {config_id} nickname: {matcher.nickname}")

    else:
        update_sql = f"UPDATE {Const.MATCHER_TABLE} " \
                     f"SET {Const.MatcherTable.CATEGORY_ID_COLUMN} = %s, " \
                     f"{Const.MatcherTable.MIN_UPVOTES_COLUMN} = %s, " \
                     f"{Const.MatcherTable.CONFIG_ID_COLUMN} = %s, " \
                     f"{Const.MatcherTable.PRIORITY_COLUMN} = %s, " \
                     f"{Const.MatcherTable.NICKNAME_COLUMN} = %s, " \
                     f"{Const.MatcherTable.SORT_COLUMN} = %s, " \
                     f"{Const.MatcherTable.LIMIT_COLUMN} = %s, " \
                     f"{Const.MatcherTable.TYPE_COLUMN} = %s, " \
                     f"{Const.MatcherTable.DISPLAY_FLAIR_COLUMN} = %s " \
                     f"WHERE id = %s"
        matcher_data = (Const.TYPE_ALL_CATEGORY_ID_VALUE, matcher.minimum_upvotes, config_id, matcher.priority,
                        matcher.nickname, matcher.sort.val, matcher.limit, matcher.matcher_type,
                        matcher.display_flair, matcher.matcher_id)
        logMessage(f"Updating type ALL matcher to db. id: [{matcher.matcher_id}] "
                   f"upvotes: [{matcher.minimum_upvotes}] nickname: [{matcher.nickname}]")
    dbe.executeSql(update_sql, matcher_data)
    return matcher
