import math
import re
from datetime import datetime, timezone

import psycopg2

from util import Const


def normalizePollingSubreddit(subreddit):
    if not isinstance(subreddit, str) or not re.fullmatch(r"(?:[A-Za-z0-9_]+|[uU]_[A-Za-z0-9_-]+)", subreddit):
        raise ValueError("Invalid polling subreddit")
    return subreddit.lower()


class RedditPollCheckpointStore:
    def __init__(self, connection):
        self.connection = connection
        self.connection.autocommit = False

    def _execute(self, query, parameters):
        with self.connection:
            with self.connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                cursor.execute("SET LOCAL lock_timeout = '1s'")
                cursor.execute(query, parameters)
                return cursor.fetchone()

    @staticmethod
    def _key(subreddit, entityType):
        subreddit = normalizePollingSubreddit(subreddit)
        if entityType not in ("post", "comment"):
            raise ValueError("Invalid polling entity type")
        return subreddit, entityType

    def getCheckpoint(self, subreddit, entityType):
        row = self._execute(
            "SELECT newest_created_at FROM public.reddit_poll_checkpoint "
            "WHERE subreddit = %s AND entity_type = %s", self._key(subreddit, entityType))
        return row[0].timestamp() if row else None

    def advanceCheckpoint(self, subreddit, entityType, timestamp):
        key = self._key(subreddit, entityType)
        if isinstance(timestamp, bool) or not math.isfinite(timestamp) or timestamp <= 0:
            raise ValueError("Invalid polling timestamp")
        self._execute(
            "INSERT INTO public.reddit_poll_checkpoint "
            "(subreddit, entity_type, newest_created_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (subreddit, entity_type) DO UPDATE "
            "SET newest_created_at = EXCLUDED.newest_created_at, completed_at = clock_timestamp() "
            "WHERE EXCLUDED.newest_created_at >= reddit_poll_checkpoint.newest_created_at "
            "RETURNING newest_created_at",
            key + (datetime.fromtimestamp(timestamp, timezone.utc),))

    def close(self):
        self.connection.close()


def createCheckpointStore():
    return RedditPollCheckpointStore(psycopg2.connect(
        dbname=Const.summarybot_dbname, host=Const.summarybot_host,
        port=Const.summarybot_port, user=Const.summarybot_user,
        password=Const.summarybot_password, connect_timeout=10,
        application_name="summarybot_poll_checkpoint"))
