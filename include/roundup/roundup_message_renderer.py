"""Pure rendering for Reddit roundup messages."""

import datetime

from util import Const


def addWebsiteLink(text):
    return (
        "####Customize this roundup or create roundups for any subreddit at "
        f"{Const.getBaseUrl()}.\n\n\n\n" + text
    )


def getDayRangeHeader(firstDay, numDays, dateFormat="%A, %B %d"):
    firstFormat = firstDay.strftime(dateFormat)
    lastDay = firstDay + datetime.timedelta(days=numDays - 1)
    lastFormat = lastDay.strftime(dateFormat)
    return "**{0} - {1}, {2}**\n\n".format(firstFormat, lastFormat, lastDay.year)


def getDayRangeHeaderForTitle(firstDay, numDays, forBody=False):
    if numDays == 1:
        return getDayHeader(firstDay, forBody)
    return getDayRangeHeader(firstDay, numDays, dateFormat="%B %d").strip().strip("*")


def getDayHeader(day, forBody=False):
    if forBody:
        return f"**{day.strftime('%A, %B %d %Y')}**\n\n"
    return day.strftime("%A, %B %d %Y")


def renderRoundupSubject(frequency, subreddit, firstDay):
    dayRange = getDayRangeHeaderForTitle(firstDay, frequency.getNumDays(), forBody=False)
    return frequency.getMailSubject().format(subreddit, dayRange)


def renderDefaultPostfix(frequency, subreddit, subject=None):
    isDailySubject = "daily /r/" in subject.lower() if subject else \
        frequency == Const.MailFrequency.DAILY
    if isDailySubject:
        postfix = "[Reply to this message with `weekly` to get weekly recaps instead]"
    else:
        postfix = "[Reply to this message with `daily` to get daily recaps instead]"
    postfix += "\n\n[Reply to this message with `delete` to stop getting all roundups]"
    postfix += (
        f"\n\n[Reply to this message with `delete {subreddit}` "
        "to stop getting this roundup]"
    )
    return postfix


def renderRoundupBody(roundup, config, frequency, days, roundupId=None, postfix=None, isPremade=False, isPremadeSubmission=False, subject=None):
    roundupBody = ''
    if roundupId and (not isPremade):
        roundupBody += f'You can also view this roundup on my site: {Const.getBaseUrl()}/roundups/{roundupId}\n\n'
    sortedDays = sorted(days)
    if frequency != Const.MailFrequency.DAILY:
        roundupBody += getDayRangeHeader(sortedDays[0], frequency.getNumDays())
    else:
        roundupBody += getDayHeader(sortedDays[0], forBody=True)
    sortedMatchers = sorted(list(roundup.keys()), key=lambda matcher: matcher.priority)
    if not sortedMatchers:
        return None
    for matcher in sortedMatchers:
        roundupBody += matcher.getRoundupText()
        roundupBody += roundup[matcher] + '\n\n&nbsp;\n\n'
    if not postfix:
        postfix = renderDefaultPostfix(frequency, config.subreddit, subject=subject)
    if postfix and (not isPremadeSubmission):
        roundupBody += postfix
    return roundupBody


def renderLongRoundupLinkBody(permalink, postfix=None):
    response = (
        "I tried sending you a roundup, but it was too long for a single message."
        " So I posted it here:\n\nhttps://reddit.com" + permalink
    )
    response = addWebsiteLink(response)
    if postfix:
        response += "\n\n" + postfix
    return response


def renderRoundupLinksMessage(roundups):
    message = (
        "Your roundups are ready. You can view them here:\n\n\n\n"
        if len(roundups) > 1
        else "Your roundup is ready. You can view it here:\n\n\n\n"
    )
    for roundup in sorted(roundups, key=lambda item: item.subreddit):
        message += (
            f"[{roundup.subreddit} {roundup.frequency}]"
            f"({Const.getBaseUrl()}/roundups/{roundup.roundup_id})\n\n\n\n"
        )
    support = Const.getSupportMessage()
    if support:
        message += support + "\n\n\n\n"
    message += "To stop receiving any of these roundups reply with `delete subredditName`"
    return message


def renderRoundupLinksSubject(roundupCount, day):
    subject = Const.ROUNDUP_SUBJECT if roundupCount > 0 else Const.ROUNDUP_SUBJECT_SINGULAR
    return subject + f". {getDayHeader(day)}"
