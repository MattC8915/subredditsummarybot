from db.db_execute import executeSql
from include.util import Const


def cleanUpCodes():
    delete = f"DELETE FROM {Const.PASSWORD_RESET_CODE_TABLE} " \
             f"WHERE {Const.PasswordResetCode.TIMESTAMP_COLUMN} < now() - interval '24 hours';" \
             f"DELETE FROM {Const.EMAIL_CONFIRMATION_CODE_TABLE} " \
             f"WHERE {Const.EmailConfirmationCode.TIMESTAMP_COLUMN} < now() - interval '24 hours';"
    executeSql(delete)

