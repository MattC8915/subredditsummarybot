from urllib.parse import quote_plus, urlencode

import urllib3
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.orm import declarative_base, Session
from util.Const import isVps, summarybot_host, summarybot_port, summarybot_password, summarybot_user, summarybot_dbname
from util.logging import log

sql_engine = None
db_session = None

Base = declarative_base()



def getAlchemyEngine():
    global sql_engine
    if not sql_engine:
        passw = summarybot_password.replace("\\", "")
        url = URL.create(drivername="postgresql", username=summarybot_user, password=passw,
                         host=summarybot_host, port=summarybot_port, database=summarybot_dbname)
        log.logMessage(f"alchemy connect -- postgresql://{summarybot_user}:xxx@"
                       f"{summarybot_host}:{summarybot_port}/{summarybot_dbname}")
        sql_engine = create_engine(url, pool_pre_ping=True)

        @event.listens_for(sql_engine, "connect")
        def set_search_path(dbapi_conn, connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("SET search_path TO public")
            dbapi_conn.commit()
            cursor.close()

        sql_engine.connect()
    Base.metadata.create_all(sql_engine)
    return sql_engine


def getAlchemySession():
    global sql_engine, db_session
    if not db_session:
        engine = getAlchemyEngine()
        db_session = Session(engine)
    return db_session
