import base64
import os.path
import pickle
import smtplib
from email.mime.text import MIMEText

import markdown2
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from db import db_execute
from db import message_db_helper
from util import Const
from util.logging import log

my_email = os.environ.get("EMAIL_USERNAME", "")
gmail_conn = None
gmail_service = None
mailserver = None

client_id = os.environ.get("GMAIL_CLIENT_ID", "")
client_secret = os.environ.get("GMAIL_CLIENT_SECRET", "")

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly', 'https://www.googleapis.com/auth/gmail.send']


def getPicklePath():
    return os.path.expanduser(os.environ.get("GMAIL_TOKEN_PATH", "~/.config/summarybot/token.pickle"))


def getGmailSmtp():
    global mailserver
    if mailserver is None:
        mailserver = smtplib.SMTP('smtp.gmail.com', 587)
        mailserver.ehlo()
        mailserver.starttls()
        mailserver.ehlo()
        mailserver.login(Const.EMAIL_USERNAME, Const.EMAIL_WORD)
    return mailserver


def getGmailService():
    """
    Initializes the gmail service
    """
    global gmail_service
    if not gmail_service:
        creds = None
        if os.path.exists(getPicklePath()):
            with open(getPicklePath(), 'rb') as token:
                creds = pickle.load(token)
        if not creds or not creds.valid:
            try:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
            except RefreshError as e:
                pass
            if not creds or not creds.valid:
                flow = InstalledAppFlow.from_client_secrets_file(
                    os.path.expanduser(os.environ.get("GMAIL_CREDENTIALS_PATH", "~/.config/summarybot/credentials.json")), SCOPES)
                creds = flow.run_local_server(port=0)
            os.makedirs(os.path.dirname(os.path.abspath(getPicklePath())), exist_ok=True)
            with open(getPicklePath(), 'wb') as token:
                pickle.dump(creds, token)

        gmail_service = build('gmail', 'v1', credentials=creds)
    return gmail_service


def getAllVerifiedEmails():
    select = f"SELECT {Const.EmailAccounts.USERNAME_COLUMN} " \
             f"FROM {Const.EMAIL_ACCOUNTS_TABLE} " \
             f"WHERE {Const.EmailAccounts.IS_VERIFIED_COLUMN} = true"
    results = db_execute.executeSqlFetchAll(select, None)
    return [r[0].lower() for r in results]


def sendEmail(to_field, subject, body, is_markdown=False):
    """

    :param to_field:
    :param subject:
    :param body:
    :param is_markdown:
    :return:
    """
    log.logMessage(f"Sending email to {to_field}. subject: [{subject}]")
    new_body = markdown2.markdown(body) if is_markdown else body
    if is_markdown:
        style = """<style>
                    table, th, td {
                      border: 1px solid black;
                      border-collapse: collapse;
                    }
                    </style>"""
        new_body = f"<html><head>{style}</head><body>{new_body}</body></html>"
    msg = MIMEText(new_body, _subtype="html") if is_markdown else MIMEText(new_body)
    msg["to"] = to_field
    msg["subject"] = subject
    msg["from"] = my_email
    raw = base64.urlsafe_b64encode(msg.as_string().encode("utf-8"))
    raw = {"raw": raw.decode("utf-8")}

    if False:
        gmail_connection = getGmailService()
        unsent = gmail_connection.users().messages().send(userId="me", body=raw)
        sent = unsent.execute()
    else:
        server = getGmailSmtp()
        server.sendmail(Const.EMAIL_USERNAME, to_field, subject)

    message_db_helper.logSentMessage(to_field, subject)
    return sent
