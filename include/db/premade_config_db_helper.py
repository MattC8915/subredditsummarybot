import datetime
import logging

from config_util import config_util
from config_util import json_util
from db import db_execute as dbe
from db import message_db_helper
from db import user_config_db_helper as ucdb
from model import config_models
from util import Const
from util.Const import DayToPost, DeliveryMethod
from util.logging.log import logMessage, logException
from util.misc_util import getRandomTime, remove_tuples


def getAppropriateMailTime(user, frequency):
    """
    Find the mail_time and dtp of this user's existing configs
    @param user:
    @param frequency:
    @return:
    """
    select = (f"SELECT {Const.ConfigTable.MAIL_TIME_COLUMN}, {Const.ConfigTable.DAY_TO_POST_COLUMN} "
              f"FROM {Const.CONFIG_TABLE} "
              f"WHERE {Const.ConfigTable.USERNAME_COLUMN} = %s "
              f"AND {Const.ConfigTable.MAIL_FREQUENCY_COLUMN} = %s "
              f"ORDER BY id desc "
              f"LIMIT 1")
    data = (user, frequency.value)
    existing = dbe.executeSqlFetchOne(select, data)
    if existing:
        mail_time = existing[0]
        day = existing[1]
    else:
        day = frequency.getAppropriateDayToPost().value
        select = (f"SELECT {Const.ConfigTable.MAIL_TIME_COLUMN} "
                  f"FROM {Const.CONFIG_TABLE} "
                  f"WHERE {Const.ConfigTable.USERNAME_COLUMN} = %s "
                  f"ORDER BY id desc "
                  f"LIMIT 1")
        data = (user,)
        mt = dbe.executeSqlFetchOne(select, data)
        if mt:
            mail_time = mt[0]
        else:
            mail_time = getRandomTime()

    return mail_time, day


def getJsonForPremadeConfig(user, config_name, frequency: Const.MailFrequency, convert_to_user_config=False,
                            weekly=True):
    """
    If the user is using a premade config for this subreddit - return it's json, otherwise return an empty json object
    :return:
    @param user:
    @param config_name:
    @param weekly:
    @param convert_to_user_config:
    @param frequency:
    """
    logMessage("Getting json for premade config: [{0}]".format(config_name))
    if config_name is None:
        logMessage("Error retrieving json for premade, config name is none", logging.ERROR)
    if user is None:
        logMessage("User is none - retrieving default config for premade", logging.DEBUG)
        user = Const.PREMADE_USERNAME.format(config_name)

    logMessage("Getting daily/weekly mail values for premade config. user: {0}, config_name: {1}"
               .format(user, config_name), logging.DEBUG)
    subreddit_json = ucdb.getJsonForUser(user, [config_name])[0]
    if subreddit_json and convert_to_user_config:
        subreddit_json[Const.JSON_MAIL_FREQUENCY] = frequency.value

        mail_time, day = getAppropriateMailTime(user, frequency)
        subreddit_json[Const.JSON_MAIL_TIME] = mail_time
        subreddit_json[Const.JSON_DAY_TO_POST] = day

        if Const.JSON_CREATE_THREAD_TITLE in subreddit_json:
            del subreddit_json[Const.JSON_CREATE_THREAD_TITLE]
        if Const.JSON_CREATE_THREAD_TIME in subreddit_json:
            del subreddit_json[Const.JSON_CREATE_THREAD_TIME]
        if Const.JSON_PREMADE_NAME in subreddit_json:
            del subreddit_json[Const.JSON_PREMADE_NAME]
        if Const.JSON_RECURRING_POST_TYPE in subreddit_json:
            del subreddit_json[Const.JSON_RECURRING_POST_TYPE]
        for matcher in subreddit_json[Const.JSON_MATCHERS]:
            del matcher["matcher_id"]
        for category in subreddit_json[Const.JSON_CATEGORIES]:
            del category["id"]
            del category["config_id"]

    return subreddit_json


def getAllPremadeConfigNames():
    select_premade = f"SELECT {Const.ModeratorConfigTable.SUBREDDIT_COLUMN} " \
                     f"FROM {Const.MODERATOR_CONFIG_TABLE} "

    names = dbe.executeSqlFetchAll(select_premade, None)
    return remove_tuples(names)


def getAllPremadeConfigIds():
    select_premade = f"SELECT {Const.ModeratorConfigTable.CONFIG_ID_COLUMN} " \
                     f"FROM {Const.MODERATOR_CONFIG_TABLE} "
    ids = dbe.executeSqlFetchAll(select_premade, None)
    return remove_tuples(ids)


def getConfigIdForPremade(config_name):
    select_premade = f"SELECT {Const.ModeratorConfigTable.CONFIG_ID_COLUMN} " \
                     f"FROM {Const.MODERATOR_CONFIG_TABLE} " \
                     f"WHERE {Const.ModeratorConfigTable.SUBREDDIT_COLUMN} ilike %s"
    data = config_name,
    premade_id = dbe.executeSqlFetchOne(select_premade, data)
    if premade_id is None:
        logMessage("Couldn't find premade config with name {0}".format(config_name))
        return None
    return premade_id[0]


def doesPremadeExist(subreddit):
    select = f"SELECT * FROM {Const.MODERATOR_CONFIG_TABLE} " \
             f"WHERE LOWER({Const.ModeratorConfigTable.SUBREDDIT_COLUMN}) = LOWER(%s)"
    data = subreddit,
    result = dbe.executeSqlFetchOne(select, data)
    return result is not None


def reloadPremade(premade_name=None):
    """
    Deletes a premade config from the database. Loads a new one from file. And adds all the users back
    :param premade_name:
    :return:
    """
    c = dbe.getDbConnection()
    c.autocommit = False
    if not premade_name:
        config_names = getAllPremadeConfigNames()
    else:
        config_names = [premade_name]
    for premade in config_names:
        logMessage(f"Reloading json for [{premade}]")

        premade_username = Const.PREMADE_USERNAME.format(premade)
        try:
            existing_json = ucdb.getJsonForUser(premade_username)
            existing_json = existing_json[0]
        except Exception as e:
            existing_json = None

        config_id = getConfigIdForPremade(premade)
        delete = f"DELETE FROM {Const.CONFIG_TABLE} " \
                 f"WHERE id = %s"
        data = config_id,
        dbe.executeSql(delete, data)

        filepath = config_util.getPremadeFilepath(premade)
        try:
            json_util.load_moderator_json_file(filepath, premade)
        except Exception as e:
            logException(e, "exception loading mod config")
            logMessage("Could not load moderator json file {0}.".format(filepath), logging.ERROR)
            logMessage("reloading previous config")
            if existing_json:
                json_util.persistModeratorDataFromJson(existing_json, premade)
            else:
                logMessage("Previous config is null :(")
    dbe.getDbConnection().commit()
    dbe.getDbConnection().autocommit = True
    title = Const.ModeratorConfigTable.CREATE_SUBMISSION_TITLE_COLUMN
    update = f"update {Const.MODERATOR_CONFIG_TABLE} " \
             f"set {title} = concat('Your weekly ', {title})" \
             f"where {title} is not null and {title} like '/r/%' " \
             f"and subreddit not in ('nfl', 'hockey', 'nba', 'nas')"

    dbe.executeSql(update)


def setPremadeConfigForUser(premade, user, frequency: Const.MailFrequency, increment_edits=True):
    """
    Give this user a premade config.
    Returns True if this premade was merged with an existing config
    False otherwise
    :param increment_edits:
    :param premade:
    :param user:
    :param frequency:
    """
    if increment_edits:
        message_db_helper.increment_user_edits(user, Const.NumEditsTable.PREMADE_EDITS_COLUMN)

    config_util.deleteExistingConfigsForUser(None, user, [premade])

    premade_json = getJsonForPremadeConfig(None, premade, convert_to_user_config=True, frequency=frequency)

    config_util.setJson(premade_json, user)

    logMessage("User [{0}] has signed up for premade [{1}]. Frequency: {2}".format(user, premade, frequency.value))


def getModeratorConfigForSubreddit(sub):
    select = Const.SELECT_FIELDS_FOR_MODERATOR_CONFIG + \
             f"WHERE mc.{Const.ModeratorConfigTable.SUBREDDIT_COLUMN} ilike %s"

    data = sub,
    fetch = dbe.executeSqlFetchOne(select, data)
    c = config_models.ModeratorConfig.from_db(fetch) if fetch else None
    return c


def getAllModeratorConfigsForToday(exclude_sent=True):
    select = Const.SELECT_FIELDS_FOR_MODERATOR_CONFIG + \
             f"WHERE c.{Const.ConfigTable.DAY_TO_POST_COLUMN} = %s " \
             f"OR c.{Const.ConfigTable.DAY_TO_POST_COLUMN} = %s"
    today = Const.DayToPost.get_today()
    data = Const.DayToPost.DAILY.value, today.value
    if exclude_sent:
        select += (f" AND c.{Const.ConfigTable.SUBREDDIT_COLUMN} NOT IN "
                   f"(SELECT {Const.RecurringPostsTable.SUBREDDIT_COLUMN} "
                   f"FROM {Const.RECURRING_POSTS_TABLE} "
                   f"WHERE {Const.RecurringPostsTable.DATE_COLUMN} = %s"
                   f")")
        data += datetime.date.today(),
    fetch = dbe.executeSqlFetchAll(select, data)
    config_lst = []
    for c_tuple in fetch:
        c = config_models.ModeratorConfig.from_db(c_tuple)
        config_lst.append(c)
    return config_lst
