from datetime import datetime, timedelta
import random
import re
from time import mktime
from dateutil.parser import parse

from util.logging import log
from util.seleniumUtils import getJsDerivedHtml


def getRandomTime():
    return random.choice([8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19])


def getValFromOneOfTheDicts(dict1, dict2, key):
    if key in dict1:
        return dict1[key]
    if key in dict2:
        return dict2[key]
    return None


def remove_tuples(tuple_list):
    """
    Iterates through an iterable collection of tuples and returns a tuple containing just the first value of each tuple
    :param tuple_list:
    :return:
    """
    tup = ()
    for pair in tuple_list:
        tup = tup + (pair[0],)
    return tup


def tuple_to_list(tuple_list):
    """
    Iterates through a list of tuples and returns a list containing just the first value of each tuple
    :param tuple_list:
    :return:
    """
    lst = []
    for pair in tuple_list:
        lst.append(pair[0])
    return lst


def listToTuple(lst, include_wrapper_tuple=False):
    """
    Transforms a list into a tuple
    :param lst:
    :return:
    """
    tup = ()
    for elem in lst:
        tup += elem,
    if include_wrapper_tuple:
        return tuple(tup)
    return tup


def sane_lstrip(str_to_strip, str_to_remove):
    return sane_strip(str_to_strip, str_to_remove, from_left=True, from_right=False)


def sane_rstrip(str_to_strip, str_to_remove):
    return sane_strip(str_to_strip, str_to_remove, from_left=False, from_right=True)


def sane_strip(str_to_strip, regex_to_remove, from_left=True, from_right=True):
    """
    Does what lstrip and rstrip should do, removes the given string from the beginning or end of a string
    :param str_to_strip:
    :param regex_to_remove: the string to be removed.. all special regex characters should be escaped!!
    :param from_left:
    :param from_right:
    :return:
    """
    if not str_to_strip or not regex_to_remove:
        return str_to_strip
    reg = r"{0}".format(regex_to_remove)
    if from_left:
        left_reg = "^" + reg
        str_to_strip = re.sub(left_reg, "", str_to_strip)
    if from_right:
        right_reg = reg + "$"
        str_to_strip = re.sub(right_reg, "", str_to_strip)
    return str_to_strip


def get_last_x_days(days):
    todayorig = datetime.now()
    today = datetime(todayorig.year, todayorig.month, todayorig.day)

    day_lst = [(today - timedelta(days=x)).date() for x in range(1, days + 1)]
    day_lst.reverse()
    return day_lst


def flattenList(parent_list):
    flat_list = []
    for sublist in parent_list:
        if isinstance(sublist, list):
            for item in sublist:
                flat_list.append(item)
        else:
            flat_list.append(sublist)
    return flat_list


def parseTimestampWithGivenFormat(the_date, the_format):
    try:
        return datetime.strptime(str(the_date), the_format)
    except ValueError:
        return None


def getEpochTimeFromUnknownDateFormat(published):
    """
    :param published:
    :return:
    """

    if not published:
        return None
    published = str(published)
    reg = r"(\d{4}-\d{2}-)00"
    m = re.match(reg, published)
    if m:
        old = published
        published = m.group(1) + "01"
    reg = r"(\d{4})-00-\d{2}"
    m = re.match(reg, published)
    if m:
        old = published
        published = m.group(1) + "-01-01"

    ret_val = None
    formats = ["%a, %b %d %Y %H:%M", "%b %d, %Y", "%B %d, %Y", "%m/%d/%Y", "%Y-%m-%d", "%Y%m%d", "%d %b %Y", "%d %B %Y",
               "%a %b %d %Y %H:%M:%S %Z%z", "%c"]
    for time_format in formats:
        parsed_time = parseTimestampWithGivenFormat(published, time_format)
        if parsed_time is not None:
            try:
                ret_val = mktime(parsed_time.timetuple())
                return ret_val
            except Exception as e:
                continue
    try:
        parsed = parse(published)
        if parsed:
            ret_val = mktime(parsed.timetuple())
    except Exception as e:
        log.logException(published)
        return None
    return ret_val

