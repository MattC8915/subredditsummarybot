"""Offline converted-PM regressions with entirely synthetic messages."""
import ast
import datetime
from enum import Enum
import json
import logging
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call

from tests.test_sender_inbox_replies import definitions


class Frequency(Enum):
    DAILY = "daily"
    WEEKLY = "weekly"

    def getAppropriateDayToPost(self):
        return SimpleNamespace(value="everyday" if self is Frequency.DAILY else "sunday")

    def getNumDays(self):
        return 1 if self is Frequency.DAILY else 7

    def getMailSubject(self):
        if self is Frequency.DAILY:
            return "Your Daily /r/{0} Roundup for {1}"
        return "Your Weekly /r/{0} Roundup for the week of {1}"


class Username(str):
    @property
    def name(self):
        return str(self)


class ConvertedPmFixture:
    """Shared credential-free PM/account fixture, without collected tests."""
    def setUp(self):
        self.fixture = {
            "sent_subject": "Your Weekly /r/python Roundup",
            "root": dict(id="syntheticroot", name="t4_syntheticroot", author="summarybot-delivery",
                         dest="example_operator", subject="[direct chat room]",
                         body="**Your Weekly **/r/python** Roundup**\n\nSynthetic roundup body",
                         created_utc=1000, parent_id=None, first_message_name=None, was_comment=False),
            "reply": dict(id="syntheticreply", name="t4_syntheticreply", author="example_operator",
                          dest="summarybot-delivery", subject="[direct chat room]", body="weekly",
                          created_utc=1001, parent_id="t4_syntheticroot",
                          first_message_name="t4_syntheticroot", was_comment=False),
            "thread_message_ids": {"syntheticroot": ["syntheticroot", "syntheticreply"],
                                   "syntheticreply": ["syntheticreply"]},
        }
        self.client = Mock(name="owning_pm_account")
        self.const = SimpleNamespace(
            OPERATOR_REDDIT_USERNAME="", SUMMARY_BOT_USERNAME="subredditsummarybot", MIRRORBOT_USERNAME="excluded_companion",
            REDDIT_COMMENT_PREFIX="t1_", BETA_MESSAGE="beta", ROUNDUP_SUBJECT="roundups",
            ROUNDUP_SUBJECT_SINGULAR="roundup",
            getBaseUrl=lambda: "https://roundups.example.invalid",
            getSupportMessage=lambda: "",
            ROUNDUP_MESSAGE_SUBJECT_PATTERN=r"your (?:daily|weekly) /r/(\w+) roundup",
            MailFrequency=Frequency, CONFIG_TABLE="config",
            ConfigTable=SimpleNamespace(SUBREDDIT_COLUMN="subreddit", USERNAME_COLUMN="username",
                                        DAY_TO_POST_COLUMN="day_to_post", MAIL_FREQUENCY_COLUMN="mail_frequency"),
            WarningLevel=SimpleNamespace(INFO="info"))
        self.sql = Mock()
        self.sql.executeSqlFetchOne.return_value = (123,)
        self.config = Mock()
        self.writes = []
        self.ptr = SimpleNamespace(
            getSummarybotReddit=Mock(return_value=self.client), getMirrorbotReddit=Mock(),
            replyToRedditObject=lambda item, text: item.reply(text), noLongerSupportedMessage=Mock())
        parser = definitions("include/util/reddit_message_subject.py", dict(Const=self.const, re=re))
        self.hm_ns: dict = dict(
            Const=self.const, MailFrequency=Frequency, ptr=self.ptr, log=Mock(), logging=logging,
            re=re, ServerError=RuntimeError, dbe=self.sql, config_util=self.config,
            parseSubredditFromMessageSubject=parser.getSubredditFromMessageSubject,
            ROUNDUP_SUBJECT="roundups", ROUNDUP_SUBJECT_SINGULAR="roundup",
            premade_config_db_helper=SimpleNamespace(getAllPremadeConfigNames=lambda: []),
            ucdb=SimpleNamespace(getConfigsForUser=Mock(return_value=[SimpleNamespace(subreddit="python"),
                                                                     SimpleNamespace(subreddit="java")])),
            rw=SimpleNamespace(addToReplyMessage=Mock(), get_warnings_for_users=lambda: [],
                               send_warning_reply=lambda author, item: item.reply("deleted")))
        self.hm = definitions("include/reddit/handle_messages.py", self.hm_ns)
        self.hm.receivedChatMessage = Mock(return_value=None)
        self.store = SimpleNamespace(isNewMessage=Mock(return_value=True), persistMessageInfo=Mock())
        self.cmd_ns = dict(
            handle_messages=self.hm, post_to_reddit=self.ptr, message_db_helper=self.store,
            logMessage=Mock(), logging=logging, datetime=datetime, ServerError=RuntimeError,
            Const=self.const, MailFrequency=Frequency, config_util=self.config,
            sane_lstrip=lambda text, prefix: text[len(prefix):] if text.startswith(prefix) else text)
        self.commands = definitions("include/top_level_commands/commands.py", self.cmd_ns)
        self.cmd_ns["attachConfigIdToRRUser"] = Mock()
        self.root = self.message(self.fixture["root"])
        self.reply = self.message(self.fixture["reply"])
        self.root.replies = [self.reply]
        self.client.inbox.message.side_effect = lambda ident: {
            self.root.id: self.root, self.reply.id: self.reply}[ident]
        self.client.inbox.unread.return_value = [self.reply]

    def message(self, data):
        fields = dict(data)
        fields["fullname"] = fields["name"]
        fields["author"] = Username(fields["author"])
        item = SimpleNamespace(**fields, replies=[], _reddit=self.client)
        item.reply = Mock(side_effect=lambda text: self.writes.append((item._reddit, text)))
        item.mark_read = Mock(side_effect=lambda: self.writes.append((item._reddit, "read")))
        return item

    def run_inbox(self):
        self.commands.checkMessages(reddit=self.client, botUsername="summarybot-delivery")

    def rendered_context(self, frequency):
        """Transformed dated fixture, NOT a live-observed dated conversion.

        Apply the observed split-bold /r/ header conversion to the actual
        renderer's dated subject and body, retaining the observed PM topology.
        """
        renderer = definitions("include/roundup/roundup_message_renderer.py",
                               dict(Const=self.const, datetime=datetime))
        first_day = datetime.date(2026, 9, 21)
        subject = renderer.renderRoundupSubject(frequency, "python", first_day)
        matcher = Mock(priority=1)
        matcher.getRoundupText.return_value = "Posts\n\n"
        body = renderer.renderRoundupBody(
            {matcher: "Example post"}, SimpleNamespace(subreddit="python"),
            frequency, [first_day], subject=subject)
        self.root.body = "**" + subject.replace("/r/python", "**/r/python**") + "**\n\n" + body
        return subject


class ConvertedPmReplyTest(ConvertedPmFixture, unittest.TestCase):
    def test_transformed_renderer_dated_frequency_commands(self):
        for frequency, command in ((Frequency.DAILY, "weekly"), (Frequency.WEEKLY, "daily")):
            with self.subTest(frequency=frequency):
                subject = self.rendered_context(frequency)
                self.assertIn(f"`{command}`", self.root.body)
                self.reply.body = command
                self.sql.reset_mock()
                self.writes.clear()
                context = self.hm.getConvertedRoundupContext(
                    self.reply, reddit=self.client, botUsername="summarybot-delivery")
                self.assertIsNotNone(context)
                self.assertEqual(subject, context[0])
                self.run_inbox()
                self.sql.executeSqlFetchOne.assert_called_once_with(
                    "SELECT id FROM config WHERE LOWER(subreddit) = LOWER(%s) AND username = %s", ("python", "example_operator"))
                self.assertEqual(command, self.sql.executeSql.call_args.args[1][0])
                self.assertEqual(2, self.sql.executeSql.call_count)
                self.assertEqual(2, len(self.writes))
                self.assertTrue(all(account is self.client for account, _ in self.writes))
                self.hm.receivedChatMessage.assert_not_called()
                self.config.createDefaultConfigForSub.assert_not_called()

    def test_synthetic_user_followup_does_not_turn_roundup_root_into_bot_ack(self):
        child_data = dict(self.fixture["reply"], id="followup", name="t4_followup",
                          parent_id=self.reply.fullname, created_utc=self.reply.created_utc + 1)
        self.reply.replies = [self.message(child_data)]
        self.assertFalse(self.hm.alreadyReplied(self.reply, reddit=self.client,
                                               botUsername="summarybot-delivery"))
        self.run_inbox()
        self.assertEqual(2, self.sql.executeSql.call_count)

    def test_synthetic_invalid_context_never_falls_back_to_chat_subscription(self):
        mutations = [
            ("root", "body", "**Your Daily /r/python Roundup**\n\nnot the observed header"),
            ("root", "body", "hello\n\n**Your Daily **/r/python** Roundup**\n\n"),
            ("root", "body", "**Your Daily **/r/python** Roundup**\nno separator"),
            ("root", "body", "**Your Daily **/r/python java** Roundup**\n\n"),
            ("root", "body", "**Your Monthly **/r/python** Roundup**\n\n"),
            ("root", "author", Username("impostor")),
            ("root", "_reddit", object()),
            ("root", "author", Username("subredditsummarybot")),
            ("root", "dest", "someone_else"),
            ("root", "id", "otherroot"),
            ("root", "fullname", "t4_otherroot"),
            ("root", "parent_id", "t4_olderroot"),
            ("root", "first_message_name", "t4_olderroot"),
            ("root", "subject", "ordinary conversation"),
            ("root", "was_comment", True),
            ("root", "created_utc", self.reply.created_utc + 1),
            ("reply", "dest", "subredditsummarybot"),
            ("reply", "parent_id", "t4_otherparent"),
            ("reply", "parent_id", "t4_7nfr5cj_extra"),
            ("reply", "parent_id", None),
            ("reply", "first_message_name", "t4_otherroot"),
            ("reply", "first_message_name", None),
            ("reply", "fullname", "t1_7nfu5ag"),
            ("reply", "was_comment", True),
            ("reply", "_reddit", object()),
        ]
        for target, field, value in mutations:
            with self.subTest(target=target, field=field, value=str(value)):
                self.hm.receivedChatMessage.reset_mock()
                self.sql.reset_mock()
                self.config.reset_mock()
                self.writes.clear()
                obj = getattr(self, target)
                old = getattr(obj, field)
                setattr(obj, field, value)
                self.client.inbox.message.side_effect = lambda ident: self.root
                try:
                    self.assertIsNone(self.hm.getConvertedRoundupContext(
                        self.reply, reddit=self.client, botUsername="summarybot-delivery"))
                    for body in ("weekly", "daily", "delete", "stop", "unsubscribe",
                                 "delete python", "delete java", "java daily"):
                        self.reply.body = body
                        self.run_inbox()
                        self.hm.receivedChatMessage.assert_not_called()
                        self.sql.executeSql.assert_not_called()
                        self.config.createDefaultConfigForSub.assert_not_called()
                        self.config.deleteExistingConfigsForUser.assert_not_called()
                        self.assertEqual([], self.writes)
                finally:
                    self.reply.body = self.fixture["reply"]["body"]
                    setattr(obj, field, old)

    def test_transformed_renderer_context_checks_remain_fail_closed(self):
        for frequency in (Frequency.DAILY, Frequency.WEEKLY, None):
            with self.subTest(frequency=frequency):
                if frequency:
                    self.rendered_context(frequency)
                else:
                    self.rendered_links_context()
                self.test_synthetic_invalid_context_never_falls_back_to_chat_subscription()

    def test_transformed_renderer_bare_delete_and_aliases_keep_all_subscriptions_scope(self):
        for frequency in (None, Frequency.DAILY, Frequency.WEEKLY):
            for body in ("delete", "stop", "unsubscribe"):
                with self.subTest(frequency=frequency, body=body):
                    if frequency:
                        self.rendered_context(frequency)
                        self.assertIn("`delete` to stop getting all roundups", self.root.body)
                    self.reply.body = body
                    self.config.reset_mock()
                    self.writes.clear()
                    self.run_inbox()
                    self.config.deleteExistingConfigsForUser.assert_called_once_with(
                        None, "example_operator", ["python", "java"], exact_targets=True)
                    self.sql.executeSql.assert_not_called()
                    self.assertEqual([(self.client, "deleted"), (self.client, "read")], self.writes)
                    self.hm.receivedChatMessage.assert_not_called()

    def test_transformed_renderer_explicit_delete_only_deletes_named_subscription(self):
        for frequency in (Frequency.DAILY, Frequency.WEEKLY):
            self.rendered_context(frequency)
            self.assertIn("`delete python` to stop getting this roundup", self.root.body)
            for body, target in (("delete python", "python"), ("stop python", "python"),
                                 ("unsubscribe /r/python", "python"), ("delete java", "java")):
                with self.subTest(frequency=frequency, body=body):
                    self.reply.body = body
                    self.config.reset_mock()
                    self.writes.clear()
                    self.run_inbox()
                    self.config.deleteExistingConfigsForUser.assert_called_once_with(None, "example_operator", [target], exact_targets=True)
                    self.sql.executeSql.assert_not_called()
                    self.assertEqual([(self.client, "deleted"), (self.client, "read")], self.writes)
                    self.hm.receivedChatMessage.assert_not_called()
                    self.config.createDefaultConfigForSub.assert_not_called()

    def rendered_links_context(self):
        """Synthetic conversion of actual link-batch rendering, not an observation."""
        renderer = definitions("include/roundup/roundup_message_renderer.py",
                               dict(Const=self.const, datetime=datetime))
        roundups = [SimpleNamespace(subreddit="python", frequency="daily", roundup_id=1),
                    SimpleNamespace(subreddit="java", frequency="weekly", roundup_id=2)]
        subject = renderer.renderRoundupLinksSubject(len(roundups), datetime.date(2026, 9, 21))
        self.root.body = "**" + subject + "**\n\n" + renderer.renderRoundupLinksMessage(roundups)
        return subject

    def test_transformed_renderer_link_batch_advertised_explicit_delete(self):
        self.rendered_links_context()
        self.assertIn("reply with `delete subredditName`", self.root.body)
        for body, target in (("delete python", "python"), ("delete java", "java")):
            with self.subTest(body=body):
                self.reply.body = body
                self.config.reset_mock()
                self.writes.clear()
                self.run_inbox()
                self.config.deleteExistingConfigsForUser.assert_called_once_with(None, "example_operator", [target], exact_targets=True)
                self.sql.executeSql.assert_not_called()
                self.assertEqual([(self.client, "deleted"), (self.client, "read")], self.writes)
                self.hm.receivedChatMessage.assert_not_called()
                self.config.createDefaultConfigForSub.assert_not_called()

    def test_transformed_link_batch_never_guesses_subreddit_or_frequency(self):
        self.rendered_links_context()
        for body in ("daily", "weekly", "delete", "stop", "unsubscribe", "java daily",
                     "delete python?", "delete python java", "delete /r/", "delete python;java"):
            with self.subTest(body=body):
                self.reply.body = body
                self.run_inbox()
                self.hm.receivedChatMessage.assert_not_called()
                self.config.createDefaultConfigForSub.assert_not_called()
                self.config.deleteExistingConfigsForUser.assert_not_called()
                self.sql.executeSql.assert_not_called()
                self.store.persistMessageInfo.assert_not_called()
                self.assertEqual([], self.writes)

    def test_transformed_renderer_malformed_title_suffixes_are_not_context(self):
        for frequency in (Frequency.DAILY, Frequency.WEEKLY, None):
            with self.subTest(frequency=frequency):
                if frequency:
                    self.rendered_context(frequency)
                else:
                    self.rendered_links_context()
                original = self.root.body
                header, body = original.split("\n\n", 1)
                for changed_header in (header + " forged", header.replace("September", "unknown"),
                                       header.replace("2026", "2026 /r/java"),
                                       header.replace("2026", "2026\nforged")):
                    with self.subTest(header=changed_header):
                        self.root.body = changed_header + "\n\n" + body
                        for command in ("weekly", "daily", "delete", "delete python"):
                            self.reply.body = command
                            self.run_inbox()
                            self.hm.receivedChatMessage.assert_not_called()
                            self.config.createDefaultConfigForSub.assert_not_called()
                            self.config.deleteExistingConfigsForUser.assert_not_called()
                            self.sql.executeSql.assert_not_called()
                            self.store.persistMessageInfo.assert_not_called()
                            self.assertEqual([], self.writes)

    def test_malformed_converted_commands_are_rejected_before_lossy_cleanup(self):
        for frequency in (Frequency.DAILY, Frequency.WEEKLY, None):
            for body in ("delete python,java", "delete python.java", "delete python\\java",
                         "stop python,java", "unsubscribe python.java", "del.ete", "week.ly",
                         "delete `python`", "delete py'thon", "delete <python>"):
                with self.subTest(frequency=frequency, body=body):
                    self.setUp()
                    if frequency:
                        self.rendered_context(frequency)
                    else:
                        self.rendered_links_context()
                    self.hm_ns["ucdb"].getConfigsForUser.return_value = [
                        SimpleNamespace(subreddit="pythonjava"), SimpleNamespace(subreddit="python")]
                    self.reply.body = body
                    self.run_inbox()
                    self.config.deleteExistingConfigsForUser.assert_not_called()
                    self.store.persistMessageInfo.assert_not_called()
                    self.sql.executeSql.assert_not_called()
                    self.assertEqual([], self.writes)
                    self.hm.receivedChatMessage.assert_not_called()

    def test_valid_converted_target_survives_legacy_override_cleanup(self):
        for frequency in (Frequency.DAILY, Frequency.WEEKLY, None):
            with self.subTest(frequency=frequency):
                self.setUp()
                if frequency:
                    self.rendered_context(frequency)
                else:
                    self.rendered_links_context()
                self.hm_ns["ucdb"].getConfigsForUser.return_value = [
                    SimpleNamespace(subreddit="pythonoverridejava"), SimpleNamespace(subreddit="pythonjava")]
                self.reply.body = " DELETE /r/PythonoverrideJava "
                self.run_inbox()
                self.config.deleteExistingConfigsForUser.assert_called_once_with(
                    None, "example_operator", ["pythonoverridejava"], exact_targets=True)
                self.assertEqual([(self.client, "deleted"), (self.client, "read")], self.writes)

    def test_converted_target_containing_override_does_not_bypass_duplicate_check(self):
        self.reply.body = "delete pythonoverridejava"
        ack_data = dict(self.fixture["reply"], id="ack", name="t4_ack",
                        author="summarybot-delivery", dest="example_operator", body="ack",
                        parent_id=self.reply.fullname, created_utc=self.reply.created_utc + 1)
        self.root.replies.append(self.message(ack_data))
        self.run_inbox()
        self.config.deleteExistingConfigsForUser.assert_not_called()
        self.assertEqual([], self.writes)

    def test_synthetic_noncommand_in_converted_thread_cannot_create_subscription(self):
        self.reply.body = "java daily"
        self.run_inbox()
        self.config.createDefaultConfigForSub.assert_not_called()
        self.hm.receivedChatMessage.assert_not_called()
        self.sql.executeSql.assert_not_called()
        self.config.deleteExistingConfigsForUser.assert_not_called()
        self.assertEqual([], self.writes)

    def test_synthetic_daily_reply_uses_same_subreddit_and_bound_writes(self):
        self.reply.body = "daily"
        self.run_inbox()
        self.assertEqual(("python", "example_operator"), self.sql.executeSqlFetchOne.call_args.args[1])
        self.assertEqual([
            call("UPDATE config SET day_to_post = %s WHERE id = %s", ("everyday", 123)),
            call("UPDATE config SET mail_frequency = %s WHERE id = %s", ("daily", 123)),
        ], self.sql.executeSql.call_args_list)
        self.assertEqual([(self.client, "You will now get daily recaps of python"),
                          (self.client, "read")], self.writes)

    def test_synthetic_default_original_account_uses_its_own_pm_context(self):
        self.root.author = Username("subredditsummarybot")
        self.reply.dest = "subredditsummarybot"
        self.commands.checkMessages()
        self.assertEqual(("python", "example_operator"), self.sql.executeSqlFetchOne.call_args.args[1])
        self.assertEqual("weekly", self.sql.executeSql.call_args.args[1][0])
        self.assertTrue(all(account is self.client for account, _ in self.writes))
        self.ptr.getMirrorbotReddit.assert_not_called()

    def test_synthetic_legacy_subject_keeps_frequency_routing_without_context_lookup(self):
        self.reply.subject = "re: Your Daily /r/python Roundup"
        self.run_inbox()
        self.assertEqual(("python", "example_operator"), self.sql.executeSqlFetchOne.call_args.args[1])
        self.client.inbox.message.assert_not_called()
        self.hm.receivedChatMessage.assert_not_called()

    def test_synthetic_context_free_chat_keeps_legacy_body_routing(self):
        self.reply.parent_id = self.reply.first_message_name = None
        self.reply.body = "java daily"
        self.run_inbox()
        self.hm.receivedChatMessage.assert_has_calls([
            call("example_operator", "java daily"), call("example_operator", "[direct chat room]")])
        self.client.inbox.message.assert_not_called()
        self.sql.executeSql.assert_not_called()

    def test_synthetic_context_free_unsubscribe_keeps_legacy_all_subscriptions_scope(self):
        self.reply.parent_id = self.reply.first_message_name = None
        self.reply.body = "unsubscribe"
        self.run_inbox()
        self.config.deleteExistingConfigsForUser.assert_called_once_with(None, "example_operator", ["python", "java"])
        self.client.inbox.message.assert_not_called()

    def test_synthetic_unlinked_frequency_word_is_not_a_subreddit_guess(self):
        self.reply.parent_id = self.reply.first_message_name = None
        self.run_inbox()
        self.hm.receivedChatMessage.assert_not_called()
        self.config.createDefaultConfigForSub.assert_not_called()
        self.sql.executeSql.assert_not_called()
        self.assertEqual([], self.writes)

    def test_synthetic_later_sender_ack_in_root_prevents_duplicate_even_for_leaf(self):
        ack_data = dict(self.fixture["reply"], id="ack", name="t4_ack",
                        author="summarybot-delivery", dest="example_operator", body="ack",
                        parent_id=self.reply.fullname, created_utc=self.reply.created_utc + 1)
        self.root.replies.append(self.message(ack_data))
        self.assertTrue(self.hm.alreadyReplied(self.reply, reddit=self.client,
                                              botUsername="summarybot-delivery"))
        self.run_inbox()
        self.sql.executeSql.assert_not_called()
        self.assertEqual([], self.writes)

    def test_synthetic_other_bot_ack_does_not_count_as_owning_sender_reply(self):
        ack_data = dict(self.fixture["reply"], id="ack", name="t4_ack",
                        author="subredditsummarybot", dest="example_operator", body="ack",
                        parent_id=self.reply.fullname, created_utc=self.reply.created_utc + 1)
        self.root.replies.append(self.message(ack_data))
        self.assertFalse(self.hm.alreadyReplied(self.reply, reddit=self.client,
                                               botUsername="summarybot-delivery"))
        self.run_inbox()
        self.assertEqual(2, self.sql.executeSql.call_count)

    def test_synthetic_context_lookup_server_error_leaves_message_untouched(self):
        self.client.inbox.message.side_effect = RuntimeError("synthetic provider failure")
        self.run_inbox()
        self.store.persistMessageInfo.assert_not_called()
        self.hm.receivedChatMessage.assert_not_called()
        self.sql.executeSql.assert_not_called()
        self.assertEqual([], self.writes)
        self.ptr.getSummarybotReddit.assert_not_called()

    def test_synthetic_fixture_thread_and_subject(self):
        self.assertEqual([self.root.id, self.reply.id], self.fixture["thread_message_ids"][self.root.id])
        self.assertEqual([self.reply.id], self.fixture["thread_message_ids"][self.reply.id])
        context = self.hm.getConvertedRoundupContext(self.reply, reddit=self.client,
                                                     botUsername="summarybot-delivery")
        self.assertEqual(self.fixture["sent_subject"], context[0])
        self.assertIs(self.root, context[1])
        self.client.inbox.message.assert_called_once_with(self.root.id)
        self.assertEqual(self.root.fullname, self.reply.parent_id)
        self.assertEqual(self.root.fullname, self.reply.first_message_name)

    def test_synthetic_premade_name_cannot_shadow_verified_frequency_reply(self):
        premades = SimpleNamespace(getAllPremadeConfigNames=lambda: ["your"],
                                   setPremadeConfigForUser=Mock())
        self.hm_ns["premade_config_db_helper"] = premades
        self.run_inbox()
        premades.setPremadeConfigForUser.assert_not_called()
        self.assertEqual(("python", "example_operator"), self.sql.executeSqlFetchOne.call_args.args[1])

    def test_synthetic_weekly_reply_updates_python_on_owning_account(self):
        self.assertFalse(self.hm.alreadyReplied(self.reply, reddit=self.client,
                                               botUsername="summarybot-delivery"))
        self.run_inbox()
        self.sql.executeSqlFetchOne.assert_called_once_with(
            "SELECT id FROM config WHERE LOWER(subreddit) = LOWER(%s) AND username = %s", ("python", "example_operator"))
        self.assertEqual([
            call("UPDATE config SET day_to_post = %s WHERE id = %s", ("sunday", 123)),
            call("UPDATE config SET mail_frequency = %s WHERE id = %s", ("weekly", 123)),
        ], self.sql.executeSql.call_args_list)
        self.assertEqual([(self.client, "You will now get weekly recaps of python on Sundays"),
                          (self.client, "read")], self.writes)
        self.assertEqual("[direct chat room]", self.reply.subject)
        self.assertIs(self.client, self.reply._reddit)
        self.hm.receivedChatMessage.assert_not_called()
        self.config.createDefaultConfigForSub.assert_not_called()
        self.store.persistMessageInfo.assert_called_once_with(self.reply)
        self.ptr.getSummarybotReddit.assert_not_called()
        self.ptr.getMirrorbotReddit.assert_not_called()


class ConvertedPmFrequencySqlTest(ConvertedPmFixture, unittest.TestCase):
    """Real inbox routing and cadence helpers, with only SQL I/O simulated."""

    def setUp(self):
        super().setUp()
        self.rows = {}
        self.sql.executeSqlFetchOne.side_effect = self.fetch_one
        self.sql.executeSql.side_effect = self.execute_sql

    def fetch_one(self, query, data):
        target, owner = data
        legacy = "SELECT id FROM config WHERE subreddit ilike %s AND username = %s"
        exact = "SELECT id FROM config WHERE LOWER(subreddit) = LOWER(%s) AND username = %s"
        self.assertIn(query, (legacy, exact))
        if query == legacy:
            pattern = "".join("." if c == "_" else ".*" if c == "%" else re.escape(c) for c in target)
            matches = lambda name: re.fullmatch(pattern, name, re.IGNORECASE) is not None
        else:
            matches = lambda name: name.lower() == target.lower()
        return next(((ident,) for ident, row in self.rows.items()
                     if row["owner"] == owner and matches(row["subreddit"])), None)

    def execute_sql(self, query, data):
        queries = {f"UPDATE config SET {column} = %s WHERE id = %s": column
                   for column in ("day_to_post", "mail_frequency")}
        self.assertIn(query, queries)
        value, ident = data
        self.rows[ident][queries[query]] = value

    def seed(self, include_exact=True):
        rows = [(12, "example_operator", "pythonxjava"), (21, "another_user", "python_java"),
                (22, "another_user", "pythonxjava"), (23, "EXAMPLE_OPERATOR", "python_java")]
        if include_exact:
            rows.append((11, "example_operator", "Python_Java"))
        self.rows = {ident: dict(owner=owner, subreddit=sub, day_to_post="unchanged",
                                 mail_frequency="unchanged") for ident, owner, sub in rows}

    def test_converted_frequency_targets_exact_subscription_at_sql_boundary(self):
        for context in ("observed-shape", Frequency.DAILY, Frequency.WEEKLY):
            for frequency in (Frequency.DAILY, Frequency.WEEKLY):
                for present in (True, False):
                    with self.subTest(context=context, frequency=frequency, present=present):
                        self.setUp()
                        if context != "observed-shape":
                            self.rendered_context(context)
                        self.root.body = self.root.body.replace("/r/python", "/r/python_java")
                        self.reply.body = frequency.value
                        self.seed(include_exact=present)
                        before = {ident: dict(row) for ident, row in self.rows.items()}
                        self.run_inbox()
                        expected = {ident: dict(row) for ident, row in before.items()}
                        if present:
                            expected[11].update(day_to_post=frequency.getAppropriateDayToPost().value,
                                                mail_frequency=frequency.value)
                        self.assertEqual(expected, self.rows)
                        self.sql.executeSqlFetchOne.assert_called_once_with(
                            "SELECT id FROM config WHERE LOWER(subreddit) = LOWER(%s) AND username = %s",
                            ("python_java", "example_operator"))
                        if present:
                            self.assertEqual([
                                call("UPDATE config SET day_to_post = %s WHERE id = %s",
                                     (frequency.getAppropriateDayToPost().value, 11)),
                                call("UPDATE config SET mail_frequency = %s WHERE id = %s",
                                     (frequency.value, 11))], self.sql.executeSql.call_args_list)
                            text = f"You will now get {frequency.value} recaps of python_java"
                            if frequency is Frequency.WEEKLY:
                                text += " on Sundays"
                        else:
                            self.sql.executeSql.assert_not_called()
                            text = "You don't have a config for python_java"
                        self.assertEqual([(self.client, text), (self.client, "read")], self.writes)
                        self.reply.reply.assert_called_once_with(text)
                        self.reply.mark_read.assert_called_once_with()
                        self.store.persistMessageInfo.assert_called_once_with(self.reply)
                        self.hm.receivedChatMessage.assert_not_called()
                        self.config.createDefaultConfigForSub.assert_not_called()
                        self.config.deleteExistingConfigsForUser.assert_not_called()
                        self.ptr.getSummarybotReddit.assert_not_called()
                        self.ptr.getMirrorbotReddit.assert_not_called()

    def test_legacy_frequency_retains_default_ilike_and_username_ownership(self):
        for frequency in (Frequency.DAILY, Frequency.WEEKLY):
            with self.subTest(frequency=frequency):
                self.setUp()
                self.seed()
                self.reply.subject = "re: Your Daily /r/python_java Roundup"
                self.reply.body = frequency.value
                before = {ident: dict(row) for ident, row in self.rows.items()}
                self.run_inbox()
                before[12].update(day_to_post=frequency.getAppropriateDayToPost().value,
                                  mail_frequency=frequency.value)
                self.assertEqual(before, self.rows)
                self.sql.executeSqlFetchOne.assert_called_once_with(
                    "SELECT id FROM config WHERE subreddit ilike %s AND username = %s",
                    ("python_java", "example_operator"))
                self.client.inbox.message.assert_not_called()


class ConvertedPmDeletionSqlTest(ConvertedPmFixture, unittest.TestCase):
    """Real routing, deletion, existence and config/ownership query bodies.

    SQL is simulated, not PostgreSQL execution evidence. Only SQL and outbound
    provider/account I/O are replaced; no broad config_util success mock.
    """
    rendered_links_context = ConvertedPmReplyTest.rendered_links_context

    def setUp(self):
        super().setUp()
        self.rows = {}
        self.deleted_ids = []
        self.const.PREMADE_USERNAME = "premade_{}"
        self.const.DayToPost = Enum("DayToPost", {"SUNDAY": "sunday"})
        self.const.DeliveryMethod = SimpleNamespace(REDDIT="REDDIT")
        model_path = Path(__file__).resolve().parents[1] / "model/config_models.py"
        model_tree = ast.parse(model_path.read_text())
        model_ns = dict(Const=self.const)
        exec(compile(ast.Module(body=[node for node in model_tree.body
                                     if isinstance(node, ast.ClassDef)
                                     and node.name in ("Config", "UserConfig")],
                                type_ignores=[]), str(model_path), "exec"), model_ns)
        user_ns = dict(
            dbe=self.sql, CONFIG_TABLE="config", ConfigTable=self.const.ConfigTable,
            MailFrequency=Frequency, DayToPost=self.const.DayToPost,
            SELECT_FIELDS_FOR_USER_CONFIG="SELECT c.id, c.username, c.mail_frequency, "
                                          "c.mail_time, c.subreddit, c.day_to_post, c.delivery_method FROM config c",
            config_models=SimpleNamespace(UserConfig=model_ns["UserConfig"]), logMessage=Mock())
        users = definitions("include/db/user_config_db_helper.py", user_ns)
        self.provider = Mock(side_effect=AssertionError("Provider existence lookup forbidden"))
        self.config = definitions("include/config_util/config_util.py", dict(
            Const=self.const, dbe=self.sql, logging=logging, logMessage=Mock(), logException=Mock(),
            cleanMessageBody=self.hm.cleanMessageBody, getSubreddit=self.provider,
            prawcore=SimpleNamespace(Redirect=LookupError, NotFound=LookupError, BadRequest=LookupError,
                                     Forbidden=PermissionError),
            psycopg2=SimpleNamespace(errors=SimpleNamespace(ForeignKeyViolation=RuntimeError)),
            getConfigIdsForUsername=users.getConfigIdsForUsername))
        user_ns["config_util"] = self.config
        self.hm_ns.update(config_util=self.config, ucdb=users)
        self.hm.receivedChatMessage = self.hm_ns["receivedChatMessage"]
        self.cmd_ns["config_util"] = self.config
        self.sql.executeSqlFetchAll.side_effect = self.fetch_all
        self.sql.executeSqlFetchOne.side_effect = self.fetch_one
        self.sql.executeSql.side_effect = self.execute_sql

    def seed(self, *rows):
        self.rows = {ident: (ident, owner, "weekly", 7, sub, "sunday", "REDDIT")
                     for ident, owner, sub in rows}

    def fetch_all(self, query, data):
        normalized = " ".join(query.lower().split())
        if normalized.endswith("where lower(c.username) = lower(%s)"):
            return [row for row in self.rows.values() if row[1].lower() == data[0].lower()]
        if normalized == "select id from config where lower(username) = lower(%s)":
            return [(row[0],) for row in self.rows.values() if row[1].lower() == data[0].lower()]
        self.fail("Unexpected SQL read: " + query)

    def fetch_one(self, query, data):
        self.assertEqual("SELECT (subreddit) FROM config WHERE LOWER(subreddit) = LOWER(%s)", query)
        return next(((row[4],) for row in self.rows.values()
                     if row[4].lower() == data[0].lower()), None)

    def execute_sql(self, query, data):
        normalized = " ".join(query.lower().split())
        self.assertTrue(normalized.startswith("delete from config where id in %s"), query)
        ids, target = data
        if normalized.endswith("and subreddit ilike %s"):
            pattern = "".join("." if c == "_" else ".*" if c == "%" else re.escape(c) for c in target)
            matches = lambda name: re.fullmatch(pattern, name, flags=re.IGNORECASE) is not None
        else:
            self.assertTrue(normalized.endswith("and lower(subreddit) = lower(%s)"), query)
            matches = lambda name: name.lower() == target.lower()
        for ident, row in list(self.rows.items()):
            if ident in ids and matches(row[4]):
                self.deleted_ids.append(ident)
                del self.rows[ident]

    def assert_deleted(self, expected):
        self.assertEqual(expected, self.deleted_ids)
        self.assertEqual([(self.client, "deleted"), (self.client, "read")], self.writes)
        self.store.persistMessageInfo.assert_called_once_with(self.reply)
        self.provider.assert_not_called()

    def test_missing_subscription_never_guesses_creates_or_deletes_another(self):
        for context in (None, Frequency.DAILY, Frequency.WEEKLY):
            for target in ("pythonoverridejava", "python_java", "stop", "missing"):
                with self.subTest(context=context, target=target):
                    self.setUp()
                    if context:
                        self.rendered_context(context)
                    else:
                        self.rendered_links_context()
                    self.seed((12, "example_operator", "pythonjava"), (13, "example_operator", "pythonxjava"),
                              (21, "other", target))
                    before = dict(self.rows)
                    self.reply.body = "delete /r/" + target
                    self.run_inbox()
                    self.assert_deleted([])
                    self.assertEqual(before, self.rows)
                    self.sql.executeSql.assert_not_called()
                    self.sql.executeSqlFetchOne.assert_not_called()
                    self.hm_ns["rw"].addToReplyMessage.assert_called_once_with(
                        f"You are not subscribed to roundups for {target}", "example_operator", "info")

    def test_bare_delete_aliases_delete_all_and_only_this_users_subscriptions(self):
        for context in ("observed", Frequency.DAILY, Frequency.WEEKLY):
            for command in ("delete", "stop", "unsubscribe"):
                with self.subTest(context=context, command=command):
                    self.setUp()
                    if context != "observed":
                        self.rendered_context(context)
                    self.seed((11, "example_operator", "python_java"), (12, "example_operator", "pythonxjava"),
                              (13, "example_operator", "stop"), (21, "other", "python_java"),
                              (22, "other", "pythonxjava"), (23, "other", "stop"))
                    self.reply.body = command
                    self.run_inbox()
                    self.assert_deleted([11, 12, 13])
                    self.assertEqual({21, 22, 23}, set(self.rows))
                    self.sql.executeSqlFetchOne.assert_not_called()
                    for sql_call in self.sql.executeSql.call_args_list:
                        self.assertIn("LOWER(subreddit) = LOWER(%s)", sql_call.args[0])

    def test_link_batch_bare_commands_leave_everything_untouched(self):
        for command in ("delete", "stop", "unsubscribe", "daily", "weekly"):
            with self.subTest(command=command):
                self.setUp()
                self.rendered_links_context()
                self.seed((11, "example_operator", "python"), (21, "other", "python"))
                self.reply.body = command
                self.run_inbox()
                self.assert_untouched({11, 21})

    def assert_untouched(self, ids):
        self.assertEqual(ids, set(self.rows))
        self.assertEqual([], self.deleted_ids)
        self.sql.executeSql.assert_not_called()
        self.sql.executeSqlFetchAll.assert_not_called()
        self.sql.executeSqlFetchOne.assert_not_called()
        self.store.persistMessageInfo.assert_not_called()
        self.assertEqual([], self.writes)
        self.reply.reply.assert_not_called()
        self.reply.mark_read.assert_not_called()
        self.provider.assert_not_called()

    def test_raw_punctuation_is_rejected_before_any_sql_persistence_or_acknowledgement(self):
        for context in (None, Frequency.DAILY, Frequency.WEEKLY):
            for body in ("delete python,java", "delete python.java", "delete python\\java",
                         "stop python,java", "unsubscribe python.java", "delete python;java",
                         "delete py'thon", "delete `python`", "delete <python>", "delete python%java"):
                with self.subTest(context=context, body=body):
                    self.setUp()
                    if context:
                        self.rendered_context(context)
                    else:
                        self.rendered_links_context()
                    self.seed((11, "example_operator", "pythonjava"), (12, "example_operator", "python"),
                              (21, "other", "pythonjava"))
                    self.reply.body = body
                    self.run_inbox()
                    self.assert_untouched({11, 12, 21})

    def test_duplicate_check_is_enforced_for_every_converted_target(self):
        for context in (None, Frequency.DAILY, Frequency.WEEKLY):
            for target in ("python_java", "pythonoverridejava", "delete", "stop", "unsubscribe"):
                with self.subTest(context=context, target=target):
                    self.setUp()
                    if context:
                        self.rendered_context(context)
                    else:
                        self.rendered_links_context()
                    self.seed((11, "example_operator", target))
                    self.reply.body = "delete " + target
                    ack = dict(self.fixture["reply"], id="ack", name="t4_ack", author="summarybot-delivery",
                               dest="example_operator", body="ack", parent_id=self.reply.fullname,
                               created_utc=self.reply.created_utc + 1)
                    self.root.replies.append(self.message(ack))
                    self.run_inbox()
                    self.assertEqual({11}, set(self.rows))
                    self.sql.executeSql.assert_not_called()
                    self.sql.executeSqlFetchAll.assert_not_called()
                    self.sql.executeSqlFetchOne.assert_not_called()
                    self.provider.assert_not_called()
                    self.assertEqual([], self.writes)

    def test_legacy_delete_retains_control_word_filter_and_default_sql_semantics(self):
        self.seed((11, "example_operator", "python"), (12, "example_operator", "stop"), (21, "other", "python"))
        self.reply.subject = "delete stop python"
        self.reply.body = "legacy request"
        self.run_inbox()
        self.assert_deleted([11])
        self.assertEqual({12, 21}, set(self.rows))
        self.sql.executeSql.assert_called_once_with(
            "DELETE FROM config WHERE id in %s  AND subreddit ilike %s ", ((11, 12), "python"))
        self.sql.executeSqlFetchOne.assert_called_once()

    def test_command_words_are_single_explicit_targets_not_legacy_control_tokens(self):
        for context in (None, Frequency.DAILY, Frequency.WEEKLY):
            for target in ("stop", "unsubscribe", "delete"):
                for prefix in ("", "/r/", "r/"):
                    with self.subTest(context=context, target=target, prefix=prefix):
                        self.setUp()
                        if context:
                            self.rendered_context(context)
                        else:
                            self.rendered_links_context()
                        self.seed((11, "example_operator", target.upper()), (12, "example_operator", "python"),
                                  (21, "other", target))
                        self.reply.body = "delete " + prefix + target
                        self.run_inbox()
                        self.assert_deleted([11])
                        self.assertEqual({12, 21}, set(self.rows))
                        self.sql.executeSqlFetchOne.assert_not_called()

    def test_override_target_uses_subscription_authority_without_existence_cleanup(self):
        for context in (None, Frequency.DAILY, Frequency.WEEKLY):
            with self.subTest(context=context):
                self.setUp()
                if context:
                    self.rendered_context(context)
                else:
                    self.rendered_links_context()
                self.seed((11, "example_operator", "PythonoverrideJava"), (21, "other", "pythonoverridejava"))
                self.reply.body = " DELETE /r/PythonoverrideJava "
                self.run_inbox()
                self.assert_deleted([11])
                self.assertEqual({21}, set(self.rows))
                self.sql.executeSqlFetchOne.assert_not_called()

    def test_underscore_target_is_exact_and_owner_scoped_at_sql_boundary(self):
        for context in ("observed", None, Frequency.DAILY, Frequency.WEEKLY):
            for command in ("delete", "stop", "unsubscribe"):
                for bot in ("summarybot-delivery", "subredditsummarybot"):
                    with self.subTest(context=context, command=command, bot=bot):
                        self.setUp()
                        if context is None:
                            self.rendered_links_context()
                        elif context != "observed":
                            self.rendered_context(context)
                        self.root.author = Username(bot)
                        self.reply.dest = bot
                        self.seed((11, "example_operator", "Python_Java"), (12, "example_operator", "pythonxjava"),
                                  (21, "another_user", "python_java"), (22, "another_user", "pythonxjava"))
                        self.reply.body = command + " /r/PYTHON_JAVA"
                        self.commands.checkMessages(reddit=self.client, botUsername=bot)
                        self.assert_deleted([11])
                        self.assertEqual({12, 21, 22}, set(self.rows))
                        self.sql.executeSql.assert_called_once_with(
                            "DELETE FROM config WHERE id in %s  AND LOWER(subreddit) = LOWER(%s) ",
                            ((11, 12), "python_java"))
                        self.sql.executeSqlFetchOne.assert_not_called()


if __name__ == "__main__":
    unittest.main()
