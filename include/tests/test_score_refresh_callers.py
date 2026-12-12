import ast
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def parse(relativePath):
    return ast.parse((PROJECT_ROOT / relativePath).read_text())


def getFunction(tree, name):
    return next(node for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


def getCallName(callNode):
    if isinstance(callNode.func, ast.Name):
        return callNode.func.id
    if isinstance(callNode.func, ast.Attribute):
        return callNode.func.attr
    return None


def getCalls(node, name):
    return [candidate for candidate in ast.walk(node)
            if isinstance(candidate, ast.Call) and getCallName(candidate) == name]


def commandName(ifNode):
    test = ifNode.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return None
    if len(test.comparators) != 1 or not isinstance(test.comparators[0], ast.Constant):
        return None
    left = test.left
    if not isinstance(left, ast.Subscript) or not isinstance(left.value, ast.Attribute):
        return None
    if not isinstance(left.value.value, ast.Name) or left.value.value.id != "sys" or left.value.attr != "argv":
        return None
    return test.comparators[0].value


def getCommandBody(mainFunction, command):
    for candidate in ast.walk(mainFunction):
        if isinstance(candidate, ast.If) and commandName(candidate) == command:
            return ast.Module(body=candidate.body, type_ignores=[])
    raise AssertionError(f"Command branch not found: {command}")


def keywordIsSession(callNode, keywordName="refreshSession"):
    for keyword in callNode.keywords:
        if keyword.arg == keywordName:
            return isinstance(keyword.value, ast.Name) and keyword.value.id == "refreshSession"
    return False


class FreshBotSessionLifetimeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = getFunction(parse("freshBot.py"), "main")

    def assertOneSessionAroundCalls(self, command, expectedCalls):
        body = getCommandBody(self.main, command)
        self.assertEqual(1, len(getCalls(body, "createScoreRefreshSession")), command)
        self.assertEqual(1, len(getCalls(body, "closeScoreRefreshSession")), command)
        for functionName, expectedCount in expectedCalls.items():
            calls = getCalls(body, functionName)
            self.assertEqual(expectedCount, len(calls), (command, functionName))
            self.assertTrue(all(keywordIsSession(call) for call in calls), (command, functionName))

        tryNodes = [node for node in ast.walk(body) if isinstance(node, ast.Try)]
        self.assertTrue(any(getCalls(ast.Module(body=node.finalbody, type_ignores=[]),
                                     "closeScoreRefreshSession") for node in tryNodes), command)

    def testMessagesSharesOneSessionAcrossBothBotPasses(self):
        self.assertOneSessionAroundCalls("messages", {"checkMessages": 1})

    def testRecurringUsesOneSession(self):
        self.assertOneSessionAroundCalls("recurring", {"makeRecurringPosts": 1})

    def testUpdateFlairSharesOneSessionAcrossPostsAndComments(self):
        self.assertOneSessionAroundCalls("updateflair", {"updateFlairAndScore": 2})

    def testDailyMailUsesOneSessionAcrossTargetedAndScheduledPaths(self):
        self.assertOneSessionAroundCalls("dailymail", {"sendDailyMail": 2})

    def testWeeklyMailUsesOneSessionAcrossTargetedAndScheduledPaths(self):
        self.assertOneSessionAroundCalls("weeklymail", {"sendWeeklyMail": 2})


class CommandSessionPropagationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.commandsTree = parse("include/top_level_commands/commands.py")
        cls.roundupTree = parse("include/roundup/create_and_send_roundup.py")
        cls.recurringTree = parse("include/top_level_commands/recurring_posts.py")

    def assertFunctionCallsPassSession(self, tree, functionName, calledName, expectedCount):
        function = getFunction(tree, functionName)
        calls = getCalls(function, calledName)
        self.assertEqual(expectedCount, len(calls), (functionName, calledName))
        self.assertTrue(all(keywordIsSession(call) for call in calls), (functionName, calledName))

    def testMessageTriggeredRoundupsReceiveSession(self):
        self.assertFunctionCallsPassSession(self.commandsTree, "checkMessages", "sendDailyMail", 1)
        self.assertFunctionCallsPassSession(self.commandsTree, "checkMessages", "sendWeeklyMail", 1)

    def testDailyAndWeeklyForwardSessionToRoundupCreation(self):
        self.assertFunctionCallsPassSession(self.commandsTree, "sendDailyMail", "createRoundups", 1)
        self.assertFunctionCallsPassSession(self.commandsTree, "sendWeeklyMail", "createRoundups", 1)

    def testUpdateFlairForwardsSessionToEveryRefresh(self):
        self.assertFunctionCallsPassSession(self.commandsTree, "updateFlairAndScore", "updatePostScores", 1)

    def testRoundupCreationForwardsSessionToPostsAndComments(self):
        self.assertFunctionCallsPassSession(self.roundupTree, "createRoundups", "updatePostScores", 2)

    def testUpdatePostScoresDelegatesOnlyWhenSessionIsSupplied(self):
        function = getFunction(self.roundupTree, "updatePostScores")
        delegatedCalls = getCalls(function, "refreshPostScores")
        self.assertEqual(1, len(delegatedCalls))
        self.assertTrue(keywordIsSession(delegatedCalls[0], keywordName="session"))
        guards = [node for node in function.body if isinstance(node, ast.If)]
        self.assertTrue(any(isinstance(node.test, ast.Compare)
                            and isinstance(node.test.left, ast.Name)
                            and node.test.left.id == "refreshSession"
                            for node in guards))

    def testRecurringForwardsSessionAndLoadedMatcherSnapshot(self):
        self.assertFunctionCallsPassSession(self.recurringTree, "makeRecurringPosts", "updatePostScores", 2)
        function = getFunction(self.recurringTree, "makeRecurringPosts")
        finalCalls = getCalls(function, "findMatchesAndCreateRoundup")
        self.assertEqual(1, len(finalCalls))
        self.assertTrue(any(keyword.arg == "matcherBundle"
                            and isinstance(keyword.value, ast.Name)
                            and keyword.value.id == "matcherBundle"
                            for keyword in finalCalls[0].keywords))

    def testRoundupAndRecurringUseSharedCommentParentPolicy(self):
        roundupFunction = getFunction(self.roundupTree, "createRoundups")
        recurringFunction = getFunction(self.recurringTree, "makeRecurringPosts")
        self.assertEqual(1, len(getCalls(roundupFunction, "attachParentsForScorePrefilter")))
        self.assertEqual(1, len(getCalls(recurringFunction, "attachParentsForScorePrefilter")))

    def testMissingTargetedRecurringConfigReturnsBeforeRetrieval(self):
        function = getFunction(self.recurringTree, "makeRecurringPosts")
        targetedChecks = [node for node in ast.walk(function) if isinstance(node, ast.If)
                          and isinstance(node.test, ast.Compare)
                          and isinstance(node.test.left, ast.Name)
                          and node.test.left.id == "targeted_config"]
        self.assertEqual(1, len(targetedChecks))
        self.assertTrue(any(isinstance(node, ast.Return) for node in targetedChecks[0].body))


if __name__ == "__main__":
    unittest.main()
