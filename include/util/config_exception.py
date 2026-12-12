import json


class ConfigException(Exception):
    def __init__(self, msg, reason=None, offending_json=None, subreddit_name=None,
                 username=None, exception=None, ignore_author=False, data_deleted=False):
        super().__init__(msg)
        self.msg = msg
        self.reason = reason
        self.offending_json = offending_json
        self.subreddit = subreddit_name
        self.username = username
        self.exception = exception
        self.ignore_author = ignore_author
        self.data_deleted = data_deleted
        if reason is None:
            pass

    def to_str(self, long_form=False):
        to_str = self.msg

        delimiter = " "
        if long_form:
            delimiter = "\n\n"

        if self.reason is not None:
            to_str += "{1}REASON: [{0}]".format(self.reason, delimiter)
        if self.offending_json is not None:
            sorted_json = json.dumps(self.offending_json, sort_keys=True, separators=(', ', ': '))
            to_str += "{1}OFFENDING JSON:\n\t{0}".format(sorted_json, delimiter)
        if self.exception is not None:
            to_str += "{0}EXCEPTION: TYPE: [{1}]"\
                .format(delimiter, str(type(self.exception)).replace("<class \'", "").replace("\'>", ""))

        if self.data_deleted:
            to_str += "{0}Your previous configuration was deleted before attempting to set this one. " \
                      "You will no longer receive messages from me if you don't fix your json and send it back."\
                .format(delimiter)

        if self.ignore_author:
            to_str = "[USER WAS BANNED]\n" + to_str

        return to_str

    def __str__(self):
        return self.to_str(False)
