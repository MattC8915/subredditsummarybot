import re
from urllib.parse import urlparse, parse_qs

from util.logging.log import logMessage


def getCleanLink(link):
    """
    Removes http prefix, www, and trailing / from urls
    :param link:
    :return:
    """
    if not link:
        return None
    # parsed = se.parseUrl(link)
    # return parsed.hostname + parsed.path
    clean_link = sane_lstrip(link, r"https:\/\/")
    clean_link = sane_lstrip(clean_link, r"http:\/\/")
    clean_link = sane_lstrip(clean_link, r"www\.")
    clean_link = clean_link.rstrip(r"\/?&#")
    return clean_link


def sane_lstrip(str_to_strip, str_to_remove):
    return sane_strip(str_to_strip, str_to_remove, from_left=True, from_right=False)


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


def parseUrl(link):
    if not link:
        return None
    if "http" not in link[:4]:
        link = link.lstrip("/")
        link = "https://" + link
    parsed = urlparse(link)
    return parsed


def getGoogleRedirect(link):
    val = getQueryParameter(link, "continue")
    if not val:
        val = getQueryParameter(link, "followup")
    return val if val else link


def getAllQueryParameters(link):
    parsed = parseUrl(link)
    if parsed.query:
        q_params = parse_qs(parsed.query)
        return q_params
    return {}


def getQueryParameter(link, param):
    if not link:
        return None
    qp = getAllQueryParameters(link)
    if param in qp:
        param_val = qp[param]
        more_than_one = len(param_val) > 1
        if more_than_one:
            logMessage("Multiple values for query parameter. Link: [{0}], param: [{1}]".format(link, param))
        return param_val[0] if not more_than_one else param_val
    return None
