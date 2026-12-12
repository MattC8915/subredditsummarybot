"""Network/DB/credential-free execution of real inbox function bodies.

Legacy module imports eagerly load service configuration. Compile the selected
production definitions instead, replacing only their external dependencies.
"""
import ast
import datetime
import logging
import os
from pathlib import Path
import re
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[2]
DELIVERY = "summarybot-delivery"


def definitions(relative_path, namespace):
    path = ROOT / relative_path
    tree = ast.parse(path.read_text())
    nodes: list[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            nodes.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            if node.value is None:
                continue
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    namespace[target.id] = value
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return SimpleNamespace(**namespace)


class SenderInboxTest(unittest.TestCase):

    def setUp(self):
        self.original = Mock(name='original')
        self.mirror = Mock(name='mirror')
        self.delivery = Mock(name='delivery')
        self.ptr = SimpleNamespace(getSummarybotReddit=Mock(return_value=self.original), getMirrorbotReddit=Mock(return_value=self.mirror))
        self.const = SimpleNamespace(OPERATOR_REDDIT_USERNAME='', SUMMARY_BOT_USERNAME='subredditsummarybot', MIRRORBOT_USERNAME='excluded_companion', REDDIT_COMMENT_PREFIX='t1_', ROUNDUP_MESSAGE_SUBJECT_PATTERN='your weekly /r/(\\w+) roundup', BETA_MESSAGE='beta', ROUNDUP_SUBJECT='roundup')
        self.hm = definitions('include/reddit/handle_messages.py', dict(ptr=self.ptr, Const=self.const, log=Mock(), logging=logging, re=re, ServerError=RuntimeError))

    def testExplicitInboxClientRetainsMessageAccountBinding(self):
        message = Mock(_reddit=self.delivery)
        self.delivery.inbox.unread.return_value = [message]
        result = list(self.hm.getInboxMessages(reddit=self.delivery))
        self.assertEqual([message], result)
        self.assertIs(self.delivery, result[0]._reddit)
        self.delivery.inbox.unread.assert_called_once_with(limit=None)
        self.ptr.getSummarybotReddit.assert_not_called()
        self.ptr.getMirrorbotReddit.assert_not_called()

    def message(self, **kwargs):
        values = dict(id='reply', fullname='t4_reply', first_message_name='t4_root', author='reader', subject='your weekly /r/python roundup', body='stop', replies=[], created_utc=2)
        values.update(kwargs)
        return SimpleNamespace(**values)

    def testAlreadyRepliedUsesSenderIdentityAndSenderThreadLookup(self):
        later_reply = self.message(id='later', author=DELIVERY, created_utc=3)
        child = self.message(id='child', replies=[])
        message = self.message(replies=[child])
        root = self.message(id='root', author=DELIVERY, replies=[message, later_reply], created_utc=1)
        self.delivery.inbox.message.return_value = root
        self.assertTrue(self.hm.alreadyReplied(message, reddit=self.delivery, botUsername=DELIVERY))
        self.delivery.inbox.message.assert_called_once_with('root')
        self.ptr.getSummarybotReddit.assert_not_called()
        self.ptr.getMirrorbotReddit.assert_not_called()

    def testSenderReplyDetectionDoesNotConfuseOriginalBotWithSender(self):
        message = self.message(replies=[self.message(author='subredditsummarybot')], first_message_name=None)
        self.assertFalse(self.hm.alreadyReplied(message, reddit=self.delivery, botUsername=DELIVERY))
        message.replies = [self.message(author=DELIVERY)]
        self.assertTrue(self.hm.alreadyReplied(message, reddit=self.delivery, botUsername=DELIVERY))

    def testSummarybotReplyIdentityDefaultsRemainAvailable(self):
        self.assertTrue(self.hm.alreadyReplied(self.message(replies=[self.message(author="subredditsummarybot")])) )

    def commands(self):
        post_namespace = dict(logging=logging, logMessage=Mock(), isVps=lambda: True)
        replies = definitions('include/reddit/post_to_reddit.py', post_namespace)
        config = Mock()
        warning = Mock()
        warning.send_warning_reply.side_effect = lambda author, item: replies.replyToRedditObject(item, 'deleted')
        self.hm.delete_message_received.__globals__.update(config_util=config, ucdb=SimpleNamespace(getConfigsForUser=lambda *a, **k: []), rw=warning)
        store = SimpleNamespace(isNewMessage=Mock(return_value=True), persistMessageInfo=Mock())
        namespace = dict(handle_messages=self.hm, post_to_reddit=replies, message_db_helper=store, logMessage=Mock(), logging=logging, datetime=datetime, ServerError=RuntimeError, sane_lstrip=lambda text, prefix: text[len(prefix):] if text.startswith(prefix) else text)
        commands = definitions('include/top_level_commands/commands.py', namespace)
        namespace['attachConfigIdToRRUser'] = Mock()
        return (commands, store)

    def testCommandsUseBoundSenderForDeleteReplyAndMarkRead(self):
        commands, store = self.commands()
        message = self.message(author=SimpleNamespace(name='reader'))
        writes = []
        message._reddit = self.delivery
        message.reply = lambda text: writes.append((message._reddit, text))
        message.mark_read = lambda: writes.append((message._reddit, 'read'))
        self.delivery.inbox.unread.return_value = [message]
        commands.checkMessages(reddit=self.delivery, botUsername=DELIVERY)
        self.assertEqual([(self.delivery, 'deleted'), (self.delivery, 'read')], writes)
        store.persistMessageInfo.assert_called_once_with(message)
        self.ptr.getSummarybotReddit.assert_not_called()
        self.ptr.getMirrorbotReddit.assert_not_called()

    def testDeliveryIdentityIsIgnoredByInboxAndChatBotFilters(self):
        commands, store = self.commands()
        self.assertTrue(commands.shouldIgnoreAuthor('Summarybot-Delivery'))
        self.assertTrue(self.hm.shouldNotRespond('Summarybot-Delivery'))
        message = self.message(author=SimpleNamespace(name=DELIVERY), body='stop override')
        self.delivery.inbox.unread.return_value = [message]
        commands.checkMessages(reddit=self.delivery, botUsername=DELIVERY)
        store.persistMessageInfo.assert_not_called()

    def testKnownProviderSubjectBodyShapeIsClassifiedAsChat(self):
        message = self.message(subject='[direct chat room]', body='**Original subject**\n\nbody')
        self.assertTrue(self.hm.isChatInvite(message))

    def testDirectChatStopUsesExistingHandlerAndBoundReply(self):
        commands, store = self.commands()
        message = self.message(author=SimpleNamespace(name='reader'), subject='[direct chat room]', body='stop', first_message_name=None)
        writes = []
        message._reddit = self.delivery
        message.reply = lambda text: writes.append((message._reddit, text))
        message.mark_read = lambda: writes.append((message._reddit, 'read'))
        self.delivery.inbox.unread.return_value = [message]
        commands.checkMessages(reddit=self.delivery, botUsername=DELIVERY)
        self.assertEqual([(self.delivery, 'deleted'), (self.delivery, 'read')], writes)
        store.persistMessageInfo.assert_called_once_with(message)
        self.ptr.getSummarybotReddit.assert_not_called()

    def testCommandsDetectPriorSenderReplyWithoutReplyingAgain(self):
        commands, _ = self.commands()
        message = self.message(author=SimpleNamespace(name='reader'), replies=[self.message(author=DELIVERY)], reply=Mock(), mark_read=Mock())
        self.delivery.inbox.unread.return_value = [message]
        commands.checkMessages(reddit=self.delivery, botUsername=DELIVERY)
        message.reply.assert_not_called()
        self.ptr.getSummarybotReddit.assert_not_called()


    def testSummarybotInboxIsTheDefault(self):
        self.hm.getInboxMessages()
        self.original.inbox.unread.assert_called_once_with(limit=None)


class SenderFactoryTest(unittest.TestCase):

    def setUp(self):
        self.env = patch.object(os, 'environ', {})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.namespace: dict = dict(os=os, DELIVERY_BOT_USERNAME=DELIVERY)
        self.ptr = definitions('include/reddit/post_to_reddit.py', self.namespace)
        self.transport = ModuleType('reddit.reddit_pm_transport')
        self.factory = Mock()
        setattr(self.transport, 'createRedditPmClientForSender', self.factory)
        self.reddit_package = ModuleType('reddit')
        self.reddit_package.__path__ = []
        self.modules = patch.dict(sys.modules, {'reddit': self.reddit_package, 'reddit.reddit_pm_transport': self.transport})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def config(self):
        return {'SUMMARYBOT_DELIVERY_' + key: value for key, value in dict(CLIENT_ID='synthetic-export-value', CLIENT_SECRET='synthetic-secret', USERNAME=DELIVERY, PASSWORD='synthetic-password', USER_AGENT='unit-test').items()}

    def testPartialConfigurationFailsClearlyBeforeFactoryEvenWithCachedClient(self):
        for field in self.config():
            for cached in (None, object()):
                with self.subTest(field=field, cached=cached is not None):
                    env = self.config()
                    del env[field]
                    self.namespace['delivery_reddit'] = cached
                    with patch.dict(os.environ, env, clear=True):
                        with self.assertRaisesRegex(ValueError, field):
                            self.ptr.getDeliveryReddit()
        self.factory.assert_not_called()

    def testFullyConfiguredSenderIsCachedEvenWhenAssignmentsDisabled(self):
        client = object()
        self.factory.return_value = SimpleNamespace(reddit=client)
        with patch.dict(os.environ, self.config()):
            os.environ['REDDIT_PM_ENABLED_SENDERS'] = 'subredditsummarybot'
            self.assertIs(client, self.ptr.getDeliveryReddit())
            self.assertIs(client, self.ptr.getDeliveryReddit())
        self.factory.assert_called_once_with(DELIVERY)

    def testOnlyExactDeliveryUsernameIsAccepted(self):
        for username in ('other-bot', 'Summarybot-Delivery', 'summarybot-delivery '):
            with self.subTest(username=username), patch.dict(os.environ, self.config()):
                os.environ['SUMMARYBOT_DELIVERY_USERNAME'] = username
                with self.assertRaisesRegex(ValueError, 'must be exactly summarybot-delivery'):
                    self.ptr.getDeliveryReddit()
        self.factory.assert_not_called()

    def testBlankValuesFailClearlyWithoutLeakingOtherValues(self):
        for field in self.config():
            with self.subTest(field=field), patch.dict(os.environ, self.config()):
                os.environ[field] = ' '
                with self.assertRaisesRegex(ValueError, field) as error:
                    self.ptr.getDeliveryReddit()
                self.assertNotIn('synthetic-secret', str(error.exception))
                self.assertNotIn('synthetic-password', str(error.exception))
        self.factory.assert_not_called()

    def runMessages(self, check_messages=None, session=None, log_exception=None):
        session = session if session is not None else Mock()
        check_messages = check_messages if check_messages is not None else Mock()
        namespace = dict(getDeliveryReddit=self.ptr.getDeliveryReddit, DELIVERY_BOT_USERNAME=DELIVERY, checkMessages=check_messages, setCurrentMode=Mock(), createScoreRefreshSession=lambda: session, logException=log_exception if log_exception is not None else Mock())
        definitions('freshBot.py', namespace)
        tree = ast.parse((ROOT / 'freshBot.py').read_text())
        branch = next((node for node in ast.walk(tree) if isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and (ast.dump(node.test.left) == ast.dump(ast.parse('sys.argv[1]', mode='eval').body)) and isinstance(node.test.comparators[0], ast.Constant) and (node.test.comparators[0].value == 'messages')))
        try:
            exec(compile(ast.Module(body=branch.body, type_ignores=[]), 'freshBot.py', 'exec'), namespace)
        finally:
            session.close.assert_called_once_with()
        return (check_messages, session)

    def testMessagesCliAttemptsEveryInboxBeforeRaisingAccountErrors(self):
        client = object()
        self.factory.return_value = SimpleNamespace(reddit=client)
        for failed_indexes in ((0,), (1,), (0, 1)):
            with self.subTest(failed_indexes=failed_indexes), patch.dict(os.environ, self.config()):
                self.namespace['delivery_reddit'] = None
                session = Mock()
                errors = {index: RuntimeError('inbox failure %s' % index) for index in failed_indexes}
                checks = Mock(side_effect=[errors.get(index) for index in range(2)])
                log_exception = Mock()
                with self.assertRaises(RuntimeError) as caught:
                    self.runMessages(checks, session, log_exception)
                self.assertEqual([call(refreshSession=session), call(refreshSession=session, reddit=client, botUsername=DELIVERY)], checks.call_args_list)
                self.assertIs(errors[failed_indexes[0]], caught.exception)
                self.assertEqual(list(errors.values()), [entry.args[0] for entry in log_exception.call_args_list])
                self.assertTrue(all((entry.args[1] for entry in log_exception.call_args_list)))

    def testAccountFailureDoesNotHideDeliveryConfigurationFailure(self):
        session = Mock()
        original_error = RuntimeError('original unavailable')
        checks = Mock(side_effect=[original_error, None])
        log_exception = Mock()
        with patch.dict(os.environ, {'SUMMARYBOT_DELIVERY_USERNAME': DELIVERY}):
            with self.assertRaises(RuntimeError) as caught:
                self.runMessages(checks, session, log_exception)
        self.assertIs(original_error, caught.exception)
        self.assertEqual([call(refreshSession=session)], checks.call_args_list)
        self.assertEqual(2, log_exception.call_count)
        self.assertIs(original_error, log_exception.call_args_list[0].args[0])
        self.assertIsInstance(log_exception.call_args_list[1].args[0], ValueError)
        self.assertIn('Incomplete summarybot-delivery', str(log_exception.call_args_list[1].args[0]))
        self.factory.assert_not_called()

    def testClosingFailureDoesNotReplaceInboxFailure(self):
        session = Mock()
        close_error = RuntimeError('close failed')
        session.close.side_effect = close_error
        inbox_error = RuntimeError('original unavailable')
        checks = Mock(side_effect=[inbox_error, None])
        log_exception = Mock()
        with self.assertRaises(RuntimeError) as caught:
            self.runMessages(checks, session, log_exception)
        self.assertIs(inbox_error, caught.exception)
        self.assertEqual([inbox_error, close_error], [entry.args[0] for entry in log_exception.call_args_list])
        self.assertEqual(1, checks.call_count)

    def testMessagesCliPollsConfiguredSenderWhenAssignmentsDisabled(self):
        client = object()
        self.factory.return_value = SimpleNamespace(reddit=client)
        with patch.dict(os.environ, self.config()):
            os.environ['REDDIT_PM_ENABLED_SENDERS'] = 'subredditsummarybot'
            checks, session = self.runMessages()
        self.assertEqual([call(refreshSession=session), call(refreshSession=session, reddit=client, botUsername=DELIVERY)], checks.call_args_list)

    def testMessagesCliWithoutConfigurationPollsOnlySummarybot(self):
        checks, session = self.runMessages()
        self.assertEqual([call(refreshSession=session)], checks.call_args_list)
        self.factory.assert_not_called()

    def testMessagesCliFailsClearlyForPartialConfigurationAndClosesSession(self):
        with patch.dict(os.environ, {'SUMMARYBOT_DELIVERY_USERNAME': DELIVERY}):
            with self.assertRaisesRegex(ValueError, 'Incomplete summarybot-delivery'):
                self.runMessages()
        self.factory.assert_not_called()

    def testNoSenderConfigurationDoesNotInitializeAnyClient(self):
        self.assertIsNone(self.ptr.getDeliveryReddit())
        self.factory.assert_not_called()

    def testReadRotationUsesOnlyDedicatedReader(self):
        reader = object()
        self.namespace["getReaderReddit"] = Mock(return_value=reader)
        self.namespace["getSummarybotReddit"] = Mock(side_effect=AssertionError("writer used for reads"))
        self.assertEqual([reader], self.ptr.getAllRedditObjects())

    def testFactoryFailureIsNotHiddenByOriginalAccountFallback(self):
        self.factory.side_effect = RuntimeError('client unavailable')
        with patch.dict(os.environ, self.config()):
            with self.assertRaisesRegex(RuntimeError, 'client unavailable'):
                self.ptr.getDeliveryReddit()
        self.assertIsNone(self.namespace['delivery_reddit'])


if __name__ == "__main__":
    unittest.main()
