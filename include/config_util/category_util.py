from model import config_models
from util import Const
from util.category_parser import CategoryParser
from util.config_exception import ConfigException


def create_combo_category(category_str, single_categories, config_id):
    category_str = category_str.lower()
    cat_parser = CategoryParser(single_categories)
    keyword_matcher = cat_parser.Parse(category_str)

    if keyword_matcher is None:
        raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(category_str),
                              reason=Const.CONFIG_ERROR_MALFORMED_CATEGORY)
    return config_models.Category(category_name=category_str, keyword_match=keyword_matcher,
                                  cat_id=Const.COMBO_CATEGORY_CATEGORY_ID_VALUE, config_id=config_id)


def is_singular_category(cat_name):
    """
    Determine if a category is singular
    or a combination of other categories
    """
    return " " not in cat_name


def is_category_referenced_by_matcher(category, matchers):
    """
    Determines if the given category is used in any of the given sub configs
    :param category: the Category object
    :param matchers: list of Matcher objects
    :return:
    """
    for matcher in matchers:
        try:
            matcher_category_name = matcher.category.name
        except AttributeError:
            continue
        try:
            cat_names_list = matcher.category.keyword_matcher.category_names
        except AttributeError:
            cat_names_list = []
        if category.name == matcher_category_name or category.name in cat_names_list:
            return True
    return False
