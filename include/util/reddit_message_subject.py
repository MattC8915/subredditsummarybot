import re

from util import Const


def getSubredditFromMessageSubject(subject):
    normalizedSubject = subject.lower().strip()
    normalizedSubject = normalizedSubject.replace("\"", "").replace("'", "") \
        .replace(">", "").replace("<", "")
    subredditMatches = re.findall(Const.ROUNDUP_MESSAGE_SUBJECT_PATTERN, normalizedSubject)
    return subredditMatches[0] if subredditMatches else None
