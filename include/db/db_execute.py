import datetime
import logging
import os
import time

import psycopg2
from psycopg2._psycopg import OperationalError, connection, cursor as psy_cursor, InternalError, cursor

from config_util import json_util
from db.alchemy.alchemy_engine import getAlchemySession
from db.alchemy.int_stats_model import IntStats, StatCategoryEnum
from util import Const
from util.Const import summarybot_host, summarybot_port, summarybot_password, summarybot_user, summarybot_dbname
from util.logging.log import logMessage, logException
from util.os_util import isLinux

summarybot_cursor: psy_cursor = None
summarybot_conn: connection = None



def getDbConnection():
    global summarybot_conn, summarybot_cursor
    if not summarybot_conn:
        summarybot_conn, summarybot_cursor = initConnAndCursor()
    return summarybot_conn


def doMogrify(sql, data):
    return getSummarybotCursor().mogrify(sql, data).decode("utf-8")


def getSummarybotCursor(override: cursor = None):
    global summarybot_cursor, summarybot_conn

    if override:
        return override

    if not summarybot_cursor:
        summarybot_conn, summarybot_cursor = initConnAndCursor()

    return summarybot_cursor


def close_db_connection():
    """
    Closes the database cursor and conn objects
    :return:
    """
    the_cursor = getSummarybotCursor()
    logMessage("closing db connection", logging.INFO)
    try:
        if the_cursor.connection is not None:
            the_cursor.connection.commit()
            the_cursor.connection.close()
    except psycopg2.InterfaceError:
        pass
    try:
        the_cursor.close()
    except psycopg2.InterfaceError:
        pass


def restart_db_connection():
    the_cursor = getSummarybotCursor()
    use_auto_commit = the_cursor.connection.autocommit
    try:
        the_cursor.connection.rollback()
    except Exception:
        pass
    dbname = str.split(str.split(the_cursor.connection.dsn, "dbname=")[1], " ")[0]
    logMessage("Closing db connection and reconnecting to [{0}]".format(dbname), logging.WARN)
    close_db_connection()
    setupDbConnection(dbname)
    getSummarybotCursor().connection.commit()
    getSummarybotCursor().connection.autocommit = use_auto_commit


def initConnAndCursor(dbname=None):
    if not dbname:
        dbname = summarybot_dbname
    logMessage(f"Connecting dbname={dbname} host={summarybot_host} port={summarybot_port}"
               f" user={summarybot_user} password=xxx")
    new_con = psycopg2.connect(dbname=dbname, host=summarybot_host, port=summarybot_port,
                               user=summarybot_user, password=summarybot_password)
    new_curs = new_con.cursor()
    new_curs.execute("SET search_path TO public")
    new_con.commit()
    return new_con, new_curs


def setupDbConnection(dbname=None, init=False):
    """
    Initializes the database connection and cursor objects
    :return: the connect and cursor objects
    """
    global summarybot_conn, summarybot_cursor
    logMessage("Connecting to database: {0}".format(dbname), logging.INFO)
    if summarybot_cursor or summarybot_conn:
        close_db_connection()

    summarybot_conn, summarybot_cursor = initConnAndCursor(dbname)

    if init:
        checkForNecessaryDbData()
    summarybot_conn.commit()
    summarybot_conn.autocommit = True
    return summarybot_conn, summarybot_cursor


def checkForNecessaryDbData():
    """
    Make sure all premade configs are loaded in the database.
    Also check for the category placeholders for type COMBO and ALL
    :return:
    """
    persistPremadeConfigsToDb()


def persistPremadeConfigsToDb():
    """
    Persists the premade configs to the db
    :return:
    """
    if isLinux():
        folders = [Const.PREMADES_PATH, Const.UNOFFICIAL_PREMADES_PATH]
    else:
        folders = ["./" + Const.OFFICIAL_PREMADE_FOLDER, "./" + Const.UNOFFICIAL_PREMADE_FOLDER]
    for folder in folders:
        for file in os.listdir(folder):
            if ".json" not in file:
                continue
            filepath = os.path.join(folder, file)
            premade = file.replace(".json", "")
            select_premade = f"SELECT * " \
                             f"FROM {Const.MODERATOR_CONFIG_TABLE} " \
                             f"WHERE LOWER({Const.ModeratorConfigTable.SUBREDDIT_COLUMN}) = LOWER(%s)"
            premade_data = premade,
            exist = executeSqlFetchOne(select_premade, premade_data)

            if exist is None:
                logMessage("Premade [{0}] doesn't exist. Creating it now...".format(premade))
                json_util.load_moderator_json_file(filepath, premade)


def logExecutionTime(query, time_elapsed):
    if time_elapsed >= 200:
        try:
            stats = IntStats(datetime.datetime.now(), StatCategoryEnum.query_time, time_elapsed, query)
            getAlchemySession().merge(stats)
            getAlchemySession().commit()
        except Exception as e:
            logMessage("Error logging execution time: " + str(e))
            try:
                getAlchemySession().rollback()
            except Exception:
                pass


def executeSql(query, data=None, cursor_to_use=None, should_retry=True):
    """
    Executes the given sql. Returns what the execute statement returns
    :param should_retry:
    :param cursor_to_use:
    :param query:
    :param data:
    :return:
    """
    try:
        begin = datetime.datetime.now()
        the_cursor = getSummarybotCursor(cursor_to_use)
        ret_val = the_cursor.execute(query, data) if data else the_cursor.execute(query)
        the_cursor.connection.commit()
        end = datetime.datetime.now()
        logExecutionTime(query, end.timestamp() - begin.timestamp())
        return ret_val
    except (OperationalError, InternalError, psycopg2.InterfaceError,
            psycopg2.errors.UndefinedTable,
            psycopg2.errors.InFailedSqlTransaction) as e:
        if not should_retry:
            raise e
        logException(e)
        restart_db_connection()
        return executeSql(query, data, cursor_to_use, should_retry=False)


def executeSqlFetchOne(query, data, cursor_to_use=None, should_retry=True):
    """
    Executes the given query and calls fetchone()
    :param cursor_to_use:
    :param should_retry:
    :param data:
    :param query:
    :return: the first row returned
    """
    executeSql(query, data, cursor_to_use, should_retry)
    the_cursor = getSummarybotCursor(cursor_to_use)
    try:
        fetch = the_cursor.fetchone()
    except psycopg2.InterfaceError:
        if should_retry:
            restart_db_connection()
            executeSql(query, data, cursor_to_use, should_retry=False)
            the_cursor = getSummarybotCursor(cursor_to_use)
            fetch = the_cursor.fetchone()
        else:
            raise
    return fetch


def executeSqlFetchAll(query, data=None, cursor_to_use=None, should_retry=True):
    """
    Execute the given query and calls fetchall
    :param cursor_to_use:
    :param should_retry:
    :param query:
    :param data:
    :return: all rows that were returned
    """
    executeSql(query, data, cursor_to_use, should_retry)
    the_cursor = getSummarybotCursor(cursor_to_use)
    try:
        fetch = the_cursor.fetchall()
    except psycopg2.InterfaceError:
        if should_retry:
            restart_db_connection()
            executeSql(query, data, cursor_to_use, should_retry=False)
            the_cursor = getSummarybotCursor(cursor_to_use)
            fetch = the_cursor.fetchall()
        else:
            raise
    return fetch


def getInsertStatement(table, column_names, returning=None):
    if type(column_names) is not list:
        column_names = [column_names]
    columns = ", ".join([f"{c}" for c in column_names])
    values = ", ".join(["%s" for r in range(len(column_names))])
    insert = f"INSERT INTO {table} ({columns}) VALUES ({values})"
    if returning:
        insert += f" RETURNING {returning}"
    return insert


INSERT_SEVEN_VALS_RETURNING = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}) " \
                              "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {8}"
INSERT_EIGHT_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}) " \
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
INSERT_EIGHT_VALS_RETURNING = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}) " \
                              "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {9}"
INSERT_NINE_VALS_RETURNING = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}) " \
                             "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {10}"
INSERT_NINE_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}) " \
                       "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
INSERT_TEN_VALS_RETURNING = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}, {10}) " \
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {11}"
INSERT_ELEVEN_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}, {10}, {11}) " \
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
INSERT_TWELVE_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}, {10}, {11}, {12}) " \
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
INSERT_THIRTEEN_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}, {10}, {11}, {12}, {13}) " \
                           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
INSERT_FOURTEEN_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}, {10}, {11}, " \
                           "{12}, {13}, {14}) " \
                           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
INSERT_SIXTEEN_VALS_SQL = "INSERT INTO {0} ({1}, {2}, {3}, {4}, {5}, {6}, {7}, {8}, {9}, {10}, {11}, " \
                          "{12}, {13}, {14}, {15}, {16}) " \
                          "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
