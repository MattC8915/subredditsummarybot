import datetime
import logging

from psycopg2._psycopg import IntegrityError, ProgrammingError

from config_util import config_util
from db import db_execute as dbe
from db import matcher_db_helper as mdbh
from db import premade_config_db_helper as pcdb
from db.alchemy.alchemy_engine import getAlchemySession
from db.alchemy.int_stats_model import RRUserIdConfig
from model import config_models
from util.Const import RRUserIdUserConfigTable, SELECT_FIELDS_FOR_USER_CONFIG, ConfigTable, FIND_PREMADE_IGNORECASE, \
    FIND_REDDIT_ROUNDUP_USERNAME_IGNORECASE, RoundupTable, CONFIG_TABLE, CategoryTable, CATEGORY_TABLE, \
    RR_USER_CONFIG_TABLE, ModeratorConfigTable, MODERATOR_CONFIG_TABLE, PREMADE_USERNAME, EmailAccounts, \
    EMAIL_ACCOUNTS_TABLE, DeliveryMethod, RedditAccounts, REDDIT_ACCOUNTS_TABLE, JSON_MATCHERS, JSON_CATEGORIES, \
    MailFrequency, DayToPost
from util.misc_util import remove_tuples, listToTuple
from util.logging.log import logMessage, logException
from util import Const


def updateConfigData(sub_json, username, config_id):
    sub = config_models.UserConfig.from_json(sub_json, username)
    logMessage(f"UPDATING config for user [{username}] and sub [{sub.subreddit}]", logging.INFO)
    update = f"UPDATE {CONFIG_TABLE} " \
             f"SET {ConfigTable.DAY_TO_POST_COLUMN} = %s, " \
             f"{ConfigTable.USERNAME_COLUMN} = %s, " \
             f"{ConfigTable.MAIL_FREQUENCY_COLUMN} = %s, " \
             f"{ConfigTable.MAIL_TIME_COLUMN} = %s " \
             f"WHERE id = %s"
    mail_time = sub.mail_time if isinstance(sub.mail_time, int) else sub.mail_time.getInt()
    data = (sub.day_to_post.value, username, sub.frequency.value, mail_time, config_id)
    dbe.executeSql(update, data)


def persistConfigData(sub_json, username):
    """
    Creates a UserConfig row for the given subreddit json object
    :param username:
    :param sub_json:
    :return: the id of the new config
    """
    sub = config_models.UserConfig.from_json(sub_json, username)
    logMessage(f"Persisting config for user [{username}] and sub [{sub.subreddit}]", logging.INFO)
    insert_config = dbe.getInsertStatement(CONFIG_TABLE,
                                           [ConfigTable.SUBREDDIT_COLUMN,
                                            ConfigTable.DAY_TO_POST_COLUMN,
                                            ConfigTable.USERNAME_COLUMN,
                                            ConfigTable.MAIL_FREQUENCY_COLUMN,
                                            ConfigTable.MAIL_TIME_COLUMN,
                                            ConfigTable.LAST_UPDATED_COLUMN],
                                           returning="id")

    mail_time = sub.mail_time if isinstance(sub.mail_time, int) else sub.mail_time.getInt()
    data = (sub.subreddit, sub.day_to_post.value, username, sub.frequency.value,
            mail_time, datetime.datetime.now())
    config_id = dbe.executeSqlFetchOne(insert_config, data)

    if config_id is not None:
        return config_id[0]
    return None


def getAllConfigsIdsThatAreUsed():
    """
    Returns all configs ids that are referenced by a UserConfig ModeratorConfig or Premade
    :return:
    """
    select_config_id = f"SELECT id " \
                       f"FROM {CONFIG_TABLE}"
    all_user_configs = dbe.executeSqlFetchAll(select_config_id, None)
    all_user_configs = set(remove_tuples(all_user_configs))

    select_mod_config = f"SELECT {ModeratorConfigTable.CONFIG_ID_COLUMN} " \
                        f"FROM {MODERATOR_CONFIG_TABLE}"
    all_mod_configs = dbe.executeSqlFetchAll(select_mod_config, None)
    all_mod_configs = set(remove_tuples(all_mod_configs))

    premade_configs = set(pcdb.getAllPremadeConfigIds())

    return premade_configs.union(all_mod_configs).union(all_user_configs)


def deleteUnusedConfigs():
    """
    Deletes anything in the config table that is not referenced by either UserConfig, ModeratorConfig or Premade
    :return:
    """
    used_ids = getAllConfigsIdsThatAreUsed()
    if len(used_ids) > 0:
        delete_config_ids = f"DELETE FROM {CONFIG_TABLE} " \
                            f"WHERE id NOT IN %s"
        data = listToTuple(used_ids),
        dbe.executeSql(delete_config_ids, data)


def deleteConfigsById(config_ids):
    if not config_ids:
        return
    if isinstance(config_ids, list):
        config_ids = tuple(config_ids)
    elif isinstance(config_ids, int):
        config_ids = config_ids,
    delete_cascade = f"DELETE FROM {CONFIG_TABLE} " \
                     f"WHERE id in %s"
    data = config_ids,
    dbe.executeSql(delete_cascade, data)


def getSubredditNameFromUserConfigId(config_id):
    """
    Get the config's subreddit
    :param config_id:
    :return:
    """
    select_username = f"SELECT {ConfigTable.SUBREDDIT_COLUMN} " \
                      f"FROM {CONFIG_TABLE} " \
                      "WHERE id = %s "
    data = config_id,
    sub = dbe.executeSqlFetchOne(select_username, data)
    if sub is not None:
        sub = sub[0]
    logMessage("Getting sub for config id: {0} .. subreddit: {1}".format(config_id, sub), logging.DEBUG)
    return sub


def getUsernameForConfigId(config_id):
    select_premade_name = f"SELECT {ModeratorConfigTable.SUBREDDIT_COLUMN} " \
                          f"FROM {MODERATOR_CONFIG_TABLE} " \
                          f"WHERE {ModeratorConfigTable.CONFIG_ID_COLUMN} = %s"
    data = config_id,
    premade_name = dbe.executeSqlFetchOne(select_premade_name, data)
    if premade_name is not None:
        premade_name = premade_name[0]
        username = PREMADE_USERNAME.format(premade_name)
    else:
        select_userconfig_name = f"SELECT {ConfigTable.USERNAME_COLUMN} " \
                                 f"FROM {CONFIG_TABLE} " \
                                 f"WHERE id = %s"
        username = dbe.executeSqlFetchOne(select_userconfig_name, data)
        if username is None:
            logMessage("Couldn't find username for config id: [{0}]".format(config_id), logging.ERROR)
            return None
        username = username[0]
    return username


def getDeliveryAccountUsernamesForRRUserId(rr_user_id):
    data = rr_user_id,
    get_delivery = "SELECT delivery from rruser WHERE id = %s"
    res = dbe.executeSqlFetchOne(get_delivery, data)
    delivery = DeliveryMethod.REDDIT if res is None else DeliveryMethod(res[0])
    if delivery == DeliveryMethod.EMAIL:
        select_email = f"SELECT {EmailAccounts.USERNAME_COLUMN} " \
                       f"FROM {EMAIL_ACCOUNTS_TABLE} " \
                       f"WHERE {EmailAccounts.USER_ID_COLUMN} = %s"
        final_result = dbe.executeSqlFetchAll(select_email, data)
        if final_result:
            final_result[0] += DeliveryMethod.EMAIL,
    else:
        select_reddit = f"SELECT {RedditAccounts.USERNAME_COLUMN} " \
                        f"FROM {REDDIT_ACCOUNTS_TABLE} " \
                        f"WHERE {RedditAccounts.USER_ID_COLUMN} = %s"
        final_result = dbe.executeSqlFetchAll(select_reddit, data)
        if final_result:
            final_result[0] += DeliveryMethod.REDDIT,
    return final_result[0]


def getUserConfigUsernamesForRRUserId(rr_user_id):
    select = f"SELECT distinct {ConfigTable.USERNAME_COLUMN} " \
             f"FROM {CONFIG_TABLE} c, {RR_USER_CONFIG_TABLE} rrid_config " \
             f"WHERE c.id = rrid_config.{RRUserIdUserConfigTable.CONFIG_ID_COLUMN} " \
             f"AND rrid_config.{RRUserIdUserConfigTable.RR_USER_ID_COLUMN} = %s"
    try:
        data = rr_user_id,
        result = dbe.executeSqlFetchAll(select, data)
        x = tuple([r[0] for r in result])
        return x
    except ProgrammingError as e:
        if "no results to fetch" in str(e):
            return []
        raise e


def getJsonForUser(username, subs=None, include_config_id=False):
    """
    Return the reconstructed json configuration for this user
    :param include_config_id:
    :param subs: the list of subs to create json for. Defaults to all
    :param username:
    :return:
    """
    logMessage("Constructing json for user id: {0}. subs: {1}".format(username, subs), logging.DEBUG)
    sub_configs = getConfigsForUser(username, subs)
    return getJsonForConfigs(sub_configs, include_config_id)


def getJsonForConfigs(sub_configs, include_config_id):
    if not type(sub_configs) is list:
        sub_configs = [sub_configs]
    config_json_lst = []
    for config in sub_configs:
        config_json = config.to_json()

        matchers, categories = mdbh.getMatchersAndCategoriesForSubreddit(config.subreddit, user=None,
                                                                         config_id=config.config_id)
        if include_config_id:
            config_json["id"] = config.config_id

        config_json[JSON_MATCHERS] = [m.to_json() for m in matchers]
        config_json[JSON_CATEGORIES] = [c.to_json() for c in categories]
        config_json_lst.append(config_json)

    return config_json_lst


def getJsonForConfigId(config_id):
    select = SELECT_FIELDS_FOR_USER_CONFIG + " WHERE c.id = %s"
    data = config_id,
    result = dbe.executeSqlFetchOne(select, data)
    config_obj = config_models.UserConfig.from_db(result)
    return getJsonForConfigs(config_obj, include_config_id=False)[0]


def getAllUserConfigs(mail_time, frequency: MailFrequency = None, day_to_post: DayToPost = None,
                      deliveryDate=None):
    """
    Get all user configs that want mail at this time
    :param day_to_post:
    :param mail_time:
    :param frequency: MailFrequency
    :return:
    """
    if day_to_post and not frequency:
        frequency = day_to_post.getFrequency()
    config_lst = []
    config_id_set = set()

    select = (SELECT_FIELDS_FOR_USER_CONFIG
              + f"WHERE c.{ConfigTable.MAIL_FREQUENCY_COLUMN} = %s "
                f"AND c.{ConfigTable.MAIL_TIME_COLUMN} <= %s "
                f"AND c.{ConfigTable.USERNAME_COLUMN} not ilike %s "
                f"AND c.{ConfigTable.USERNAME_COLUMN} not ilike %s "
                f"AND c.{ConfigTable.ENABLED_COLUMN} = true")
    data = frequency.value, mail_time, FIND_PREMADE_IGNORECASE, FIND_REDDIT_ROUNDUP_USERNAME_IGNORECASE
    if day_to_post is not None:
        select += f" AND {ConfigTable.DAY_TO_POST_COLUMN} = %s"
        data += day_to_post,
        
    sel2 = (f"SELECT {RoundupTable.CONFIG_ID_COLUMN} "
            f"FROM {RoundupTable.TABLE_NAME} "
            f"WHERE {RoundupTable.DATE_COLUMN} = %s "
            f"AND ({RoundupTable.DELIVERY_CONFIG_ID_COLUMN} IS NULL "
            f"OR {RoundupTable.COMPLETED_AT_COLUMN} IS NOT NULL)")
    data2 = (deliveryDate if deliveryDate is not None else datetime.date.today(),)
    already_sent = [a[0] for a in dbe.executeSqlFetchAll(sel2, data2)]

    logMessage(f"Getting user sub configs at mail time: {mail_time}, freq: {frequency}")

    all_configs = dbe.executeSqlFetchAll(select, data)
    for c in all_configs:
        userconfig = config_models.UserConfig.from_db(c)
        if userconfig.config_id in already_sent:
            continue
        if userconfig.config_id not in config_id_set:
            config_id_set.add(userconfig.config_id)
            config_lst.append(userconfig)
    return config_lst


def getConfigIdsForUsername(username, get_multiple=False):
    select_config = f"SELECT id " \
                    f"FROM {CONFIG_TABLE} " \
                    f"WHERE LOWER({ConfigTable.USERNAME_COLUMN}) = LOWER(%s)"
    data = username,
    result = dbe.executeSqlFetchOne(select_config, data) if not get_multiple \
        else dbe.executeSqlFetchAll(select_config, data)
    if not result:
        logMessage("Couldn't find config belonging to username {0}".format(username))
        return None
    return result[0] if not get_multiple else [cid[0] for cid in result]


def getConfigsForUser(user, subs=None):
    if subs and type(subs) is list:
        subs = [s.lower() for s in subs]
    if config_util.isPremadeUsername(user):
        mod_config = pcdb.getModeratorConfigForSubreddit(user.replace(PREMADE_USERNAME.format(""), ""))
        return [mod_config] if mod_config else []

    select = SELECT_FIELDS_FOR_USER_CONFIG + f" WHERE LOWER(c.{ConfigTable.USERNAME_COLUMN}) = LOWER(%s)"
    data = user,
    logMessage("Getting user sub configs for user: {0}, subs: {1}".format(user, subs))
    all_configs = dbe.executeSqlFetchAll(select, data)

    c_lst = []
    for c in all_configs:
        c = config_models.UserConfig.from_db(c)
        if subs is not None:
            if c.subreddit.lower() in subs:
                c_lst.append(c)
        else:
            c_lst.append(c)

    return c_lst


def getAllUsernamesFromCategoryTable():
    select = f"SELECT DISTINCT {CategoryTable.USER_COLUMN} " \
             f"FROM {CATEGORY_TABLE} " \
             f"WHERE {CategoryTable.USER_COLUMN} is not null " \
             f"ORDER by {CategoryTable.USER_COLUMN}"
    result = dbe.executeSqlFetchAll(select, None)
    return result


def getAllUsernames(subs=None):
    """
    Returns all user names. It is a set of the users in the UserConfig table
    :return:
    """
    select_from_config = f"SELECT DISTINCT {ConfigTable.USERNAME_COLUMN} " \
                         f"FROM {CONFIG_TABLE} " \
                         f"WHERE {ConfigTable.USERNAME_COLUMN} not ilike %s"
    logMessage("Selecting all usernames from usersubconfig")
    if subs:
        usersubconfig_list = []
        for sub in subs:
            select_sub = select_from_config + f" AND {ConfigTable.SUBREDDIT_COLUMN} ilike %s"
            data = FIND_PREMADE_IGNORECASE, sub
            result = dbe.executeSqlFetchAll(select_sub, data)
            usersubconfig_list.extend(result)
    else:
        select_from_config += f" ORDER BY {ConfigTable.USERNAME_COLUMN}"
        data = FIND_PREMADE_IGNORECASE,
        usersubconfig_list = dbe.executeSqlFetchAll(select_from_config, data)

    final_set = set()
    for name in usersubconfig_list:
        final_set.add(name[0])
    return final_set


def getAllEnabledSubreddits():
    """
    Returns the full list of subreddits from the database
    :return:
    """
    sql = f"SELECT DISTINCT {ConfigTable.SUBREDDIT_COLUMN} " \
          f"FROM {CONFIG_TABLE} " \
          f"WHERE {ConfigTable.ENABLED_COLUMN} = true"
    result = dbe.executeSqlFetchAll(sql, None)
    result = {x[0].lower() for x in result}
    return result


def getConfigIdsForRRUser(rruser_id):
    select = f"SELECT id " \
             f"FROM {CONFIG_TABLE} " \
             f"WHERE id in " \
             f"(SELECT {RRUserIdUserConfigTable.CONFIG_ID_COLUMN} " \
             f"FROM {RR_USER_CONFIG_TABLE} " \
             f"WHERE {RRUserIdUserConfigTable.RR_USER_ID_COLUMN} = %s)"
    data = float(rruser_id),
    result = dbe.executeSqlFetchAll(select, data)
    return tuple(x[0] for x in result)


def persistRRUserIdUserConfigId(config_id, rr_user_id):
    logMessage(f"Persisting config id [{config_id}] for user [{rr_user_id}]")
    if not config_id or not rr_user_id:
        return False

    uc_obj = RRUserIdConfig(rr_user_id, config_id)
    try:
        getAlchemySession().merge(uc_obj)
        getAlchemySession().commit()
        return True
    except Exception as e:
        logException(e)
        getAlchemySession().rollback()
        return False
