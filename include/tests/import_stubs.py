import importlib
import sys
import types

MISSING = object()


def _setModule(name, module):
    sys.modules[name] = module
    if "." in name:
        parentName, attrName = name.rsplit(".", 1)
        parent = sys.modules.get(parentName)
        if parent is not None:
            setattr(parent, attrName, module)


def _restoreModule(name, original):
    if original is MISSING:
        sys.modules.pop(name, None)
        if "." in name:
            parentName, attrName = name.rsplit(".", 1)
            parent = sys.modules.get(parentName)
            if parent is not None and hasattr(parent, attrName):
                delattr(parent, attrName)
    else:
        _setModule(name, original)


def _removeModule(name):
    module = sys.modules.pop(name, None)
    if module is None or "." not in name:
        return
    parentName, attrName = name.rsplit(".", 1)
    parent = sys.modules.get(parentName)
    if parent is not None and getattr(parent, attrName, None) is module:
        delattr(parent, attrName)


def _removeParentModuleAttribute(name):
    if "." not in name:
        return
    parentName, attrName = name.rsplit(".", 1)
    parent = sys.modules.get(parentName)
    if parent is not None and hasattr(parent, attrName):
        delattr(parent, attrName)


def importWithTemporaryStubs(moduleName, stubs):
    stubNames = list(stubs)
    originals = {name: sys.modules.get(name, MISSING) for name in stubNames}
    originalTarget = sys.modules.get(moduleName, MISSING)

    _removeModule(moduleName)
    if originalTarget is MISSING:
        _removeParentModuleAttribute(moduleName)
    for name, module in stubs.items():
        _setModule(name, module)

    try:
        module = importlib.import_module(moduleName)
    finally:
        _removeModule(moduleName)
        for name in reversed(stubNames):
            _restoreModule(name, originals[name])
        if originalTarget is not MISSING:
            _setModule(moduleName, originalTarget)
        else:
            _removeParentModuleAttribute(moduleName)

    return module


def importWithSummarybotStubs(moduleName):
    stubNames = [
        "top_level_commands",
        "top_level_commands.commands",
        "config_util.config_util",
        "reddit.post_to_reddit",
    ]
    originals = {name: sys.modules.get(name, MISSING) for name in stubNames}
    existingModules = set(sys.modules)

    topLevelCommands = types.ModuleType("top_level_commands")
    commands = types.ModuleType("top_level_commands.commands")
    commands.getRandomTime = lambda: 0
    commands.sendRoundupLinksToUser = lambda *args, **kwargs: None
    topLevelCommands.commands = commands
    _setModule("top_level_commands", topLevelCommands)
    _setModule("top_level_commands.commands", commands)

    configUtil = types.ModuleType("config_util.config_util")
    configUtil.isPremadeUsername = lambda *args, **kwargs: False
    _setModule("config_util.config_util", configUtil)

    postToReddit = types.ModuleType("reddit.post_to_reddit")
    postToReddit.createRoundupSubmission = lambda *args, **kwargs: None
    postToReddit.replyToRedditObject = lambda *args, **kwargs: None
    postToReddit.sendMessageToRedditor = lambda *args, **kwargs: None
    _setModule("reddit.post_to_reddit", postToReddit)

    try:
        module = importlib.import_module(moduleName)
        importedModules = set(sys.modules) - existingModules
    finally:
        for name, original in originals.items():
            _restoreModule(name, original)

    for name in importedModules:
        if name == moduleName or name.startswith(("roundup.", "db.", "config_util.", "reddit.", "model.")):
            _removeModule(name)

    return module
