import logging
import re

from config_util import config_util
from reddit.reply_warnings import addToReplyMessage
from util.config_exception import ConfigException
from util.logging.log import logMessage
from util import Const


class Config:
    """
    A configuration for a subreddit
    """

    def __init__(self, sub, day_to_post, frequency, post_type, db_id=None):

        sub = sub.replace("/r/", "").replace("r/", "")
        self.subreddit = sub
        self.config_id = db_id
        self.post_type = post_type
        if type(day_to_post) is Const.DayToPost:
            self.day_to_post = day_to_post
        else:
            self.day_to_post = Const.DayToPost(day_to_post)

        if not frequency:
            frequency = day_to_post.getFrequency()

        if type(frequency) is Const.MailFrequency:
            self.frequency = frequency
        else:
            self.frequency = Const.MailFrequency(frequency)

    def __str__(self):
        return "config for /r/{0}".format(self.subreddit)

    def to_json(self):
        """
        Creates a json representation of this config object
        :return:
        """
        json_dict = {Const.JSON_NAME_OF_SUBREDDIT: self.subreddit,
                     Const.JSON_DAY_TO_POST: self.day_to_post,
                     Const.JSON_MAIL_FREQUENCY: self.frequency.value,
                     Const.JSON_RECURRING_POST_TYPE: self.post_type}

        return json_dict


class UserConfig(Config):
    def __init__(self, username, mail_frequency: Const.MailFrequency, mail_time, sub, day_to_post, config_id,
                 delivery_method=Const.DeliveryMethod.REDDIT):
        if day_to_post is None:
            day_to_post = mail_frequency.getAppropriateDayToPost()
        super().__init__(sub=sub, day_to_post=day_to_post, frequency=mail_frequency, post_type=None, db_id=config_id)
        try:
            self.mail_time = int(mail_time)
            if self.mail_time > 23:
                self.mail_time = 23
            if self.mail_time < 0:
                self.mail_time = 0
        except Exception:
            self.mail_time = 7

        self.delivery_method = delivery_method
        if not self.delivery_method:
            self.delivery_method = 'REDDIT'
        self.is_special = False
        self.username = username
        if username is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT, reason="Username missing")

    def __str__(self):
        return "{0}'s config for /r/{1}".format(self.username, self.subreddit)

    @classmethod
    def from_db(cls, db_cursor):
        config_id = db_cursor[0]
        username = db_cursor[1]
        mail_frequency = db_cursor[2]
        mail_time = db_cursor[3]
        subreddit = db_cursor[4]
        day_to_post = db_cursor[5]
        delivery_method = db_cursor[6]

        return cls(username=username, mail_frequency=mail_frequency, mail_time=mail_time, sub=subreddit,
                   day_to_post=day_to_post, config_id=config_id, delivery_method=delivery_method)

    @classmethod
    def from_json(cls, config_json, username):
        logMessage("Constructing UserSubConfig obj from json. username: {0}, json: {1}"
                   .format(username, config_json), logging.DEBUG)
        sub_name = config_json[Const.JSON_NAME_OF_SUBREDDIT]
        if username is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT.format(sub_name),
                                  reason="No username given")

        mf = config_json[Const.JSON_MAIL_FREQUENCY]
        frequency = Const.MailFrequency(mf)
        try:
            mail_time = config_json[Const.JSON_MAIL_TIME]
        except KeyError:
            mail_time = 7
        except ConfigException:
            mail_time = 7

        day_to_post = None
        try:
            day_to_post = Const.DayToPost(config_json[Const.JSON_DAY_TO_POST])
        except KeyError:
            pass
        except ValueError:
            pass

        try:
            return cls(username=username, mail_frequency=frequency, mail_time=mail_time, sub=sub_name,
                       day_to_post=day_to_post, config_id=None)
        except ConfigException as e:
            e.offending_json = config_json
            raise e

    def to_json(self):
        """
        Creates a json representation of this config object
        :return:
        """
        json_dict = {Const.JSON_NAME_OF_SUBREDDIT: self.subreddit,
                     Const.JSON_MAIL_FREQUENCY: self.frequency.value,
                     Const.JSON_MAIL_TIME: self.mail_time,
                     Const.JSON_DAY_TO_POST: self.day_to_post.value,
                     Const.JSON_CONFIG_ID: self.config_id,
                     Const.JSON_DELIVERY_METHOD: self.delivery_method,
                     Const.JSON_USERNAME: self.username}
        return json_dict


class ModeratorConfig(Config):
    def __init__(self, premade_name, subreddit, day_to_post, post_type,
                 reply_thread_title, reply_thread_author, create_thread_title, frequency, create_thread_time,
                 config_id, create_thread_flair, use_flair_template):

        super().__init__(sub=subreddit, day_to_post=day_to_post, frequency=frequency, post_type=post_type)
        self.premade_name = premade_name
        self.username = Const.PREMADE_USERNAME.format(premade_name)
        self.day_to_post = day_to_post
        self.post_type = post_type
        self.reply_thread_title = reply_thread_title
        self.reply_thread_author = reply_thread_author
        self.create_thread_title = create_thread_title
        self.create_thread_flair = create_thread_flair
        self.use_flair_template = use_flair_template
        self.create_thread_time = create_thread_time
        self.verify_recurring_post_type(reply_thread_title, create_thread_title, create_thread_time, subreddit)
        self.config_id = config_id
        self.is_special = False
        self.delivery_method = Const.DeliveryMethod.REDDIT

        if post_type is None:
            if reply_thread_title is not None:
                self.post_type = Const.RecurringPostType.COMMENT
            else:
                self.post_type = Const.RecurringPostType.SUBMISSION

    @classmethod
    def from_json(cls, config_json, subreddit, premade_name, config_id):

        try:
            day_to_post = Const.DayToPost(config_json[Const.JSON_DAY_TO_POST])
        except (KeyError, ValueError):
            day_to_post = None

        try:
            frequency = int(config_json[Const.JSON_MAIL_FREQUENCY])
        except (KeyError, ValueError):
            frequency = None

        try:
            reply_thread_title = config_json[Const.JSON_REPLY_THREAD_TITLE]
        except KeyError:
            reply_thread_title = None
        try:
            reply_thread_author = config_json[Const.JSON_REPLY_THREAD_AUTHOR]
        except KeyError:
            reply_thread_author = None

        try:
            create_thread_time = config_json[Const.JSON_CREATE_THREAD_TIME]
        except KeyError:
            create_thread_time = None
        try:
            create_thread_title = config_json[Const.JSON_CREATE_THREAD_TITLE]
        except KeyError:
            create_thread_title = None
        try:
            create_thread_flair = config_json[Const.JSON_CREATE_THREAD_FLAIR]
        except KeyError:
            create_thread_flair = None
        try:
            use_flair_template = config_json[Const.JSON_USE_FLAIR_TEMPLATE]
        except KeyError:
            use_flair_template = None

        return cls(premade_name=premade_name, subreddit=subreddit, day_to_post=day_to_post,
                   post_type=None, reply_thread_title=reply_thread_title, frequency=frequency,
                   reply_thread_author=reply_thread_author, create_thread_title=create_thread_title,
                   create_thread_time=create_thread_time, config_id=config_id,
                   create_thread_flair=create_thread_flair, use_flair_template=use_flair_template)

    @classmethod
    def from_db(cls, cursor_obj):
        premade_config_id = cursor_obj[0]
        day_to_post = cursor_obj[1]
        frequency = cursor_obj[2]
        post_type = cursor_obj[3]
        reply_thread_title = cursor_obj[4]
        reply_thread_author = cursor_obj[5]
        create_thread_title = cursor_obj[6]
        create_thread_time = cursor_obj[7]
        subreddit = cursor_obj[8]
        premade_name = cursor_obj[9]
        create_thread_flair = cursor_obj[10]
        use_flair_template = cursor_obj[11]
        return cls(premade_name=premade_name, subreddit=subreddit, day_to_post=day_to_post,
                   post_type=post_type, reply_thread_title=reply_thread_title, reply_thread_author=reply_thread_author,
                   create_thread_title=create_thread_title, create_thread_time=create_thread_time,
                   config_id=premade_config_id, frequency=frequency,
                   create_thread_flair=create_thread_flair, use_flair_template=use_flair_template)

    def __str__(self):
        return "/r/{0} Moderator Config".format(self.subreddit)

    def to_json(self):
        """
        Creates a json representation of this config object
        :return:
        """
        json_dict = {Const.JSON_NAME_OF_SUBREDDIT: self.subreddit,
                     Const.JSON_MAIL_FREQUENCY: self.frequency.value,
                     Const.JSON_PREMADE_NAME: self.premade_name}

        if type(self.day_to_post) is str:
            json_dict[Const.JSON_DAY_TO_POST] = self.day_to_post
        else:
            json_dict[Const.JSON_DAY_TO_POST] = self.day_to_post.value

        if type(self.post_type) is str:
            json_dict[Const.JSON_RECURRING_POST_TYPE] = self.post_type
        else:
            json_dict[Const.JSON_RECURRING_POST_TYPE] = self.post_type.val

        if self.reply_thread_title is not None:
            json_dict[Const.JSON_REPLY_THREAD_TITLE] = self.reply_thread_title
        if self.reply_thread_author is not None:
            json_dict[Const.JSON_REPLY_THREAD_AUTHOR] = self.reply_thread_author

        if self.create_thread_title is not None:
            json_dict[Const.JSON_CREATE_THREAD_TITLE] = self.create_thread_title
        if self.create_thread_time is not None:
            json_dict[Const.JSON_CREATE_THREAD_TIME] = self.create_thread_time
        return json_dict

    @staticmethod
    def verify_recurring_post_type(reply_thread_title, create_thread_title, create_thread_time, sub):
        if reply_thread_title is None and (create_thread_title is None or create_thread_time is None):
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT.format(sub),
                                  "Must specify either <reply_thread_title> OR "
                                  "<submission_title and submission_time>")
        if reply_thread_title is not None and create_thread_time is not None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT.format(sub),
                                  "Cannot specify both reply_thread_title and create_thread_time")
        if reply_thread_title is not None and create_thread_title is not None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_SUBREDDIT.format(sub),
                                  "Cannot specify both reply_thread_title and create_thread_title")


class Matcher:

    def __init__(self, category=None, minimum_upvotes=None, matcher_id=None, category_str='', config_id=None, priority=None, nickname=None, sort=None, limit=None, matcher_type=None, display_flair=True, category_id=None):
        self.priority = priority
        self.config_id = config_id
        self.matcher_id = matcher_id
        self.category_id = category_id
        if type(category) is str:
            category = category.lower()
        self.category = category
        if category_str is not None:
            category_str = category_str.lower()
        self.category_str = category_str
        self.nickname = nickname
        if matcher_type is None:
            self.matcher_type = Const.MatcherType.POST
        else:
            self.matcher_type = matcher_type
        if sort is None:
            self.sort = Const.MatcherSort.UPVOTES
        elif type(sort) is Const.MatcherSort:
            self.sort = sort
        else:
            self.sort = Const.MatcherSort(sort)
        self.limit = None if limit is None else int(limit)
        self.minimum_upvotes = None if minimum_upvotes is None else int(minimum_upvotes)
        self.display_flair = display_flair
        if self.minimum_upvotes is None and self.limit is None:
            addToReplyMessage("Neither 'upvotes' nor 'limit' were given for matcher [{0}]. Defaulting to a limit of 5".format(self.get_title()), Const.WarningLevel.INFO)
            self.limit = 5

    def __str__(self):
        s = ''
        if self.category is None:
            s += self.get_title()
        else:
            s += str(self.category)
        if self.minimum_upvotes is not None:
            s += ', min_upvotes: ' + str(self.minimum_upvotes)
        else:
            s += ', limit: ' + str(self.limit)
        return s

    @classmethod
    def from_json(cls, matcher_json, config_id):
        logMessage('Constructing matcher from json. json: {0}, config id: {1}'.format(matcher_json, config_id), logging.DEBUG)
        try:
            category = matcher_json[Const.JSON_MATCHER_CATEGORY_STRING].replace('@', '_')
        except KeyError:
            category = None
        try:
            if 'nickname' in matcher_json:
                nickname = matcher_json['nickname']
            else:
                nickname = matcher_json[Const.JSON_MATCHER_DISPLAY_NAME]
        except KeyError:
            nickname = None
        sort_type = Const.MatcherSort.UPVOTES
        try:
            sort_type = matcher_json[Const.JSON_MATCHER_SORT]
        except KeyError:
            pass
        except TypeError:
            pass
        try:
            limit = int(matcher_json[Const.JSON_MATCHER_LIMIT])
        except KeyError:
            limit = None
        try:
            priority = int(matcher_json[Const.JSON_MATCHER_PRIORITY])
        except KeyError:
            priority = None
        try:
            matcher_id = matcher_json['id']
        except KeyError:
            matcher_id = None
        minimum_upvotes = None
        try:
            if 'minimum_upvotes' in matcher_json:
                minimum_upvotes = int(matcher_json['minimum_upvotes'])
            else:
                minimum_upvotes = int(matcher_json[Const.JSON_MATCHER_MIN_UPVOTES])
        except KeyError:
            pass
        if Const.JSON_MATCHER_TYPE in matcher_json:
            reddit_obj_type = matcher_json[Const.JSON_MATCHER_TYPE]
        else:
            reddit_obj_type = None
        if reddit_obj_type == 'comments' or reddit_obj_type == 'comment':
            reddit_obj_type = Const.MatcherType.COMMENT
        if reddit_obj_type == 'posts' or reddit_obj_type == 'post':
            reddit_obj_type = Const.MatcherType.POST
        display_flair = True if Const.JSON_MATCHER_DISPLAY_FLAIR not in matcher_json else matcher_json[Const.JSON_MATCHER_DISPLAY_FLAIR]
        try:
            return cls(category=category, minimum_upvotes=minimum_upvotes, priority=priority, nickname=nickname, config_id=config_id, sort=sort_type, limit=limit, matcher_type=reddit_obj_type, display_flair=display_flair, matcher_id=matcher_id)
        except ConfigException as e:
            e.offending_json = matcher_json
            raise e

    def get_title(self):
        if self.nickname is not None:
            return self.nickname
        elif self.category is not None:
            if type(self.category) is str:
                return self.category
            return str(self.category.name)
        else:
            return self.category_str

    def getRoundupTextForEmail(self, internal_text):
        if self.matcher_type == Const.MatcherType.COMMENT:
            table_header = f'<th>score</th><th>title & link</th>'
        else:
            table_header = f'<th>score</th><th>comments</th><th>title & link</th>'
        table_header = f'<tr>{table_header}</tr>'
        return f'<h3>{self.get_title()}</h3>\n<table>{table_header}{internal_text}</table>'

    def getRoundupText(self):
        table_header = '###{0}\n\n'.format(self.get_title())
        if self.matcher_type == Const.MatcherType.COMMENT:
            if self.sort == Const.MatcherSort.AWARDS:
                table_header += '| awards | score  |  comment  |\n|--|--|--|\n'
            else:
                table_header += '| score  |  comment  |\n|--|--|\n'
        else:
            if self.sort == Const.MatcherSort.AWARDS:
                table_header += '| score/comments | awards | title & link |'
            else:
                table_header += '| score | comments | title & link |'
            table_header += '\n|--|--|--|\n'
        return table_header

    def to_json(self):
        json_dict = {}
        if self.nickname is not None:
            json_dict[Const.JSON_MATCHER_DISPLAY_NAME] = self.nickname
        if self.category is not None:
            try:
                json_dict[Const.JSON_MATCHER_CATEGORY_STRING] = self.category.name
            except AttributeError:
                json_dict[Const.JSON_MATCHER_CATEGORY_STRING] = self.category
        if self.minimum_upvotes is not None:
            json_dict[Const.JSON_MATCHER_MIN_UPVOTES] = self.minimum_upvotes
        if self.sort is not None:
            json_dict[Const.JSON_MATCHER_SORT] = self.sort.val
        if self.limit is not None:
            json_dict[Const.JSON_MATCHER_LIMIT] = self.limit
        if self.matcher_type is not None and self.matcher_type == Const.MatcherType.COMMENT:
            json_dict[Const.JSON_MATCHER_TYPE] = self.matcher_type
        if self.priority is not None:
            json_dict[Const.JSON_MATCHER_PRIORITY] = self.priority
        if self.matcher_id is not None:
            json_dict['matcher_id'] = self.matcher_id
        return json_dict

    def matches(self, strings_to_match):
        if self.category is not None:
            return self.category.keyword_matcher.matches_keyword(strings_to_match)
        return False


class Category:
    """
    Represents a category. Contains keywords for certain keyword types
    """

    def __init__(self, category_name, cat_id, keyword_match, config_id):
        self.id = cat_id
        if type(category_name) is str:
            category_name = category_name.lower()
        self.name = category_name
        self.config_id = config_id
        self.keyword_matcher = keyword_match
        if category_name is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(keyword_match),
                                  reason="Missing category name")
        if len(category_name) > Const.CATEGORY_NAME_MAX_LENGTH and config_util.isSingularCategory(category_name):
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(self.name),
                                  reason=f"That name's too long. Max length is {Const.CATEGORY_NAME_MAX_LENGTH}")

        if keyword_match is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(category_name),
                                  reason="Missing keyword matcher object")
        if not config_id and cat_id not in [Const.COMBO_CATEGORY_CATEGORY_ID_VALUE, Const.TYPE_ALL_CATEGORY_ID_VALUE] \
                and config_util.isSingularCategory(category_name):
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(category_name),
                                  reason="Missing Config id")

    def __str__(self):
        return f"name: [{self.name}]\n\tcontents: [{self.keyword_matcher}]"

    @classmethod
    def from_json(cls, category_json, config_id):
        name = category_json[Const.JSON_NAME_OF_CATEGORY].replace("@", "_")

        keyword_matcher = get_keyword_matcher_from_json(category_json)

        if keyword_matcher is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(name),
                                  reason="Category doesn't have any keywords",
                                  offending_json=category_json)

        return cls(category_name=name, cat_id=None, config_id=config_id, keyword_match=keyword_matcher)

    def to_json(self):
        json_dict = {Const.JSON_NAME_OF_CATEGORY: self.name, Const.JSON_CATEGORY_ID: self.id,
                     Const.JSON_CATEGORY_CONFIG_ID: self.config_id}
        try:
            json_dict.update(self.keyword_matcher.to_json())
        except AttributeError:
            json_dict.update(self.keyword_matcher.first.to_json())
            json_dict.update(self.keyword_matcher.second.to_json())
        return json_dict

    def is_single(self):
        return " " not in self.name


class KeywordMatch:
    def __init__(self, keyword_type):
        self.keyword_type = keyword_type
        self.category_names = []
        self.contents = []

    def matches_keyword(self, strings):
        raise ConfigException("Why did this happen? It shouldn't happen, please let me know if it does")


class KeywordIs(KeywordMatch):
    def __init__(self, keyword_type, contents, category_name):
        super().__init__(keyword_type)
        self.keyword_type = keyword_type

        if category_name is None:
            self.category_names = []
        else:
            self.category_names = [category_name]

        if type(contents) is not list:
            self.contents = [contents]
        else:
            self.contents = contents

        validate_keyword_contents(self.contents, category_name)

    def __str__(self):
        return "({0}  contains {1})".format(self.keyword_type, str(self.contents))

    def __eq__(self, other):
        return self.keyword_type == other.keyword_type and set(self.contents) == set(other.contents)

    def matches_keyword(self, strings):
        """
        Returns true if this KeywordIs object matches the keyword of its keyword_type
        :param strings: map of {keyword_type : string to match on}
        :return:
        """
        match_str = strings[self.keyword_type]
        if match_str is None:
            return False
        for keyword in self.contents:
            if keyword is None or keyword.strip() == "":
                continue
            keyword_escaped = re.escape(keyword)
            non_letter_chars_pattern = r"[^a-zA-Z]+{0}s?[^a-zA-Z]+|^{0}s?[^a-zA-Z]+|[^a-zA-Z]+{0}s?$|^{0}s?$".format(
                keyword_escaped)
            pattern = re.compile(non_letter_chars_pattern, re.IGNORECASE)

            regex_search = re.search(pattern, match_str)
            if regex_search is not None:
                return True

        return False

    def to_json(self):
        return {self.keyword_type: self.contents}


class KeywordNot(KeywordMatch):

    def __init__(self, keyword_match):
        """
        Init KeywordNot
        :param keyword_match: the KeywordMatch object to negate.
                Can be KeywordIs, KeywordAnd, or KeywordOR. It cannot be a KeywordNot
        """
        super().__init__(Const.KeywordType.NOT)
        if keyword_match.keyword_type == Const.KeywordType.NOT:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_MATCHER, reason="Can't use double negation")
        self.not_matcher = keyword_match
        self.category_names = keyword_match.category_names

    def __str__(self):
        return "NOT [{1}]".format(self.keyword_type, str(self.not_matcher))

    def matches_keyword(self, strings):
        """
        Returns true if there is not a match
        :param strings:
        :return:
        """
        match = not self.not_matcher.matches_keyword(strings)
        return match


class KeywordAnd(KeywordMatch):

    def __init__(self, first, second):
        super().__init__(Const.KeywordType.AND)
        if first is None or second is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_MATCHER,
                                  reason=Const.CONFIG_ERROR_CATEGORY_DOESNT_EXIST)
        self.first = first
        self.second = second
        self.category_names = set(first.category_names).union(set(second.category_names))

    def __eq__(self, other):
        try:
            return (self.first == other.first and self.second == other.second) \
                   or (self.first == other.second and self.second == other.first)
        except AttributeError:
            return False

    def __str__(self):
        return str(self.first) + " AND " + str(self.second)

    def matches_keyword(self, strings):
        """
        True if everything in lst1 matches AND everything in lst2 matches
        :param strings:
        :return:
        """
        return self.first.matches_keyword(strings) and self.second.matches_keyword(strings)


class KeywordOr(KeywordMatch):

    def __init__(self, first, second):
        super().__init__(Const.KeywordType.OR)
        if first is None or second is None:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_MATCHER,
                                  reason=Const.CONFIG_ERROR_CATEGORY_DOESNT_EXIST)
        self.first = first
        self.second = second
        self.category_names = set(first.category_names).union(set(second.category_names))

    def __str__(self):
        return str(self.first) + " OR " + str(self.second)

    def __eq__(self, other):
        return (self.first == other.first and self.second == other.second) \
               or (self.first == other.second and self.second == other.first)

    def to_json(self):
        json_dict = self.first.to_json()
        json_dict.update(self.second.to_json())
        return json_dict

    def matches_keyword(self, strings):
        """
        True if everything in lst1 matches OR everything in lst2 matches
        :param strings:
        :return:
        """
        return self.first.matches_keyword(strings) or self.second.matches_keyword(strings)

    @classmethod
    def from_keyword_match_lst(cls, keyword_matchers):
        """
        Attempts to OR all the given KeywordMatch objects together
        If there's only one in the list - it will be returned
        :param keyword_matchers:
        :return:
        """
        keyword_matchers = [x for x in keyword_matchers if x is not None]

        match_obj = keyword_matchers[0]

        for x in range(1, len(keyword_matchers)):
            next_matcher = keyword_matchers[x]
            match_obj = KeywordOr.combine_or_return(match_obj, next_matcher)

        return match_obj

    @classmethod
    def combine_or_return(cls, first, second):
        """
        Either combine the two given KeywordMatch objects into a KeywordOr object
        Or if one of them is None, just return the other. If they are both None raise an exception
        :param first:
        :param second:
        :return:
        """
        try:
            return cls(first, second)
        except ConfigException as e:
            if first is not None:
                return first
            if second is not None:
                return second
            raise e


def get_keyword_matcher_from_json(category_json):
    """
    Creates the KeywordMatch objects for title, flair, link, and more... ?
    :param category_json:
    :return:
    """
    logMessage("Creating KeywordMatch object from json: {0}".format(category_json))
    cat_name = category_json[Const.JSON_NAME_OF_CATEGORY]
    try:
        title = KeywordIs(Const.KeywordType.TITLE, category_json[Const.KeywordType.TITLE], cat_name)
    except KeyError:
        title = None

    try:
        flair = KeywordIs(Const.KeywordType.FLAIR, category_json[Const.KeywordType.FLAIR], cat_name)
    except KeyError:
        flair = None

    try:
        link = KeywordIs(Const.KeywordType.LINK, category_json[Const.KeywordType.LINK], cat_name)
    except KeyError:
        link = None

    try:
        selftext = KeywordIs(Const.KeywordType.SELFTEXT, category_json[Const.KeywordType.SELFTEXT], cat_name)
    except KeyError:
        selftext = None

    try:
        comment = KeywordIs(Const.KeywordType.COMMENT, category_json[Const.KeywordType.COMMENT], cat_name)
    except KeyError:
        comment = None

    try:
        keyword_or = KeywordOr.from_keyword_match_lst([title, flair, link, selftext, comment])
    except ConfigException as e:
        e.offending_json = category_json
        raise e
    return keyword_or


def validate_keyword_contents(contents, category_name):
    """
    Validates the list of keywords
    :param category_name:
    :param contents: list of keywords for a keyword matcher
    :return:
    """
    for keyword in contents:
        if len(keyword.strip()) == 0:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(category_name),
                                  reason="Cannot have an empty string as a keyword",
                                  offending_json=contents)
        if len(keyword.strip()) == 1:
            raise ConfigException(Const.CONFIG_ERROR_COULDNT_MAKE_CATEGORY.format(category_name),
                                  reason="Keywords must be at least 2 characters",
                                  offending_json=contents)
