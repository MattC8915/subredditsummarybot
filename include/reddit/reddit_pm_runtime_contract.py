"""Executable dependency-pin check for the Reddit PM queue runtime."""

import importlib.metadata
from pathlib import Path
import sys


APPROVED_VERSIONS = {
    "praw": "7.8.1",
    "prawcore": "2.4.0",
    "requests": "2.31.0",
}


def _normalizedName(name):
    return name.strip().lower().replace("_", "-")


def readPinnedVersions(requirementsPath):
    approved = {}
    for rawLine in Path(requirementsPath).read_text().splitlines():
        line = rawLine.strip()
        if not line or line.startswith("#") or "==" not in line:
            continue
        name, version = line.split("==", 1)
        normalized = _normalizedName(name)
        if normalized in APPROVED_VERSIONS:
            approved[normalized] = version.strip()
    return approved


def installedVersions(versionReader=None):
    versionReader = versionReader or importlib.metadata.version
    return {
        name: versionReader(name)
        for name in APPROVED_VERSIONS
    }


def verifyRuntime(requirementsPath, versionReader=None):
    pinned = readPinnedVersions(requirementsPath)
    installed = installedVersions(versionReader=versionReader)
    return pinned == APPROVED_VERSIONS and installed == APPROVED_VERSIONS


def renderVersions(versions):
    labels = {"praw": "PRAW", "prawcore": "prawcore", "requests": "Requests"}
    return " ".join(
        "{}={}".format(labels[name], versions[name])
        for name in ("praw", "prawcore", "requests")
    )


def main(arguments=None, output=print):
    arguments = list(arguments if arguments is not None else sys.argv[1:])
    if len(arguments) != 1:
        output("usage: python -m reddit.reddit_pm_runtime_contract REQUIREMENTS_FILE")
        return 64
    requirementsPath = Path(arguments[0])
    try:
        pinned = readPinnedVersions(requirementsPath)
        installed = installedVersions()
    except Exception:
        output("reddit-pm-runtime-contract result=error")
        return 70
    output("requirements " + renderVersions(pinned) if pinned == APPROVED_VERSIONS
           else "requirements result=mismatch")
    output("installed " + renderVersions(installed) if installed == APPROVED_VERSIONS
           else "installed result=mismatch")
    return 0 if pinned == APPROVED_VERSIONS and installed == APPROVED_VERSIONS else 1


if __name__ == "__main__":
    sys.exit(main())
