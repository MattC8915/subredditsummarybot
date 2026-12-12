import logging

import psycopg2

from config_util import category_util
from db import db_execute as dbe
from model import config_models
from util import Const
from util.config_exception import ConfigException
from util.logging.log import logMessage


def getCategoryIdIfExists(category_name, config_id):
    check_if_category_exists = f"SELECT {Const.CategoryTable.ID_COLUMN} " \
                               f"FROM {Const.CATEGORY_TABLE} " \
                               f"WHERE {Const.CategoryTable.CATEGORY_NAME} = %s " \
                               f"AND {Const.CategoryTable.CONFIG_ID} = %s"
    cat_exist_data = (category_name, config_id)
    logMessage(f"Checking if category exists. Name: {category_name}, config id: {config_id}", logging.DEBUG)
    cat_exists = dbe.executeSqlFetchOne(check_if_category_exists, cat_exist_data)
    if cat_exists is not None:
        logMessage(f"This category already exists. id: {cat_exists[0]}", logging.DEBUG)
        return cat_exists[0]
    else:
        return None


def persistCategoryFromJson(category_name, config_id):
    """
    Creates a category entry for the given json.
    Unless it already exists
    :param config_id:
    :param category_name: either json or just a category name
    :return: the id of the new or existing row
    """
    logMessage("Attempting to create category {0}".format(category_name), logging.INFO)

    insert_category = f"INSERT INTO {Const.CATEGORY_TABLE} " \
                      f"({Const.CategoryTable.CATEGORY_NAME}, {Const.CategoryTable.CONFIG_ID}) " \
                      f"VALUES (%s, %s) " \
                      f"ON CONFLICT ON CONSTRAINT unique_cat_name " \
                      f"DO NOTHING " \
                      f"RETURNING id ;"

    category_data = (category_name, config_id)
    category_id = dbe.executeSqlFetchOne(insert_category, category_data)
    if category_id is None:
        select = f"SELECT id " \
                 f"FROM {Const.CATEGORY_TABLE} " \
                 f"WHERE {Const.CategoryTable.CATEGORY_NAME} = %s " \
                 f"AND {Const.CategoryTable.CONFIG_ID} = %s"
        category_id = dbe.executeSqlFetchOne(select, category_data)
        if category_id is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(category_name),
                                  reason=f"category id is none - [{category_name}] wasn't created for some reason")
    return category_id[0]


def getAllContentsForKeywordMatcher(matcher):
    if matcher.keyword_type == Const.KeywordType.OR or matcher.keyword_type == Const.KeywordType.AND:
        first = getAllContentsForKeywordMatcher(matcher.first)
        second = getAllContentsForKeywordMatcher(matcher.second)
        first.update(second)
        return first
    else:
        return {matcher.keyword_type: matcher.contents}


def persistCategoryKeywordRows(keyword_matcher, category_id):
    """
    Creates a keyword_category row for each word in the given collection
    :param keyword_matcher: KeywordIncludes object. should be a KeywordIs
    :param category_id: the category id to associate with these words
    :return:
    """
    logMessage("Inserting keywords into keyword_category table", logging.DEBUG)
    all_contents = getAllContentsForKeywordMatcher(keyword_matcher)

    for key_type, word_lst in all_contents.items():
        logMessage(f"Adding to keyword category table. key type: {category_id}, category: {key_type}, "
                   f"word list: {word_lst}", logging.INFO)
        sorted_lst = sorted(word_lst)
        for word in sorted_lst:
            if len(word) > Const.CATEGORY_NAME_MAX_LENGTH:
                raise ConfigException("Invalid category",
                                      reason=f"This keyword is too long: {word} "
                                             f"\nMax characters: {Const.CATEGORY_NAME_MAX_LENGTH}")
            if word is type(str) and word.strip() == "":
                continue
            insert_keyword_category = f"INSERT INTO {Const.KEYWORD_CATEGORY_TABLE} " \
                                      f"({Const.KeywordCategoryTable.WORD_COLUMN}, " \
                                      f"{Const.KeywordCategoryTable.CATEGORY_ID_COLUMN}, " \
                                      f"{Const.KeywordCategoryTable.KEYWORD_TYPE_COLUMN}) " \
                                      f"VALUES (%s, %s, %s) " \
                                      f"ON CONFLICT ON CONSTRAINT keyword_category_pkey DO NOTHING "

            data = (word, category_id, key_type)
            if category_id is None:
                pass
            try:
                dbe.executeSql(insert_keyword_category, data)
            except psycopg2.IntegrityError as e:
                dbe.restart_db_connection()


def persistCategoriesFromJson(categories_json, config_id):
    """
    Saves all the keywords for this category in the database
    Note: These are all going to be singular categories, no combos
    If a category already exists for this user - it is deleted
    :param config_id:
    :param categories_json: the json for categories
    :return: void
    """
    cat_obj_list = []
    for category_json in categories_json:
        logMessage("NEW CATEGORY for config_id [{0}]\n\t[{1}]".format(config_id, str(category_json)), logging.DEBUG)
        try:
            cat_obj = config_models.Category.from_json(category_json, config_id)

            if not category_util.is_singular_category(cat_obj.name):
                raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(cat_obj.name),
                                      reason="Categories can't have spaces in their names")
            category_id = persistCategoryFromJson(cat_obj.name, config_id)
            if not category_id:
                raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(cat_obj.name),
                                      reason=Const.CONFIG_ERROR_MALFORMED_CATEGORY)
            cat_obj.id = category_id
            persistCategoryKeywordRows(cat_obj.keyword_matcher, category_id)
            cat_obj_list.append(cat_obj)
        except ConfigException as e:
            if e.offending_json is None:
                e.offending_json = categories_json
            raise e
    return cat_obj_list


def getSingularCategoryObjectsForConfigId(config_id):
    """
    Get all categories from the database that belong to the user
    :param config_id:
    :return:
    """
    logMessage(f"Getting all categories for config id: {config_id} from db, and creating Category objects",
               logging.DEBUG)
    select_from_category = f"SELECT id, {Const.CategoryTable.CATEGORY_NAME}, {Const.CategoryTable.CONFIG_ID} " \
                           f"FROM {Const.CATEGORY_TABLE} " \
                           f"WHERE {Const.CategoryTable.CONFIG_ID} = %s"
    data = config_id,
    try:
        categories = dbe.executeSqlFetchAll(select_from_category, data)
    except psycopg2.ProgrammingError as e:
        return []

    single_categories = []
    cat_ids = [c[0] for c in categories]
    logMessage(f"\tcategory ids: {cat_ids}", logging.DEBUG)
    for cat in categories:
        cat_id = cat[0]
        cat_name = cat[1]
        config_id = cat[2]
        cat_obj = create_category_from_id(cat_id, cat_name, config_id)

        if type(cat_obj) is config_models.Category:
            single_categories.append(cat_obj)

    return single_categories


def create_category_from_id(cat_id, cat_name, config_id):
    """
    Constructs a Category object by fetching all keywords for this category from the database
    These will only be singular categories. Because combo categories don't have a category_id
    :param config_id:
    :param cat_id:
    :param cat_name:
    :return: the Category object and True if it is a single category
             otherwise return the category name and False
    """
    if category_util.is_singular_category(cat_name):
        select_keywords = f"SELECT {Const.KeywordCategoryTable.KEYWORD_TYPE_COLUMN}, " \
                          f"{Const.KeywordCategoryTable.WORD_COLUMN} " \
                          f"FROM {Const.KEYWORD_CATEGORY_TABLE} " \
                          f"WHERE {Const.KeywordCategoryTable.CATEGORY_ID_COLUMN} = %s"
        data = (cat_id,)
        keywords = dbe.executeSqlFetchAll(select_keywords, data)

        keyword_matcher = None
        matcher_types = {}
        for keyword in keywords:
            keyword_type = keyword[0]
            word = keyword[1]
            if keyword_type in matcher_types:
                matcher_types[keyword_type].contents.append(word)
            else:
                keyword_is = config_models.KeywordIs(keyword_type, [word], cat_name)
                matcher_types[keyword_type] = keyword_is
                keyword_matcher = config_models.KeywordOr.combine_or_return(keyword_is, keyword_matcher)

        return config_models.Category(cat_name, cat_id, keyword_matcher, config_id)
    else:
        raise ConfigException("This should not happen")
