import enum

from sqlalchemy import Column, String, Date, Enum, Integer, DateTime, Boolean, BigInteger

from db.alchemy import alchemy_engine as alc
from db.alchemy.alchemy_engine import Base
from util import Const


class StatCategoryEnum(enum.Enum):
    reddit_user_count = 'reddit_user_count'
    r4r_user_count = 'r4r_user_count'
    reddit_num_roundups = 'reddit_num_roundups'
    r4r_num_roundups = 'r4r_num_roundups'
    post_requests = 'post_requests'
    comment_requests = 'comment_requests'
    runtime = 'runtime_'
    reddit_num_configs = 'reddit_num_configs'
    r4r_num_configs = 'r4r_num_configs'
    exceptions = 'exceptions'
    query_time = 'query_time'
    sub_requests = "sub_requests"


class RRUserIdConfig(Base):
    __tablename__ = Const.RR_USER_CONFIG_TABLE
    rruser_id = Column(BigInteger, nullable=False, primary_key=True)
    config_id = Column(BigInteger, nullable=False, primary_key=True)

    def __init__(self, rruser_id, config_id):
        super().__init__()
        self.rruser_id = rruser_id
        self.config_id = config_id


class IntStats(Base):
    __tablename__ = "int_stats"
    date = Column(DateTime, nullable=True, primary_key=True)
    stat_category = Column(Enum(StatCategoryEnum), primary_key=True)
    value = Column(Integer)
    identifier = Column(String, nullable=True, primary_key=True)

    def __init__(self, date, stat_category, value, identifier):
        super().__init__()
        self.date = date
        self.stat_category = stat_category
        self.value = value
        self.identifier = identifier

    def __str__(self):
        return f"[{self.date}] {self.stat_category} = {self.value} ({self.identifier})"


