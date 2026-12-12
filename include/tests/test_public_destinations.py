"""Fork destination regressions. No provider or database access is permitted."""
import datetime
import ast
import json
import logging
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reddit import post_to_reddit
from roundup import create_and_send_roundup
from util import Const
from util import url_util


ROOT = Path(__file__).resolve().parents[2]


def loadFunction(path, name, namespace):
    """Exercise CLI/chat functions without their import-time runtime wiring."""
    tree = ast.parse((ROOT / path).read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[function], type_ignores=[]), path, 'exec'), namespace)
    return namespace[name]


class PublicDestinationTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for target in ('socket.socket.connect', 'socket.socket.connect_ex', 'psycopg2.connect'):
            self.stack.enter_context(patch(target, side_effect=AssertionError('External I/O blocked')))

    def testCreateMultiUsesConfiguredAccountAndRefusesUnsetAccount(self):
        writer = Mock()
        const = SimpleNamespace(SUMMARY_BOT_USERNAME='fork_bot')
        namespace = dict(Const=const, MatcherType=SimpleNamespace(POST='post'),
                         getSummarybotReddit=Mock(return_value=writer),
                         getSubsForMulti=Mock(return_value=[]), getAllSubs=Mock(return_value=[]),
                         chunks=lambda items, size: [])
        create_multi = loadFunction('freshBot.py', 'createMulti', namespace)
        create_multi('post')
        writer.multireddit.assert_called_once_with(redditor='fork_bot', name='p2')
        namespace['getSummarybotReddit'].reset_mock()
        const.SUMMARY_BOT_USERNAME = ''
        with self.assertRaisesRegex(ValueError, 'SUMMARYBOT_USERNAME'):
            create_multi('post')
        namespace['getSummarybotReddit'].assert_not_called()

    def testChatDevelopmentReplyGateUsesConfiguredOperatorOnly(self):
        for operator, user, production, sends in (
                ('fork_operator', 'fork_operator', False, True),
                ('fork_operator', 'example_operator', False, False),
                ('', 'example_operator', False, False), ('', '', False, False),
                ('', 'reader', True, True)):
            with self.subTest(operator=operator, user=user, production=production):
                requests = Mock()
                requests.put.return_value.status_code = 200
                def create_config(user, message, unused, success_configs, event_id):
                    success_configs.add('python')
                    return True
                namespace = dict(Const=SimpleNamespace(OPERATOR_REDDIT_USERNAME=operator),
                                 datetime=datetime, json=json, logging=logging, time=Mock(), requests=requests,
                                 getSleepInterval=lambda: 0, logMessage=Mock(), logException=Mock(),
                                 isVps=lambda: production, shouldIgnoreAuthor=lambda name: False,
                                 getUsernameFromChat=lambda event: user,
                                 getUserFromMessage=lambda event, others: user,
                                 createConfigFromChat=create_config, notifyError=Mock())
                process = loadFunction('include/top_level_commands/commands.py', 'processRoomMessages', namespace)
                events = [{'type': 'm.room.member', 'sender': 'member'},
                          {'type': 'm.room.message', 'sender': 'member', 'event_id': 'event',
                           'content': {'body': 'python'}}]
                self.assertTrue(process('room', {}, {'timeline': {'events': events}}))
                self.assertEqual(int(sends), requests.put.call_count)

    def testMalformedUrlRaisesWithoutEnteringDebugger(self):
        with patch('builtins.breakpoint', side_effect=AssertionError('Debugger must not run')):
            with self.assertRaises(TypeError):
                url_util.parseUrl(42)

    def testBotUsernameHasNoImplicitOriginalAccount(self):
        import os
        import runpy
        with patch.dict(os.environ, {}, clear=True):
            constants = runpy.run_path(str(ROOT / 'include/util/Const.py'))
        self.assertEqual('', constants['SUMMARY_BOT_USERNAME'])

    def testDumpRecoveryRequiresValidExplicitDestinationAndSendPermission(self):
        for subreddit, allowed, expected in (
                (None, True, False), ('', True, False), ('/r/fork_dump', True, False),
                ('fork_dump+other', True, False), ('ab', True, False),
                ('x' * 22, True, False), ('fork_dump\n', True, False),
                (' fork_dump', True, False), ('fork_dump', False, False),
                ('Fork_dump', True, True)):
            with self.subTest(subreddit=subreddit, allowed=allowed), \
                    patch.dict('os.environ', {} if subreddit is None else {'SUMMARYBOT_DUMP_SUBREDDIT': subreddit}, clear=True), \
                    patch.object(post_to_reddit, 'allowSend', return_value=allowed), \
                    patch.object(post_to_reddit, 'isVps', return_value=True), \
                    patch.object(post_to_reddit, 'getSubreddit') as get_sub, \
                    patch.object(post_to_reddit, 'getSummarybotReddit', return_value=Mock()) as writer, \
                    patch.object(post_to_reddit, 'notifyError'), \
                    patch.object(post_to_reddit, 'getDumpPostLastUpdated', return_value=datetime.date(2000, 1, 1)) as last_updated, \
                    patch.object(post_to_reddit, 'setDumpPostId') as set_id:
                error = RuntimeError('TOO_MANY_COMMENTS')
                reply = Mock()
                reply.reply.side_effect = error
                get_sub.return_value.submit.return_value.id = 'newdump'
                with self.assertRaises(RuntimeError) as raised:
                    post_to_reddit.replyToRedditObject(reply, 'body')
                self.assertIs(error, raised.exception)
                if expected:
                    get_sub.assert_called_once_with(subreddit, writer.return_value)
                    get_sub.return_value.submit.assert_called_once_with('Roundup Post')
                    set_id.assert_called_once_with('newdump')
                else:
                    get_sub.assert_not_called()
                    writer.assert_not_called()
                    set_id.assert_not_called()
                    last_updated.assert_not_called()

    def testSpecialRoundupUsesOnlyConfiguredOperator(self):
        config = SimpleNamespace(username='premade', subreddit='example_sub',
                                 delivery_method=Const.DeliveryMethod.REDDIT, is_special=True)
        for operator in ('fork_operator', ''):
            with self.subTest(operator=operator), \
                    patch.object(Const, 'OPERATOR_REDDIT_USERNAME', operator), \
                    patch.object(create_and_send_roundup.dbe, 'executeSqlFetchOne', return_value=None), \
                    patch.object(create_and_send_roundup, 'renderRoundupBody', return_value='body'), \
                    patch.object(create_and_send_roundup, 'get_last_x_days', return_value=[datetime.date(2026, 9, 21)]), \
                    patch.object(post_to_reddit, 'sendMessageToRedditor') as send:
                create_and_send_roundup.sendRoundup('Special', {'matcher': 'body'}, 'premade', config,
                                                   Const.MailFrequency.WEEKLY, postfix='postfix', roundup_id=7)
                if operator:
                    send.assert_called_once_with(operator, 'Special roundup: example_sub',
                                                 Const.getBaseUrl() + '/roundups/7', roundup_id=7)
                else:
                    send.assert_not_called()
