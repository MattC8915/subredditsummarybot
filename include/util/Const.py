import os
import re
import random
from enum import Enum

from util import config_exception
import datetime
import calendar
try:
    from zoneinfo import ZoneInfo as _ZoneInfo
except ImportError:
    from dateutil.tz import gettz as _ZoneInfo


def ZoneInfo(name):
    timezone = _ZoneInfo(name)
    if timezone is None:
        raise KeyError(name)
    return timezone

EMAIL_DELIVERY_ZONE = os.environ.get("EMAIL_DELIVERY_ZONE", "America/New_York")


def getBooleanEnvironment(name, default=True):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


SCORE_REFRESH_PREFILTER_ENABLED = getBooleanEnvironment("SCORE_REFRESH_PREFILTER_ENABLED", True)
SCORE_REFRESH_COORDINATION_ENABLED = getBooleanEnvironment("SCORE_REFRESH_COORDINATION_ENABLED", True)

REDDIT_PM_DELIVERY_TABLE = "public.reddit_pm_delivery"
REDDIT_PM_DELIVERY_ROUNDUP_TABLE = "public.reddit_pm_delivery_roundup"
REDDIT_PM_DELIVERY_LEASE_SECONDS = 30 * 60
REDDIT_PM_DELIVERY_LOCK_TIMEOUT_MS = 1000
REDDIT_PM_DELIVERY_STATEMENT_TIMEOUT_MS = 10 * 1000
REDDIT_PM_DELIVERY_IDLE_TRANSACTION_TIMEOUT_MS = 30 * 1000
REDDIT_PM_PRODUCER_MODE_ENV = "REDDIT_PM_PRODUCER_MODE"
REDDIT_PM_PRODUCER_MODE_LEGACY = "legacy_queue_aware"
REDDIT_PM_PRODUCER_MODE_ENQUEUE = "enqueue"


def getRedditPmProducerMode():
    value = os.environ.get(REDDIT_PM_PRODUCER_MODE_ENV, "").strip().lower()
    if value == REDDIT_PM_PRODUCER_MODE_ENQUEUE:
        return REDDIT_PM_PRODUCER_MODE_ENQUEUE
    return REDDIT_PM_PRODUCER_MODE_LEGACY


def getEmailDeliveryDate():
    return datetime.datetime.now(ZoneInfo(EMAIL_DELIVERY_ZONE)).date()









OS_COMMENTS_INDEX = "comments2"
OS_POSTS_INDEX = "posts2"

open_search_host = os.environ.get("OS_HOST", "localhost")
open_search_port = os.environ.get("OS_PORT", "9200")
open_search_auth = (os.environ.get("OS_USER", ""), os.environ.get("OS_PASSWORD", ""))

summarybot_dbname = os.environ.get("RRDB_NAME", "subredditsummarybot")
summarybot_port = int(os.environ.get("RRDB_PORT", 5432))
summarybot_user = os.environ.get("RRDB_USER", "")
summarybot_password = os.environ.get("RRDB_PASSWORD", "")
summarybot_host = os.environ.get("RRDB_HOST", "localhost")

EMAIL_USERNAME = os.environ.get("EMAIL_USERNAME", "")
EMAIL_WORD = os.environ.get("EMAIL_APP_PASSWORD", "")


def getBaseUrl():
    return os.environ.get("SUMMARYBOT_BASE_URL", "http://localhost:8080").rstrip("/")


def getSupportMessage():
    """Omit support advertising unless a bare subreddit name is configured."""
    subreddit = os.environ.get("SUMMARYBOT_SUPPORT_SUBREDDIT", "")
    if re.fullmatch(r"[A-Za-z0-9_]{3,21}", subreddit) is None:
        return ""
    return f"Make a post to /r/{subreddit} for questions or feedback."


def isVps():
    return os.environ.get("ENV") == "vps"


roundup_message_subject_regex = r"your \S{3,4}ly \/r\/(\w+)"
ROUNDUP_MESSAGE_SUBJECT_PATTERN = re.compile(roundup_message_subject_regex, re.IGNORECASE)
ROUNDUP_SUBJECT = "Your roundups are ready"
ROUNDUP_SUBJECT_SINGULAR = "Your roundup is ready"

BETA_MESSAGE = "Website for editing roundup configurations"
DB_ERROR_WAIT_TIME = 60 * 5
DUMP_POST_ID = os.environ.get("SUMMARYBOT_DUMP_POST_ID", "")

OFFICIAL_PREMADE_FOLDER = "official_premade_configs"
UNOFFICIAL_PREMADE_FOLDER = "unofficial_premade_config"
BASE_PATH = os.path.join(os.path.abspath(os.path.expanduser(os.environ.get("SUMMARYBOT_BASE_PATH", os.path.join(os.path.dirname(__file__), "..", "..")))), "")
LOGS_PATH = BASE_PATH + "logs/"
PREMADES_PATH = BASE_PATH + OFFICIAL_PREMADE_FOLDER
UNOFFICIAL_PREMADES_PATH = BASE_PATH + UNOFFICIAL_PREMADE_FOLDER

REMOVED_SUBMISSION_SCORE = -50
REDDIT_CHARACTER_LIMIT = 10000
DAILY_MAIL_SUBJECT = "Your Daily /r/{0} Roundup for {1}"
WEEKLY_MAIL_SUBJECT = "Your Weekly /r/{0} Roundup for the week of {1}"
MONTHLY_MAIL_SUBJECT = "Your Monthly /r/{0} Roundup for the dates {1}"

REDDIT_COMMENT_PREFIX = "t1_"
REDDIT_SUBMISSION_PREFIX = "t3_"

MORE_JSON_CONTEXT = "more JSON context"
CONFIG_EXCEPTION_REASON = "REASON"
CONFIG_ERROR_CATEGORY_INVALID_NAME = "Invalid category name"

CONFIG_ERROR_COULDNT_MAKE_CATEGORY = "Couldn't create category: [{0}]"
CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT = "Couldn't create config for subreddit: [{0}]"
CONFIG_ERROR_COULDNT_MAKE_USER_CONFIG = "Couldn't create config for user"
CONFIG_ERROR_COULDNT_MAKE_MATCHER = "Couldn't create matcher"
CONFIG_ERROR_CATEGORY_DOESNT_EXIST = "One or more categories don't exist"
CONFIG_ERROR_LIST_NOT_DICT = "{0} should be a list [] not a dict {{}}"

CONFIG_ERROR_OFFENDING_JSON = "Offending JSON"
CONFIG_ERROR_MALFORMED_CATEGORY = "Malformed categories. Check the category examples in this project's documentation."

MATCHER_TYPE = "matcher_type"
KEYWORD_TYPE = "keyword_type"

RR_USER_CONFIG_TABLE = "rruser_config"
MESSAGE_INFO_TABLE = "message_info"
SENT_MESSAGES_TABLE = "sent_messages"
CATEGORY_TABLE = "category"
MATCHER_TABLE = "matcher"
KEYWORD_CATEGORY_TABLE = "keyword_category"
IGNORED_USERS_TABLE = "ignored_users"
CONFIG_TABLE = "config"
MODERATOR_CONFIG_TABLE = "moderator_config"
RECURRING_POSTS_TABLE = "recurring_posts"
CHAT_TABLE = "chat"
NUM_EDITS_TABLE = "num_edits"
INGESTED_POST_STATUS_TABLE = "ingested_post_status"
EMAIL_ACCOUNTS_TABLE = "email_accounts"
REDDIT_ACCOUNTS_TABLE = "reddit_accounts"
REDDIT_SUBSCRIPTIONS_TABLE = "reddit_subscribed"
EMAIL_CONFIRMATION_CODE_TABLE = "email_confirmation_code"
PASSWORD_RESET_CODE_TABLE = "password_reset_code"
OAUTH_STATE_TABLE = "oauth_state"
RR_USER_TABLE = "rruser"
LAST_INGESTED_TIMESTAMP_TABLE = "last_ingested_timestamp"


JSON_MAIL_FREQUENCY = "frequency"
JSON_MAIL_TIME = "mail_time"
JSON_NAME_OF_SUBREDDIT = "subreddit"
JSON_SUBREDDITS_OBE = "subreddits"
JSON_PREMADE_NAME = "premade_name"
JSON_CATEGORIES = "categories"
JSON_RECURRING_POST_TYPE = "type"
JSON_DAY_TO_POST = "day_to_post"
JSON_DELIVERY_METHOD = "delivery_method"
JSON_USERNAME = "username"

JSON_REPLY_THREAD_TITLE = "reply_thread_title"
JSON_REPLY_THREAD_AUTHOR = "reply_thread_author"
JSON_CREATE_THREAD_TITLE = "submission_title"
JSON_CREATE_THREAD_TIME = "submission_time"
JSON_CREATE_THREAD_FLAIR = "submission_flair"
JSON_USE_FLAIR_TEMPLATE = "use_flair_template"
JSON_NAME_OF_CATEGORY = "name"
JSON_CATEGORY_ID = "id"
JSON_CONFIG_ID = "id"
JSON_CATEGORY_CONFIG_ID = "config_id"
JSON_CATEGORY_TITLE = "title"
JSON_CATEGORY_LINK = "link"
JSON_CATEGORY_FLAIR = "flair"
JSON_CATEGORY_SELFTEXT = "selftext"
JSON_CATEGORY_COMMENTTEXT = "comment"
JSON_MATCHERS = "matchers"
JSON_MATCHER_CATEGORY_STRING = "category"
JSON_MATCHER_DISPLAY_NAME = "display_name"
JSON_MATCHER_MIN_UPVOTES = "upvotes"
JSON_MATCHER_MIN_AWARDS = "awards"
JSON_MATCHER_TYPE = "type"
JSON_MATCHER_LIMIT = "limit"
JSON_MATCHER_SORT = "sort"
JSON_MATCHER_PRIORITY = "priority"
JSON_MATCHER_DISPLAY_FLAIR = "display_flair"

PREMADE_USERNAME = "{0}_PREMADEUSERNAME_DEFINITELYUNIQUE"
FIND_PREMADE_IGNORECASE = "%premadeusername_definitelyunique%"
REDDIT_ROUNDUP_USERNAME_PREFIX = "REDDIT_ROUNDUP_USERNAME_PREFIX_"
FIND_REDDIT_ROUNDUP_USERNAME_IGNORECASE = "reddit_roundup_username_prefix%"

COMBO_USERNAME = "COMBOUSERNAME_DEFINITELYUNIQUE"
TYPE_ALL_USERNAME = "ALLUSERNAME_DEFINITELYUNIQUE"
COMBO_CATEGORY_NAME = "COMBO"
TYPE_ALL_CATEGORY_NAME = "ALL"
COMBO_CATEGORY_CATEGORY_ID_VALUE = -1
TYPE_ALL_CATEGORY_ID_VALUE = -2

MIN_UPVOTES_ALL = 100
MIN_UPVOTES_CATEGORY = 1

CATEGORY_NAME_MAX_LENGTH = 100
COMBO_CATEGORY_MAX_LENGTH = 300

STOCKS_SUBREDDIT_NAME = "stocks"
NFL_SUBREDDIT_NAME = "nfl"
HIPHOPHEADS_SUBREDDIT_NAME = "hiphopheads"
HOCKEY_SUBREDDIT_NAME = "hockey"
WORLDNEWS_SUBREDDIT_NAME = "worldnews"

HIPHOPHEADS_CONFIG_NAME = HIPHOPHEADS_SUBREDDIT_NAME
NFL_CONFIG_NAME = NFL_SUBREDDIT_NAME
STOCKS_CONFIG_NAME = STOCKS_SUBREDDIT_NAME
HOCKEY_CONFIG_NAME = HOCKEY_SUBREDDIT_NAME
WORLDNEWS_CONFIG_NAME = WORLDNEWS_SUBREDDIT_NAME







SUMMARYBOT_CLIENT_ID = os.environ.get("SUMMARYBOT_CLIENT_ID", "")
SUMMARYBOT_CLIENT_SECRET = os.environ.get("SUMMARYBOT_CLIENT_SECRET", "")
SUMMARY_BOT_PASSWORD = os.environ.get("SUMMARYBOT_PASSWORD", "")
SUMMARYBOT_USER_AGENT = os.environ.get("SUMMARYBOT_USER_AGENT", "summarybot/1.0")
SUMMARY_BOT_USERNAME = os.environ.get("SUMMARYBOT_USERNAME", "")














class RoundupTable:
    def __init__(self):
        pass
    TABLE_NAME = "roundup"

    ID_COLUMN = "id"
    CONFIG_ID_COLUMN = "config_id"
    DATE_COLUMN = "date"
    USER_COLUMN = "username"
    SUBREDDIT_COLUMN = "subreddit"
    STATUS_COLUMN = "status"
    FREQUENCY_COLUMN = "frequency"
    COMPLETED_AT_COLUMN = "completed_at"
    DELIVERY_CONFIG_ID_COLUMN = "delivery_config_id"


class RoundupPostsTable:
    def __init__(self):
        pass

    TABLE_NAME = "roundup_posts"
    ROUNDUP_ID_COLUMN = "roundup_id"
    POST_ID_COLUMN = "post_id"
    COMMENT_ID_COLUMN = "comment_id"
    MATCHER_ID_COLUMN = "matcher_id"
    NEED_INFO_COLUMN = "need_more_info"


class LastIngestedTimestamp:
    def __init__(self):
        pass

    SUBREDDIT_COLUMN = "subreddit"
    COMMENT_TIMESTAMP_COLUMN = "comment_timestamp"
    POST_TIMESTAMP_COLUMN = "post_timestamp"


class RRUser:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    EMAIL_COLUMN = "email"
    ENABLED_COLUMN = "enabled"
    IS_EMAIL_VERIFIED_COLUMN = "is_email_verified"
    PASSWORD_COLUMN = "password"
    PROVIDER_UNIQUE_ID_COLUMN = "provider_unique_id"
    TOKEN_EXPIRED_COLUMN = "token_expired"
    USERNAME_COLUMN = "username"


class OauthState:
    def __init__(self):
        pass

    USER_ID_COLUMN = "user_id"
    STATE_COLUMN = "state"


class EmailConfirmationCode:
    def __init__(self):
        pass

    USER_ID_COLUMN = "user_id"
    CONFIRMATION_CODE_COLUMN = "code"
    EMAIL_COLUMN = "email"
    TIMESTAMP_COLUMN = "timestamp"


class PasswordResetCode:
    def __init__(self):
        pass

    USER_ID_COLUMN = "user_id"
    CODE_COLUMN = "code"
    TIMESTAMP_COLUMN = "timestamp"


class EmailAccounts:
    def __init__(self):
        pass

    ACCOUNT_TYPE_COLUMN = "account_type"
    IS_VERIFIED_COLUMN = "is_verified"
    USERNAME_COLUMN = "username"
    USER_ID_COLUMN = "user_id"


class RedditAccounts:
    def __init__(self):
        pass

    ACCOUNT_TYPE_COLUMN = "account_type"
    IS_VERIFIED_COLUMN = "is_verified"
    USERNAME_COLUMN = "username"
    USER_ID_COLUMN = "user_id"
    ERROR_COLUMN = "error"


class RedditSubscriptions:
    def __init__(self):
        pass

    REDDIT_ID_COLUMN = "reddit_id"
    SUBREDDIT_ID_COLUMN = "sub_id"


class IngestedPostStatus:
    def __init__(self):
        pass

    SUBREDDIT_COLUMN = "subreddit"
    DATE_COLUMN = "date"
    COMMENTS_COLUMN = "comments"


class ChatTable:
    def __init__(self):
        pass

    USERNAME_COLUMN = "username"
    TEXT_COLUMN = "text"
    TIMESTAMP_COLUMN = "timestamp"


class ConfigTable:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    SUBREDDIT_COLUMN = "subreddit"
    DAY_TO_POST_COLUMN = "day_to_post"
    ENABLED_COLUMN = "enabled"

    USERNAME_COLUMN = "username"
    MAIL_TIME_COLUMN = "mailtime"
    LAST_UPDATED_COLUMN = "last_updated"
    MAIL_FREQUENCY_COLUMN = "mail_frequency"


class RRUserIdUserConfigTable:
    def __init__(self):
        pass

    RR_USER_ID_COLUMN = "rruser_id"
    CONFIG_ID_COLUMN = "config_id"


class ModeratorConfigTable:
    def __init__(self):
        pass

    CONFIG_ID_COLUMN = "config_id"
    SUBREDDIT_COLUMN = "subreddit"
    TYPE_COLUMN = "type"
    REPLY_THREAD_TITLE_COLUMN = "reply_thread_title"
    REPLY_THREAD_AUTHOR_COLUMN = "reply_thread_author"
    CREATE_SUBMISSION_TITLE_COLUMN = "created_submission_title"
    CREATE_SUBMISSION_TIME_COLUMN = "created_submission_time"
    CREATE_SUBMISSION_FLAIR_COLUMN = "created_submission_flair"
    USE_FLAIR_TEMPLATE_COLUMN = "use_flair_template"


class MatcherTable:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    CATEGORY_ID_COLUMN = "category_id"
    CATEGORY_COMBO_COLUMN = "category_combo"
    MIN_UPVOTES_COLUMN = "min_upvotes"
    CONFIG_ID_COLUMN = "config_id"
    PRIORITY_COLUMN = "priority"
    NICKNAME_COLUMN = JSON_MATCHER_DISPLAY_NAME
    SORT_COLUMN = "sort"
    LIMIT_COLUMN = "post_limit"
    TYPE_COLUMN = "matcher_type"
    DISPLAY_FLAIR_COLUMN = "display_flair"


class CategoryTable:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    CATEGORY_NAME = "category_name"
    USER_COLUMN = "username"
    CONFIG_ID = "config_id"


class KeywordCategoryTable:
    def __init__(self):
        pass

    WORD_COLUMN = "word"
    CATEGORY_ID_COLUMN = "category_id"
    KEYWORD_TYPE_COLUMN = "keyword_type"


class RecurringPostsTable:
    def __init__(self):
        pass

    PERMALINK_COLUMN = "permalink"
    SUBREDDIT_COLUMN = "subreddit"
    DATE_COLUMN = "date"
    TIMESTAMP_COLUMN = "timestamp"
    POST_ID_COLUMN = "post_id"


class IgnoredUsersTable:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    USERNAME_COLUMN = "username"


class NumEditsTable:
    def __init__(self):
        pass

    USERNAME_COLUMN = "username"
    JSON_EDITS_COLUMN = "json"
    SIMPLE_EDITS_COLUMN = "simple"
    PREMADE_EDITS_COLUMN = "premade"
    REDDIT_ROUNDUP_EDITS_COLUMN = "reddit_roundup"


class SentMessageTable:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    USER_COLUMN = "username"
    TIMESTAMP_COLUMN = "timestamp"
    DATE_STRING_COLUMN = "date"
    SUBJECT_COLUMN = "subject"


class MessageInfoTable:
    def __init__(self):
        pass

    ID_COLUMN = "id"
    USER_COLUMN = "username"
    SUBJECT_COLUMN = "subject"
    SUBREDDIT_COLUMN = "subreddit"
    TIMESTAMP_COLUMN = "timestamp"
    DATE_COLUMN = "date"




class RoundupStatus(Enum):
    GOOD = "good" # we sent them a message
    SUPER_GOOD = "super_good" # we sent them a message linking to the webstie
    EMPTY = "empty"
    POSTED = "posted"
    USER_NO_EXIST = "noexist"
    WHITELIST = "whitelist"
    INVALID_USER = "invalid_user"


class MailFrequency(Enum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"

    def getMailSubject(self):
        if self == MailFrequency.DAILY:
            return DAILY_MAIL_SUBJECT
        if self == MailFrequency.WEEKLY:
            return WEEKLY_MAIL_SUBJECT
        if self == MailFrequency.MONTHLY:
            return MONTHLY_MAIL_SUBJECT

    def getNumDays(self):
        if self == MailFrequency.DAILY:
            return 1
        if self == MailFrequency.WEEKLY:
            return 7
        if self == MailFrequency.MONTHLY:
            return 31

    def getAppropriateDayToPost(self):
        if self == MailFrequency.DAILY:
            return DayToPost.DAILY
        if self == MailFrequency.WEEKLY:
            return DayToPost.get_today()
        if self == MailFrequency.MONTHLY:
            return DayToPost.FIRST_OF_MONTH \
                if datetime.datetime.today().day > 15 \
                else DayToPost.FIFTEENTH_OF_MONTH


class DayToPost(Enum):
    DAILY = "daily"
    SUNDAY = "sunday"
    MONDAY = "monday"
    TUESDAY = "tuesday"
    WEDNESDAY = "wednesday"
    THURSDAY = "thursday"
    FRIDAY = "friday"
    SATURDAY = "saturday"
    FIRST_OF_MONTH = "first"
    FIFTEENTH_OF_MONTH = "fifteenth"

    def __str__(self):
        return self.value

    def __eq__(self, other):
        return str(self) == str(other)

    def getFrequency(self):
        if self.value == DayToPost.DAILY:
            return MailFrequency.DAILY
        elif self.value in self.daysOfWeek():
            return MailFrequency.WEEKLY
        else:
            return MailFrequency.MONTHLY

    @staticmethod
    def daysOfWeek():
        return [DayToPost.SUNDAY, DayToPost.MONDAY, DayToPost.TUESDAY, DayToPost.WEDNESDAY,
                DayToPost.THURSDAY, DayToPost.FRIDAY, DayToPost.SATURDAY]

    @staticmethod
    def values():
        return [DayToPost.DAILY, DayToPost.SUNDAY, DayToPost.MONDAY, DayToPost.TUESDAY, DayToPost.WEDNESDAY,
                DayToPost.THURSDAY, DayToPost.FRIDAY, DayToPost.SATURDAY]

    @classmethod
    def get_today(cls):
        today = datetime.datetime.today()
        weekday = calendar.day_name[today.weekday()]
        return cls(weekday.lower())


class KeywordType:
    OR = "or"
    AND = "and"
    NOT = "not"
    LINK = "link"
    TITLE = "title"
    FLAIR = "flair"
    SELFTEXT = "selftext"
    COMMENT = "comment"

    def __init__(self):
        pass


class WarningLevel:
    WARN = "Warning"
    INFO = "Info"

    def __init__(self, str_val):
        if not str_val == self.WARN and not str_val == self.INFO:
            raise Exception("Invalid argument given to WarningLevel constructor")
        self.val = str_val

    def __str__(self):
        return self.val

    def __eq__(self, other):
        return str(self) == str(other)


class DeliveryMethod:
    REDDIT = "REDDIT"
    EMAIL = "EMAIL"

    def __init__(self, str_val):
        if not str_val == self.REDDIT and not str_val == self.EMAIL:
            raise config_exception.ConfigException(msg="Invalid delivery medium type")
        self.val = str_val

    def toInt(self):
        if self == DeliveryMethod.REDDIT:
            return 0
        elif self == DeliveryMethod.EMAIL:
            return 1

    @staticmethod
    def fromInt(int_arg):
        if int_arg == 0:
            return DeliveryMethod.REDDIT
        elif int_arg == 1:
            return DeliveryMethod.EMAIL
        raise Exception("Invalid delivery method")

    def __str__(self):
        return self.val

    def __eq__(self, other):
        return str(self) == str(other)


class RecurringPostType:
    COMMENT = "comment"
    SUBMISSION = "submission"

    def __init__(self, str_val):
        if not str_val == self.COMMENT and not str_val == self.SUBMISSION:
            raise Exception("Invalid argument given to RecurringPostType constructor")
        self.val = str_val

    def __str__(self):
        return self.val

    def __eq__(self, other):
        return str(self) == str(other)


class MatcherType:
    COMMENT = "comment"
    POST = "post"

    def __init__(self, str_val):
        if not str_val == self.COMMENT and not str_val == self.POST:
            raise config_exception.ConfigException(msg="Invalid matcher type")
        self.val = str_val

    def __str__(self):
        return self.val

    def __eq__(self, other):
        return str(self) == str(other)


JSON_MATCHER_SORT_COMMENTS = "comments"
JSON_MATCHER_SORT_CONTROVERSIAL = "controversial"
JSON_MATCHER_SORT_UPVOTES = "upvotes"
JSON_MATCHER_SORT_AWARDS = "awards"
JSON_MATCHER_SORT_BEST = "best"


class MatcherSort:
    """
    Enum for the available sort options for matchers
    """
    COMMENTS = JSON_MATCHER_SORT_COMMENTS
    UPVOTES = JSON_MATCHER_SORT_UPVOTES
    CONTROVERSIAL = JSON_MATCHER_SORT_CONTROVERSIAL
    AWARDS = JSON_MATCHER_SORT_AWARDS
    BEST = JSON_MATCHER_SORT_BEST

    def __init__(self, str_val):
        if str_val not in [self.COMMENTS, self.UPVOTES, self.CONTROVERSIAL, self.AWARDS, self.BEST]:
            raise config_exception.ConfigException(msg="")
        self.val = str_val

    def __str__(self):
        return self.val

    def __eq__(self, other):
        return str(self) == str(other)


SELECT_FIELDS_FOR_USER_CONFIG = (f"SELECT c.id, c.{ConfigTable.USERNAME_COLUMN}, c.{ConfigTable.MAIL_FREQUENCY_COLUMN}, "
                                 f"c.{ConfigTable.MAIL_TIME_COLUMN}, c.{ConfigTable.SUBREDDIT_COLUMN}, "
                                 f"c.{ConfigTable.DAY_TO_POST_COLUMN}, rr.delivery "
                                 f"FROM {CONFIG_TABLE} c "
                                 f"LEFT OUTER JOIN {RR_USER_CONFIG_TABLE} uc on c.id = uc.config_id "
                                 f"LEFT OUTER JOIN {RR_USER_TABLE} rr on uc.rruser_id = rr.id ")

SELECT_FIELDS_FOR_MODERATOR_CONFIG = f"SELECT c.id, c.{ConfigTable.DAY_TO_POST_COLUMN}, " \
                                     f"c.{ConfigTable.MAIL_FREQUENCY_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.TYPE_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.REPLY_THREAD_TITLE_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.REPLY_THREAD_AUTHOR_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.CREATE_SUBMISSION_TITLE_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.CREATE_SUBMISSION_TIME_COLUMN}, " \
                                     f"c.{ConfigTable.SUBREDDIT_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.SUBREDDIT_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.CREATE_SUBMISSION_FLAIR_COLUMN}, " \
                                     f"mc.{ModeratorConfigTable.USE_FLAIR_TEMPLATE_COLUMN} " \
                                     f"FROM {CONFIG_TABLE} c " \
                                     f"INNER JOIN {MODERATOR_CONFIG_TABLE} mc " \
                                     f"ON mc.{ModeratorConfigTable.CONFIG_ID_COLUMN} = c.id "

REPLY_TEMPLATE = """
    {{
      "subreddit": "{0}",
      "day_to_post": "{1}",
      "type": "comment",
      "reply_thread_title": "{2}",
      "reply_thread_author": "AutoModerator",
      "categories": [],
      "matchers": [
        {{
          "display_name": "Top {3} Posts",
          "limit": {3}
        }},
        {{
          "display_name": "Top {4} Most Commented",
          "sort": "comments",
          "limit": {4}
        }}
      ]
    }}
"""

SUBMISSION_TEMPLATE = """
    {{
      "subreddit": "{0}",
      "day_to_post": "{1}",
      "submission_title": "Your weekly /r/{0} roundup",
      "submission_time": {2},
      "categories": [],
      "matchers": [
        {{
          "display_name": "Top {3} Posts",
          "limit": {3}
        }},
        {{
          "display_name": "Top {4} Most Commented",
          "sort": "comments",
          "limit": {4}
        }}
      ]
    }}
"""

OPERATOR_REDDIT_USERNAME = os.environ.get("OPERATOR_REDDIT_USERNAME", "")
REDDIT_TEST_RECIPIENTS = tuple(name.strip() for name in os.environ.get("REDDIT_TEST_RECIPIENTS", "").split(",") if name.strip())

SUMMARYBOT_DELIVERY_USERNAME = os.environ.get("SUMMARYBOT_DELIVERY_USERNAME", "summarybot-delivery")
