import json
import pprint

from config_util import config_util
from db import db_execute as dbe
from db import user_config_db_helper
from model import config_models
from util.logging.log import logMessage, logException
from util import Const


def persistModeratorDataFromJson(json_obj, subreddit_name):
    username = Const.PREMADE_USERNAME.format(subreddit_name)
    config_util.persistConfigDataFromJson(json_obj, username)
    c_id = user_config_db_helper.getConfigIdsForUsername(username, get_multiple=False)

    delete = """
        delete from roundup where date in (
            select date from (
                select date, count(*) as c from roundup where username=%s group by date
            ) sub 
            where c > 1
        )
        AND username=%s """
    dbe.executeSql(delete, (username, username))

    update_roundups = (f"UPDATE {Const.RoundupTable.TABLE_NAME} "
                       f"SET {Const.RoundupTable.CONFIG_ID_COLUMN} = %s "
                       f"WHERE {Const.RoundupTable.USER_COLUMN} = %s")
    dbe.executeSql(update_roundups, (c_id, username))

    mod_config = config_models.ModeratorConfig.from_json(config_json=json_obj, subreddit=subreddit_name,
                                                         premade_name=subreddit_name, config_id=c_id)

    insert_mod_config = dbe.INSERT_NINE_VALS_SQL.format(Const.MODERATOR_CONFIG_TABLE,
                                                        Const.ModeratorConfigTable.CREATE_SUBMISSION_TITLE_COLUMN,
                                                        Const.ModeratorConfigTable.CREATE_SUBMISSION_TIME_COLUMN,
                                                        Const.ModeratorConfigTable.REPLY_THREAD_TITLE_COLUMN,
                                                        Const.ModeratorConfigTable.REPLY_THREAD_AUTHOR_COLUMN,
                                                        Const.ModeratorConfigTable.TYPE_COLUMN,
                                                        Const.ModeratorConfigTable.CONFIG_ID_COLUMN,
                                                        Const.ModeratorConfigTable.CREATE_SUBMISSION_FLAIR_COLUMN,
                                                        Const.ModeratorConfigTable.USE_FLAIR_TEMPLATE_COLUMN,
                                                        Const.ModeratorConfigTable.SUBREDDIT_COLUMN)
    data = (mod_config.create_thread_title, mod_config.create_thread_time, mod_config.reply_thread_title,
            mod_config.reply_thread_author, mod_config.post_type, mod_config.config_id, mod_config.create_thread_flair,
            mod_config.use_flair_template, mod_config.subreddit)
    dbe.executeSql(insert_mod_config, data)
    return mod_config.config_id


def load_moderator_json_file(filename, premade_name):
    try:
        logMessage(f"Opening {premade_name} json file {filename}")
        with open(filename, "r") as json_file:
            json_obj = json.load(json_file)
            if config_util.isOldJsonSchema(json_obj):
                logMessage("Converting json to new schema")
                json_obj = config_util.convertJsonSchema(json_obj)
                with open(filename, "w") as file_write:
                    ft2 = json.dumps(json_obj, indent=2, sort_keys=True)
                    logMessage(ft2)
                    file_write.write(ft2)
        persistModeratorDataFromJson(json_obj, premade_name)
    except Exception as e:
        logException(e)


def load_json_file(filename, username):
    """
    Should only be used for testing or for loading the fresh config json from file
    Saves a configuration to the database from a local json file
    :param filename: file name
    :param username: the user to use
    :return:
    """
    logMessage("Loading json file [{0}] as username [{1}]".format(filename, username))
    with open(filename, "r") as json_file:
        json_obj = json.load(json_file)

    config_util.persistConfigDataFromJson(json_obj, username)
