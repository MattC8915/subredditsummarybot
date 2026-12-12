import json
import logging
import os
import re

import prawcore
import psycopg2

from db import category_db_helper
from db import db_execute as dbe
from db import matcher_db_helper as mdbh
from db import user_config_db_helper as ucdb
from db.message_db_helper import increment_user_edits
from db.user_config_db_helper import persistRRUserIdUserConfigId, getConfigIdsForRRUser, \
    getConfigIdsForUsername
from emails.verify_email import createRandomCode
from reddit.handle_messages import COMMON_WORDS_IN_MESSAGES, cleanMessageBody
from roundup.gather_posts import getSubreddit
from roundup.subreddit_metadata import isSubredditAMusicOne
from util import Const
from util.Const import CategoryTable
from util.config_exception import ConfigException
from util.logging.log import logMessage, logException
from util.misc_util import flattenList, getRandomTime, listToTuple
from util.os_util import isLinux


def addConfigIdToCategory(category_id, config_id):
    update = f"UPDATE {Const.CATEGORY_TABLE} " \
             f"SET {Const.CategoryTable.CONFIG_ID} = %s, " \
             f"{Const.CategoryTable.USER_COLUMN} = null " \
             f"WHERE id = %s"
    data = config_id, category_id
    dbe.executeSql(update, data)


def getPremadeFilepath(premade):
    folder = "./" + Const.OFFICIAL_PREMADE_FOLDER if not isLinux() else Const.PREMADES_PATH
    path = os.path.join(folder, premade + ".json")

    if not os.path.exists(path):
        path = os.path.join(folder, premade.lower() + ".json")

    if not os.path.exists(path):
        folder = "./" + Const.UNOFFICIAL_PREMADE_FOLDER if not isLinux() else Const.UNOFFICIAL_PREMADES_PATH
        path = os.path.join(folder, premade + ".json")

    if not os.path.exists(path):
        path = os.path.join(folder, premade.lower() + ".json")

    return path


def disableConfigsForSubreddit(subreddit):
    update = f"UPDATE {Const.CONFIG_TABLE} " \
             f"SET {Const.ConfigTable.ENABLED_COLUMN}=false " \
             f"WHERE {Const.ConfigTable.SUBREDDIT_COLUMN} ilike %s"
    data = subreddit,
    dbe.executeSql(update, data)


def does_subreddit_exist(subreddit_name):
    """
    Checks if a subreddit exists. First looks in our database, if still unknown we go to Reddit
    :param subreddit_name:
    :return:
    """
    subreddit_name = subreddit_name.replace("/r/", "").replace("r/", "")
    subreddit_name = cleanMessageBody(subreddit_name)
    select = f"SELECT ({Const.ConfigTable.SUBREDDIT_COLUMN}) FROM {Const.CONFIG_TABLE} " \
             f"WHERE LOWER({Const.ConfigTable.SUBREDDIT_COLUMN}) = LOWER(%s)"
    data = subreddit_name,
    logMessage("Checking if subreddit exists [{0}]".format(subreddit_name), logging.DEBUG)
    sub_exists = dbe.executeSqlFetchOne(select, data)
    if sub_exists is not None:
        logMessage("It exists in the db", logging.DEBUG)
        return True

    try:
        sub = getSubreddit(subreddit_name)
        test = sub.id
    except (prawcore.Redirect, prawcore.NotFound, prawcore.BadRequest,
            AttributeError, RecursionError, ValueError) as e:
        return False
    except prawcore.Forbidden as e:
        return True
    if sub is not None:
        logMessage("It exists on reddit", logging.DEBUG)
        return True
    else:
        logMessage("It doesn't exist", logging.WARN)
        return False


def isPremadeUsername(user):
    return Const.PREMADE_USERNAME.format("") in user


def configContainsMatcherWithType(config, matcher_type):
    select = f"SELECT * FROM {Const.MATCHER_TABLE} " \
             f"WHERE {Const.MatcherTable.CONFIG_ID_COLUMN} = %s " \
             f"AND {Const.MatcherTable.TYPE_COLUMN} = %s"
    data = config.config_id, matcher_type
    result = dbe.executeSqlFetchAll(select, data)
    return len(result) > 0


def configContainsCommentMatcher(config):
    return configContainsMatcherWithType(config, Const.MatcherType.COMMENT)


def configContainsSubmissionMatcher(config):
    return configContainsMatcherWithType(config, Const.MatcherType.POST)


def incrementMatcherPriority(matcher, existing_matchers, modified_matchers):
    """
    Increases the priority of a matcher by one. (effectively decreasing it, bc 1 is the 'highest' priority)
    If an existing matcher already has this priority, we recursively increase the priority of the conflicting matcher
    :param modified_matchers:
    :param matcher:
    :param existing_matchers:
    :return:
    """
    mid = matcher.matcher_id
    new_priority = matcher.priority + 1
    matcher.priority = new_priority
    logMessage("Setting priority to {0} for matcher id: [{1}]".format(new_priority, mid))
    for m in existing_matchers:
        if m.priority == new_priority:
            existing_matchers.remove(m)
            modified_matchers.append(matcher)
            incrementMatcherPriority(m, existing_matchers, modified_matchers)


def sort_matchers(matchers):
    """
    Sorts the given list of matchers by their priority
    :param matchers:
    :return:
    """
    length = len(matchers)
    sorted_matchers = []
    while len(sorted_matchers) < length:
        highest_priority = None
        for matcher in matchers:
            if highest_priority is None or matcher.priority < highest_priority.priority:
                highest_priority = matcher
        matchers.remove(highest_priority)
        sorted_matchers.append(highest_priority)
    return sorted_matchers


def deleteAllConfigsForRRUser(rr_user_id):
    deleteExistingConfigsForUser(rr_user_id, None, "all")


def deleteExistingConfigsForUser(rr_user_id, user, subs_to_delete, exact_targets=False):
    """Delete owned configs; opt into literal names without changing legacy callers."""
    if not subs_to_delete:
        logMessage(f"NOT Deleting configs for user {rr_user_id}, {user}.. empty list")
        return
    if not type(subs_to_delete) is list:
        subs_to_delete = [subs_to_delete]
    if rr_user_id:
        config_ids = getConfigIdsForRRUser(rr_user_id)
    else:
        config_ids = getConfigIdsForUsername(user, get_multiple=True)

    logMessage(f"Deleting configs for user {rr_user_id}, {user}: {subs_to_delete}")
    if not config_ids:
        logMessage(f"\tNOT Deleting no configs found")
        return
    data = tuple(config_ids),

    delete = f"DELETE FROM {Const.CONFIG_TABLE} " \
             f"WHERE id in %s "
    if subs_to_delete == "all":
        dbe.executeSql(delete, data)
    else:
        for s in subs_to_delete:
            del_data = data + (s.lower(),)
            if exact_targets:
                delete_sub = delete + f" AND LOWER({Const.ConfigTable.SUBREDDIT_COLUMN}) = LOWER(%s) "
            else:
                delete_sub = delete + f" AND {Const.ConfigTable.SUBREDDIT_COLUMN} ilike %s "
            try:
                dbe.executeSql(delete_sub, del_data)
            except psycopg2.errors.ForeignKeyViolation as e:
                logException(e, f"Tried deleting sub {s} for user {rr_user_id} / {user}")


def testUpdateMatchers(existing_matchers, update):
    data = [m["id"] for m in existing_matchers]
    try:
        d2 = tuple(data),
        x = dbe.doMogrify(update, d2)
        dbe.executeSql(update, d2)
    except Exception as e:
        logException(e)

    try:
        d2 = listToTuple([(d,) for d in data])
        x = dbe.doMogrify(update, d2)
        dbe.executeSql(update, d2)

    except Exception as e:
        logException(e)


def updateOrCreateMatchers(matchers_json, config_id, category_objs):
    logMessage(f"Updating/creating matchers for config {config_id}")
    update = f"UPDATE {Const.MATCHER_TABLE} " \
             f"SET config_id = null, category_id = null " \
             f"WHERE config_id = %s"

    data = (config_id,)
    dbe.executeSql(update, data)

    new_matcher_objs = mdbh.persistMatchersFromJson(matchers_json, config_id, category_objs)

    return new_matcher_objs


def handleDuplicateCategoryNames(categories):
    unique_identifier = 1
    category_names = []
    for c in categories:
        cname = c["name"]
        if cname in category_names:
            cname = cname + str(unique_identifier)
            unique_identifier += 1
        category_names.append(cname)
    return categories


def editConfig(body, rr_user_id=None):
    for config in body:
        user = config.get(Const.JSON_USERNAME)
        config_id = config.get("id")
        if config_id:
            ucdb.updateConfigData(config, user, config_id)
        else:
            config_id = ucdb.persistConfigData(config, user)

        handleDuplicateCategoryNames(config.get("categories", []))
        logMessage(f"Deleting categories for config {config_id}")


        update_matcher = f"UPDATE {Const.MATCHER_TABLE} " \
                         f"SET {Const.MatcherTable.CATEGORY_ID_COLUMN} = null " \
                         f"WHERE {Const.MatcherTable.CONFIG_ID_COLUMN} = %s"
        cfg_id_data = config_id,
        dbe.executeSql(update_matcher, cfg_id_data)

        delete_cat = f"DELETE FROM {Const.CATEGORY_TABLE} " \
                     f"WHERE {CategoryTable.CONFIG_ID} = %s"
        dbe.executeSql(delete_cat, cfg_id_data)

        logMessage(f"Recreating categories for config {config_id}")
        cat_json = config[Const.JSON_CATEGORIES]
        category_objs = category_db_helper.persistCategoriesFromJson(cat_json, config_id)

        matchers_json = config[Const.JSON_MATCHERS]
        updateOrCreateMatchers(matchers_json, config_id, category_objs)

        persistRRUserIdUserConfigId(config_id, rr_user_id)


def setJson(body, user: str, rr_user_id=None, from_website=False):
    """
    Insert this user's config into the database. All existing data for the given subs and this user is deleted first
    :param from_website: used for the num_edits table
    :param rr_user_id:
    :param body: the full body of their json message to me
    :param user: username
    :return:
    """
    json_obj_lst = json.loads(body) if isinstance(body, str) else body
    logMessage(f"Setting json for user: [{user if user else rr_user_id}]\tjson:\n{body}", logging.INFO)
    if type(json_obj_lst) is not list:
        json_obj_lst = [json_obj_lst]

    subs_to_set = [s[Const.JSON_NAME_OF_SUBREDDIT].lower() for s in json_obj_lst]
    deleteExistingConfigsForUser(rr_user_id, user, subs_to_set)

    success_subs = []
    for next_json_config in json_obj_lst:
        try:
            next_username = next_json_config.get(Const.JSON_USERNAME, user)
        except Exception:
            next_username = user

        if from_website:
            increment_user_edits(next_username, Const.NumEditsTable.REDDIT_ROUNDUP_EDITS_COLUMN)

        try:
            subs_set = persistConfigDataFromJson(next_json_config, next_username, rr_user_id)
            success_subs.extend(subs_set)
            if not from_website:
                tmp = ucdb.getJsonForUser(user, subs_to_set)
        except ConfigException as e:
            raise e
    return success_subs


def isOldJsonSchema(sub_json):
    return (Const.JSON_SUBREDDITS_OBE in sub_json
            or Const.JSON_MAIL_FREQUENCY not in sub_json)


def convertJsonSchema(sub_json):
    categories = sub_json.get(Const.JSON_CATEGORIES, [])
    subreddits = sub_json.get(Const.JSON_SUBREDDITS_OBE, [])
    if len(subreddits) == 1:
        sub = subreddits[0]
        sub[Const.JSON_CATEGORIES] = categories
        sub_json = sub
    if Const.JSON_MAIL_FREQUENCY not in sub_json:
        dtp = sub_json[Const.JSON_DAY_TO_POST]
        frequency = Const.MailFrequency.DAILY \
            if dtp == Const.DayToPost.DAILY else \
            Const.MailFrequency.WEEKLY
        sub_json[Const.JSON_MAIL_FREQUENCY] = frequency.value
        sub_json.pop("separate_by_day", None)
        sub_json.pop("mail_daily", None)
        sub_json.pop("days_to_recap", None)
        return sub_json
    return None


def persistConfigDataFromJson(json_obj_list, username, rr_user_id=None):
    """
    Save this config to the database
    Throws ConfigException
    :param rr_user_id:
    :param json_obj_list: the json object representing the whole config
    :param username: the user
    :return:
    """
    logMessage("Attempting to persist all data from a json object. user: {0}".format(username), logging.INFO)
    if not isinstance(json_obj_list, list):
        json_obj_list = [json_obj_list]
    success_subs = []
    for sub_json in json_obj_list:
        if isOldJsonSchema(sub_json):
            logMessage("Converting json to new schema")
            sub_json = convertJsonSchema(sub_json)
        subreddit_name = sub_json[Const.JSON_NAME_OF_SUBREDDIT]
        if not does_subreddit_exist(subreddit_name):
            raise ConfigException(msg=Const.CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT,
                                  reason="Subreddit doesn't exist")
        config_id = ucdb.persistConfigData(sub_json, username)

        cat_json = sub_json[Const.JSON_CATEGORIES]
        category_objs = category_db_helper.persistCategoriesFromJson(cat_json, config_id)
        new_cat_json = [c.to_json() for c in category_objs]
        sub_json[Const.JSON_CATEGORIES] = new_cat_json

        matchers = sub_json[Const.JSON_MATCHERS]
        matcher_objs = mdbh.persistMatchersFromJson(matchers, config_id, category_objs)
        new_matcher_json = [m.to_json() for m in matcher_objs]
        sub_json[Const.JSON_MATCHERS] = new_matcher_json

        logMessage(f"Subreddit & matcher info has been saved for user: [{username}], sub: [{subreddit_name}]")

        success = True
        dbe.getDbConnection().commit()
        if rr_user_id:
            success = persistRRUserIdUserConfigId(config_id, rr_user_id)
        if success:
            success_subs.append(config_id)
    return success_subs


def getDayToPostForUser(username):
    select = """select day_to_post from config where username=%s
                group by day_to_post
                order by count(*) desc
                limit 1"""
    data = (username,)
    result = dbe.executeSqlFetchOne(select, data)
    return result[0] if result else None


def getTimeToPostForUser(username):
    select = """select mailtime from config where username=%s
                group by mailtime
                order by count(*) desc
                limit 1"""
    data = (username,)
    result = dbe.executeSqlFetchOne(select, data)
    return result[0] if result else None


def createDefaultConfigForSub(sub_name, frequency: Const.MailFrequency, username):
    sub_name = sub_name.replace("/r/", "").replace("r/", "")
    if sub_name.lower() in COMMON_WORDS_IN_MESSAGES:
        return
    top_posts_count = 10
    top_commented_count = 10
    if isSubredditAMusicOne(sub_name):
        top_posts_count = 15
        top_commented_count = 5
    day_to_post = getDayToPostForUser(username) or frequency.getAppropriateDayToPost()
    random_time = getTimeToPostForUser(username) or getRandomTime()
    default_json_str = f"""
    {{
          "{Const.JSON_NAME_OF_SUBREDDIT}": "{sub_name}",
          "{Const.JSON_DAY_TO_POST}": "{day_to_post}",
          "{Const.JSON_MAIL_FREQUENCY}": "{frequency.value.lower()}",
          "{Const.JSON_MAIL_TIME}": {random_time},
          "{Const.JSON_CATEGORIES}": [],
          "{Const.JSON_MATCHERS}": [
            {{
              "{Const.JSON_MATCHER_DISPLAY_NAME}": "Top {top_posts_count} Posts",
              "{Const.JSON_MATCHER_LIMIT}": {top_posts_count}
            }},
            {{
              "{Const.JSON_MATCHER_DISPLAY_NAME}": "Top {top_commented_count} Most Commented",
              "{Const.JSON_MATCHER_SORT}": "{Const.JSON_MATCHER_SORT_COMMENTS}",
              "{Const.JSON_MATCHER_LIMIT}": {top_commented_count}
            }}
          ]
    }}
    """
    default_json = json.loads(default_json_str)
    setJson(default_json, username)


def isUnofficialConfig(mconfig):
    filename = mconfig.subreddit + ".json"
    filename_lower = mconfig.subreddit.lower() + ".json"
    for file in os.listdir(Const.UNOFFICIAL_PREMADES_PATH):
        if file == filename or file.lower() == filename_lower:
            return True
    return False


def createSingularCategoryString(username, filter_obj, include_negation):
    display = filter_obj.get("displayName", "").replace(" ", "_")
    display = re.sub('[^0-9a-zA-Z]+', '-', display)
    if not display.strip():
        display = createRandomCode(num_digits=10)
    cat_str = f"{username.replace('.', '_')}_{display}"
    if include_negation and filter_obj.get('isNegated', False):
        cat_str = "not " + cat_str
    return cat_str


def isSingularCategory(cat_str):
    return " and " not in cat_str and " or " not in cat_str


def createComboCategoryString(children, join_str):
    if children and len(children) > 1:
        return f"({join_str.join(children)})" if children else None
    elif children:
        return children[0]
    else:
        return None


def createCategoryString(top_filter, username):
    if "filterList" in top_filter:
        join_str = f" {top_filter['filterType'].lower()} "

        child_strings = [createCategoryString(child, username) for child in top_filter["filterList"]]
        single_children = [cs for cs in child_strings if cs and isSingularCategory(cs)]
        combo_children = [cs for cs in child_strings if cs and not isSingularCategory(cs)]

        single_str = createComboCategoryString(single_children, join_str)
        combo_str = createComboCategoryString(combo_children, join_str)

        final_str = f"({join_str.join([single_str, combo_str])})" if single_str and combo_str \
            else single_str if single_str \
            else combo_str
        return final_str
    else:
        return createSingularCategoryString(username, top_filter, include_negation=True)


def convertFrontendMatchers(config, username):
    matchers = []
    for (index, section) in enumerate(config["configSections"]):
        filter_list = section["filterList"]
        if len(filter_list) > 1:
            pass
        cat_str = createCategoryString(filter_list[0], username) if len(filter_list) > 0 else None
        priority = int(section.get("priority", index))

        try:
            matcher_limit = int(section.get("postLimit", 100))
        except Exception:
            matcher_limit = 100

        try:
            min_upvotes = int(section.get("upvoteThreshold", 0))
        except Exception:
            min_upvotes = 0

        try:
            matcher_id = int(section.get("id")) if "id" in section else None
        except ValueError:
            matcher_id = None

        next_m = {Const.JSON_MATCHER_MIN_UPVOTES: min_upvotes,
                  "id": matcher_id,
                  Const.JSON_MATCHER_PRIORITY: priority,
                  Const.JSON_MATCHER_SORT: section["sortBy"],
                  Const.JSON_MATCHER_DISPLAY_NAME: section["displayName"],
                  Const.JSON_MATCHER_LIMIT: matcher_limit,
                  Const.JSON_MATCHER_TYPE:
                      Const.MatcherType.POST if section["searchForPosts"] else Const.MatcherType.COMMENT,
                  }
        if cat_str:
            next_m[Const.JSON_MATCHER_CATEGORY_STRING] = cat_str
        matchers.append(next_m)
    return matchers


def filterToCategory(filter_obj, username):
    if "filterType" in filter_obj:
        recurs_list = [filterToCategory(child, username) for child in filter_obj["filterList"]]
        return flattenList(recurs_list)
    else:
        keywords = filter_obj["keyphraseList"]
        cat = {}
        if filter_obj["filterTitle"]:
            cat[Const.JSON_CATEGORY_TITLE] = keywords
        if filter_obj["filterFlair"]:
            cat[Const.JSON_CATEGORY_FLAIR] = keywords
        if filter_obj["filterUrl"]:
            cat[Const.JSON_CATEGORY_LINK] = keywords
        if filter_obj["filterSelftext"]:
            cat[Const.JSON_CATEGORY_SELFTEXT] = keywords
        cat[Const.JSON_NAME_OF_CATEGORY] = createSingularCategoryString(username, filter_obj, include_negation=False)
        return cat


def convertFrontendCategories(filters, username):
    categories = [filterToCategory(f, username) for f in filters]
    flat_list = flattenList(categories)
    return flat_list


def createRedditRoundupUsername(user_id):
    user_id = str(user_id).replace(".", "_")
    username = f"{Const.REDDIT_ROUNDUP_USERNAME_PREFIX}{user_id}"
    return username


def convertFrontendToBackendConfig(json_configs, default_username, existing_db_usernames):
    config_lst = []
    for next_config in json_configs:
        if not next_config:
            continue
        username = default_username
        if existing_db_usernames:
            username = existing_db_usernames[0]

        filter_lists = [cs["filterList"] for cs in next_config["configSections"]
                        if cs["filterList"]]
        filters = flattenList(filter_lists)

        categories = convertFrontendCategories(filters, username)

        matchers = convertFrontendMatchers(next_config, username)

        config_id = int(next_config["id"]) if "id" in next_config else None

        mail_time = int(next_config["mailTime"])
        mail_time = max(mail_time, 0)
        mail_time = min(mail_time, 23)

        day_to_mail = Const.DayToPost(next_config["mailDay"].lower())
        try:
            frequency = Const.MailFrequency(next_config.get("frequency"))
        except ValueError as e:
            frequency = None
        if not frequency:
            frequency = day_to_mail.getFrequency()

        subreddit = next_config["subreddit"]
        if not does_subreddit_exist(subreddit):
            continue

        sub = {"id": config_id,
               Const.JSON_MAIL_FREQUENCY: frequency.value,
               Const.JSON_MAIL_TIME: mail_time,
               Const.JSON_DAY_TO_POST: day_to_mail.value,
               Const.JSON_USERNAME: username or next_config.get(Const.JSON_USERNAME),
               Const.JSON_CATEGORIES: categories,
               Const.JSON_MATCHERS: matchers,
               Const.JSON_NAME_OF_SUBREDDIT: subreddit}
        config_lst.append(sub)

    return config_lst


def getAllPremadeFiles():
    premade_list = []
    if isLinux():
        folders = [Const.PREMADES_PATH, Const.UNOFFICIAL_PREMADES_PATH]
    else:
        folders = ["./" + Const.OFFICIAL_PREMADE_FOLDER, "./" + Const.UNOFFICIAL_PREMADE_FOLDER]
    for folder in folders:
        for file in os.listdir(folder):
            if ".json" not in file:
                continue
            premade = file.replace(".json", "")
            premade_list.append(premade)
    return premade_list
