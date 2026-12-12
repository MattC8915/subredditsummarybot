import datetime
import json
import re
import time
import unicodedata
from functools import reduce
from urllib.parse import urlparse

import praw
import prawcore
import psycopg2
import requests
from praw.models import Submission, Redditor
from prawcore import ServerError, TooManyRequests
from requests.exceptions import ConnectTimeout, ReadTimeout, RetryError

from db import db_execute as dbe
from db import message_db_helper
from db import open_search as os
from reddit import post_to_reddit
from roundup import gather_posts as gp
from util import Const
from util.Const import REDDIT_SUBMISSION_PREFIX, REDDIT_COMMENT_PREFIX, OS_COMMENTS_INDEX, OS_POSTS_INDEX
from util.logging import log
from util.logging import exception_handler as eh
from util.logging.notify import notifyError
from praw.exceptions import APIException


class Post:

    def to_json(self):
        jsn = vars(self)
        if isinstance(jsn['author'], Redditor):
            jsn['author'] = jsn['author'].name
        if 'parent_post' in jsn and (isinstance(jsn['parent_post'], praw.models.Submission) or isinstance(jsn['parent_post'], Post)):
            del jsn['parent_post']
        return jsn

    def __init__(self, reddit_id, title, permalink, url, created_utc, score, link_flair_text, num_comments, selftext, subreddit, author, last_updated=None, from_db=False, from_reddit=False, awards=None, media_embed=None, upvote_ratio=None, is_comment=False):
        self.python_mode = eh.getCurrentMode()
        self.custom_embed = None
        self.id = reddit_id
        self.title = title
        self.permalink = permalink
        self.url = url
        self.created_utc = created_utc
        self.score = score
        self.link_flair_text = link_flair_text
        self.num_comments = num_comments
        self.selftext = selftext
        self.subreddit = subreddit.lower()
        self.author = author if not isinstance(author, Redditor) else author.name
        self.last_updated = last_updated
        self.from_db = from_db
        self.from_reddit = from_reddit
        self.awards = [] if not awards else awards
        self.media_embed = media_embed
        self.upvote_ratio = upvote_ratio
        self.num_awards = reduce(lambda a, b: a + b, [a['count'] for a in awards]) if awards else 0
        self.fullname = REDDIT_SUBMISSION_PREFIX + reddit_id
        self.created_date = message_db_helper.getDateFromTimestamp(created_utc, get_datetime=True)
        self.last_updated_date = message_db_helper.getDateFromTimestamp(last_updated, get_datetime=True)
        self.is_comment = False
        if is_comment:
            self.is_top_level_comment = False
            self.parent_post = None
            self.parent_flair = None
            self.parent_score = None
            self.parent_url = None
            self.parent_title = None
            self.body = None

    def __str__(self):
        from_str = 'db' if self.from_db else 'reddit' if self.from_reddit else '??'
        type_str = 'comment' if self.is_comment else 'submission'
        return f'[{from_str}] [{type_str}] [{self.score}] {self.title}'

    def getCommentId(self):
        """
        This is only here to make it easier to persist to roundup_posts. See this method: persistMatchingPosts()
        """
        return None

    def getPostId(self):
        return self.id

    @classmethod
    def from_reddit_submission(cls, submission):
        try:
            fullname = submission.fullname
        except ServerError as e:
            log.logException(e)
            time.sleep(10)
            fullname = submission.fullname
        except AttributeError as e:
            log.logException(e, 'attribute error')
            return None
        if Const.REDDIT_SUBMISSION_PREFIX not in fullname:
            return Comment.from_reddit_submission(submission)
        score = submission.score
        data = vars(submission)
        score = Const.REMOVED_SUBMISSION_SCORE if is_post_deleted_or_removed(submission) else score
        media_embed = dict(data.get('media_embed') or {})
        try:
            if data.get('thumbnail') and data['thumbnail'] != 'default' and data.get('thumbnail_height'):
                media_embed['t_url'] = data['thumbnail']
                media_embed['t_height'] = data['thumbnail_height']
                media_embed['t_width'] = data.get('thumbnail_width')
            else:
                filtered = [res for res in data['preview']['images'][0]['resolutions'] if res['height'] > 300]
                media_embed['t_url'] = filtered[0]['url']
                media_embed['t_height'] = filtered[0]['height']
                media_embed['t_width'] = filtered[0]['width']
        except Exception as e:
            pass
        if not media_embed.get('t_url') or media_embed.get('t_url') == 'image':
            try:
                oembed = data['media']['oembed']
                media_embed['t_url'] = oembed.get('thumbnail_url')
                media_embed['t_height'] = oembed.get('thumbnail_height')
                media_embed['t_width'] = oembed.get('thumbnail_width')
            except Exception:
                pass
        to_delete = ['content', 'width', 'height', 'scrolling']
        for td in to_delete:
            if media_embed.get(td):
                del media_embed[td]
        return cls(reddit_id=data['id'], title=data['title'], permalink=data['permalink'], url=data['url'], created_utc=data['created_utc'], score=score, subreddit=str(data['subreddit']), link_flair_text=data.get('link_flair_text'), num_comments=data['num_comments'], selftext=data['selftext'], author=str(data['author']), from_reddit=True, last_updated=datetime.datetime.now().timestamp(), awards=data.get('all_awardings'), media_embed=media_embed, upvote_ratio=data.get('upvote_ratio'))

    @classmethod
    def from_json(cls, jd):
        try:
            return cls(jd['id'], jd['title'], jd['permalink'], jd['url'], jd['created_utc'], jd['score'], jd['link_flair_text'], jd['num_comments'], jd['selftext'], jd['subreddit'], jd['author'], jd['last_updated'], True, False, jd.get('awards', []), jd['media_embed'], jd['upvote_ratio'])
        except KeyError as e:
            notifyError('key error Post.from_json', str(jd))
            raise e

    @classmethod
    def from_db(cls, tuple_data):
        """
        :param tuple_data:
        :return:
        """
        reddit_id, timestamp, score, date, flair, subreddit, last_updated, author, title, link, permalink, num_comments, selftext, awards_json, awards_count, media_embed = tuple_data
        return cls(reddit_id=reddit_id, title=title, permalink=permalink, url=link, created_utc=timestamp, score=score, link_flair_text=flair, num_comments=num_comments, selftext=selftext, author=str(author), from_db=True, last_updated=last_updated, subreddit=subreddit, awards=awards_json, media_embed=media_embed)

    def shouldUpdateScore(self, only_update_day_old_posts=False):
        """
        Checks if this post's score needs to be updated from reddit
        Returns true if it's been at least an hour since score was last updated for this post, and less than a day
            since the post was made
        :return:
        """
        done_getting_updates = False
        if self.created_utc is not None and self.last_updated is not None:
            done_getting_updates = datetime.datetime.fromtimestamp(self.last_updated) - datetime.datetime.fromtimestamp(self.created_utc) >= datetime.timedelta(hours=24)
        try:
            time_since_last_update = datetime.datetime.now() - datetime.datetime.fromtimestamp(self.last_updated)
        except TypeError:
            time_since_last_update = None
        if only_update_day_old_posts:
            age_of_post = datetime.datetime.now() - datetime.datetime.fromtimestamp(self.created_utc)
            return not done_getting_updates and age_of_post >= datetime.timedelta(hours=24)
        atleast_3_hours_since_last_check = time_since_last_update is None or time_since_last_update >= datetime.timedelta(hours=3)
        return not done_getting_updates and atleast_3_hours_since_last_check

    def getAwardsString(self):
        award_map = {}
        for a in self.awards:
            name = a['name']
            if name in award_map:
                award_map[name] += 1
            else:
                award_map[name] = 1
        sorted_awards = sorted(award_map.keys(), key=lambda x: award_map[x])
        award_str = f'[{len(self.awards)}] '
        award_str += ', '.join([str(award_map[a]) + ' ' + a for a in sorted_awards])
        if len(sorted_awards) > 1:
            last_comma_index = award_str.rindex(',')
            if last_comma_index >= 50:
                award_str = award_str[:50] + '...'
        return award_str

    def getRoundupText(self, matcher, human_format=False, awards_matcher=False):
        """
        Returns this post's str for a roundup
        :return:
        """
        title = self.title
        flair = self.link_flair_text
        title = cleanCommentOrPostTextForTable(title)
        if not human_format and (self.url is not None and self.id not in self.url):
            title = f'[{title}]({self.url})'
        if matcher.display_flair and flair and flair.strip():
            flair = flair.strip()
            reg = '^\\[(.*)]$'
            match = re.search(reg, flair)
            if match:
                flair = match.group(1)
            flair = re.sub(':\\w+:', '', flair)
            if f'`[{flair}]`' not in title:
                flair = cleanCommentOrPostTextForTable(flair)
                if '#91' in title:
                    title = unicodedata.normalize('NFC', title).encode('utf8', 'ignore').decode('utf8').replace('“', '"').replace('”', '"').strip()
                title = f'`[{flair}]` {title}'
        roundup_text = ''
        if human_format:
            title = title.replace('"', "'")
            return (self.score, self.num_comments, f'"{title[:160]}"', urlparse(self.url).netloc)
        elif matcher.sort == Const.MatcherSort.AWARDS:
            award_str = self.getAwardsString()
            roundup_text = f'| [{self.score:,} - {self.num_comments:,} comments]({self.permalink}) | {award_str}  | {title}|'
        else:
            try:
                roundup_text = f'| {self.score:,}  | [{self.num_comments:,} comments]({self.permalink})  | {title}|'
            except Exception as e:
                print('here')
        roundup_text += '\n'
        return roundup_text


class Comment(Post):

    def __init__(self, comment_id, score, body, post_id, permalink, created_utc, author, is_top_level, subreddit, last_updated, parent_post=None, from_db=False, from_reddit=False, awards=None, parent_title=None, parent_flair=None, parent_score=None, parent_url=None):
        super().__init__(reddit_id=comment_id, title=None, permalink=permalink, url=None, created_utc=created_utc, score=score, link_flair_text=None, num_comments=None, selftext=None, subreddit=subreddit, author=author, last_updated=last_updated, from_db=from_db, from_reddit=from_reddit, awards=awards, is_comment=True)
        self.body = body
        self.parent_post_id = post_id
        self.parent_post = parent_post
        self.permalink = self.permalink + '?context=5' if '?context=' not in self.permalink else self.permalink
        self.is_top_level_comment = is_top_level
        self.is_comment = True
        self.parent_title = parent_title
        self.parent_flair = parent_flair
        self.parent_score = parent_score
        self.parent_url = parent_url
        self.fullname = REDDIT_COMMENT_PREFIX + comment_id
        del self.link_flair_text
        del self.num_comments
        del self.media_embed
        del self.upvote_ratio
        del self.from_db
        del self.from_reddit
        del self.title
        del self.selftext
        del self.url

    def __str__(self):
        from_str = 'db' if self.from_db else 'reddit' if self.from_reddit else '??'
        type_str = 'comment' if self.is_comment else 'submission'
        return f'[{from_str}] [{type_str}] [{self.score}] {self.getBodyShortened(self.body)}'

    @classmethod
    def from_json(cls, jd):
        return cls(jd['id'], jd['score'], jd['body'], jd['parent_post_id'], jd['permalink'], jd['created_utc'], jd['author'], jd['is_top_level_comment'], jd['subreddit'], jd['last_updated'], parent_post=None, from_db=True, from_reddit=False, awards=jd.get('awards', []), parent_title=jd.get('parent_title'), parent_flair=jd.get('parent_flair'), parent_url=jd.get('parent_url'), parent_score=jd.get('parent_score'))

    def getCommentId(self):
        return self.id

    def getPostId(self):
        """
        This is only here to make it easier to persist to roundup_posts. See this method: persistMatchingPosts()
        """
        return None

    @staticmethod
    def getBodyShortened(body):
        replace = body.replace('\n', ' ')
        if len(replace) > 200:
            return replace[:200] + '...'
        return replace

    @classmethod
    def from_db(cls, tuple_data, skip_parent_post=False):
        reddit_id, timestamp, score, date, subreddit, last_updated, author, body, permalink, is_top_level, post_id, awards = tuple_data
        return cls(score=score, body=body, comment_id=reddit_id, post_id=post_id, permalink=permalink, created_utc=timestamp, parent_post=None, author=author, subreddit=subreddit, last_updated=last_updated, is_top_level=is_top_level, awards=awards, from_db=True)

    @classmethod
    def from_reddit_submission(cls, comment, enrichParent=True):
        try:
            score = comment.score
        except (TooManyRequests, praw.exceptions.APIException) as e:
            gp.recoverFrom429(e)
            score = comment.score
        except ServerError as e:
            log.logException(e)
            time.sleep(10)
            score = comment.score
        body = comment.body
        if is_post_deleted_or_removed(comment):
            score = Const.REMOVED_SUBMISSION_SCORE
        link_id = comment.link_id
        parent_id = comment.parent_id
        top_level = parent_id == link_id
        permalink = comment.permalink
        comment_id = comment.id
        timestamp = comment.created_utc
        author = comment.author
        data = vars(comment)
        parent = data.get('_submission')
        parentData = vars(parent) if parent is not None else {}
        if not {'title', 'url', 'score'}.issubset(parentData):
            parent, parentData = (None, {})
        result = cls(comment_id=comment_id, score=score, body=body, post_id=link_id, permalink=permalink, created_utc=timestamp, parent_post=parent, author=author, is_top_level=top_level, from_reddit=True, subreddit=str(comment.subreddit), last_updated=datetime.datetime.now().timestamp(), awards=data.get('all_awardings'), parent_flair=parentData.get('link_flair_text'), parent_title=parentData.get('title', data.get('link_title')), parent_score=parentData.get('score'), parent_url=parentData.get('url', data.get('link_permalink')))
        if enrichParent:
            gp.enrichCommentParents([result])
        return result

    def getRoundupText(self, matcher, human_format=False, awards_matcher=False):
        """
        Returns this post's str for a roundup
        :return:
        """
        body = cleanCommentOrPostTextForTable(self.body)
        if matcher.sort == Const.MatcherSort.AWARDS:
            award_str = self.getAwardsString()
            roundup_text = f'| {award_str}  | {self.score:,}  |  /u/{self.author} said [{self.getBodyShortened(body)}]({self.permalink}) |\n'
        elif '/r/AskHistorians' in self.permalink[:20]:
            clean_title = cleanCommentOrPostTextForTable(self.parent_title)
            roundup_text = f'| {self.score:,}  |  /u/{self.author} replies to [{clean_title}]({self.permalink}) |\n'
        else:
            roundup_text = f'| {self.score:,}  |  /u/{self.author} said [{self.getBodyShortened(body)}]({self.permalink}) |\n'
        return roundup_text


def cleanCommentOrPostTextForDatabase(text):
    if not text:
        return text
    text = text.replace("\x00", "")
    return text


def cleanCommentOrPostTextForTable(text):
    if not text:
        return text
    text = text.replace("|", "&#124;")
    text = text.replace("[", "&#91;")
    text = text.replace("]", "&#93;")
    text = text.replace("(", "&#40;")
    text = text.replace(")", "&#41;")
    text = text.replace("`", "&#96;")
    text = text.replace("\x00", "")
    text = text.replace("\n", " ")
    return text


def is_post_deleted_or_removed(post):
    data = vars(post)
    if isinstance(post, praw.models.Comment):
        return data.get("body") in ("[deleted]", "[removed]")
    return data.get("selftext") == "[deleted]" or data.get("is_crosspostable") is False


def getCommentObjectFromDb(comment_id: str):
    return os.getOsPostsById([comment_id], OS_COMMENTS_INDEX)[0]


def getPostObjectFromDb(post_id: str):
    """
    Get the score of this post from the db if it exists
    :param post_id:
    :return:
    """
    if not post_id:
        raise Exception("Must give post id")

    return os.getOsPostsById([post_id], OS_POSTS_INDEX)[0]


def persistRedditObjects(lst, comments, attachParents=True):
    if comments:
        if attachParents:
            os.attachParentPostsForComments(lst, None, 10)
        os.savePosts(lst, OS_COMMENTS_INDEX, 10)
    else:
        os.savePosts(lst, OS_POSTS_INDEX, 10)
