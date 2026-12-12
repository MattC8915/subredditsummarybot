import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.request
import zipfile


CHROME_FOR_TESTING_URL = "https://googlechromelabs.github.io/chrome-for-testing/known-good-versions-with-downloads.json"
CHROMEDRIVER_PATH = os.path.expanduser("~/java/chromedriver")
CHROME_BINARY_ENV_KEYS = [
    "SUMMARYBOT_CHROME_BINARY_PATH",
    "CHROME_BINARY_PATH",
    "GOOGLE_CHROME_BIN",
]


def getChromedriverPath():
    return CHROMEDRIVER_PATH


def expandPath(path):
    if not path:
        return None
    return os.path.abspath(os.path.expanduser(path))


def getChromeBinaryPath(binaryPath=None):
    if binaryPath:
        return expandPath(binaryPath)

    for envKey in CHROME_BINARY_ENV_KEYS:
        value = os.environ.get(envKey)
        if value:
            return expandPath(value)

    return None


def configureChromeOptions(options, logFunc=None, binaryPath=None):
    chromeBinaryPath = getChromeBinaryPath(binaryPath)
    if chromeBinaryPath:
        options.binary_location = chromeBinaryPath
        if logFunc:
            logFunc("using Chrome binary: {0}".format(chromeBinaryPath))
    return chromeBinaryPath


def getChromePlatformKey():
    system = platform.system().lower()
    machine = platform.machine().lower()

    if system == "darwin":
        if machine in ["arm64", "aarch64"]:
            return "mac-arm64"
        return "mac-x64"
    if system == "linux":
        return "linux64"
    if system == "windows":
        if "64" in machine:
            return "win64"
        return "win32"
    raise RuntimeError("Unsupported ChromeDriver platform: {0} {1}".format(system, machine))


def parseChromeVersion(text):
    if not text:
        return None

    current_browser_match = re.search(r"Current browser version is ([0-9.]+)", str(text))
    if current_browser_match:
        return current_browser_match.group(1)

    chrome_version_match = re.search(r"(?:Google Chrome|Chromium|ChromeDriver) ([0-9.]+)", str(text))
    if chrome_version_match:
        return chrome_version_match.group(1)

    return None


def parseChromeBinaryPath(text):
    if not text:
        return None

    binary_path_match = re.search(r"with binary path (.+?)(?:\n|$)", str(text))
    if binary_path_match:
        return binary_path_match.group(1).strip()
    return None


def getVersionTuple(version):
    return tuple(int(piece) for piece in version.split(".") if piece.isdigit())


def getChromeMajorVersion(version):
    if not version:
        return None
    return str(version).split(".", 1)[0]


def runChromeVersionCommand(command):
    try:
        output = subprocess.check_output(command, stderr=subprocess.STDOUT, timeout=10)
        return parseChromeVersion(output.decode("utf-8", errors="replace"))
    except Exception:
        return None


def getInstalledChromeVersion(binaryPath=None):
    commands = []
    chromeBinaryPath = getChromeBinaryPath(binaryPath)
    if chromeBinaryPath:
        commands.append([chromeBinaryPath, "--version"])

    if platform.system().lower() == "darwin":
        commands.append(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--version"])
        commands.append(["/Applications/Chromium.app/Contents/MacOS/Chromium", "--version"])
    else:
        commands.extend([
            ["google-chrome", "--version"],
            ["google-chrome-stable", "--version"],
            ["chromium-browser", "--version"],
            ["chromium", "--version"],
        ])

    for command in commands:
        version = runChromeVersionCommand(command)
        if version:
            return version
    return None


def getChromedriverVersion(chromeDriverPath=None):
    chromeDriverPath = chromeDriverPath or getChromedriverPath()
    return runChromeVersionCommand([chromeDriverPath, "--version"])


def isMatchingMajorVersion(chromeVersion, chromeDriverVersion):
    if not chromeVersion or not chromeDriverVersion:
        return False
    return getChromeMajorVersion(chromeVersion) == getChromeMajorVersion(chromeDriverVersion)


def getKnownGoodVersions(metadataUrl=CHROME_FOR_TESTING_URL):
    with urllib.request.urlopen(metadataUrl, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def getChromedriverDownloadUrl(chromeVersion, platformKey=None, versionsData=None):
    platformKey = platformKey or getChromePlatformKey()
    versionsData = versionsData or getKnownGoodVersions()
    versions = versionsData.get("versions", [])
    chromeMajorVersion = getChromeMajorVersion(chromeVersion)

    exactMatches = [versionData for versionData in versions if versionData.get("version") == chromeVersion]
    majorMatches = [
        versionData for versionData in versions
        if getChromeMajorVersion(versionData.get("version")) == chromeMajorVersion
    ]

    for versionData in exactMatches + sorted(
            majorMatches,
            key=lambda item: getVersionTuple(item.get("version", "0")),
            reverse=True):
        downloads = versionData.get("downloads", {}).get("chromedriver", [])
        for download in downloads:
            if download.get("platform") == platformKey:
                return download.get("url"), versionData.get("version")

    raise RuntimeError("No ChromeDriver download found for Chrome {0} on {1}".format(chromeVersion, platformKey))


def installChromedriverFromZip(zipPath, chromeDriverPath):
    with tempfile.TemporaryDirectory() as extractDir:
        with zipfile.ZipFile(zipPath) as zipFile:
            zipFile.extractall(extractDir)

        binaryName = "chromedriver.exe" if platform.system().lower() == "windows" else "chromedriver"
        for root, dirs, files in os.walk(extractDir):
            if binaryName in files:
                sourcePath = os.path.join(root, binaryName)
                os.makedirs(os.path.dirname(chromeDriverPath), exist_ok=True)
                with tempfile.NamedTemporaryFile(
                        prefix="chromedriver.",
                        suffix=".tmp",
                        dir=os.path.dirname(chromeDriverPath),
                        delete=False) as tempDriverFile:
                    tempDriverPath = tempDriverFile.name
                try:
                    shutil.copy2(sourcePath, tempDriverPath)
                    currentMode = os.stat(tempDriverPath).st_mode
                    os.chmod(tempDriverPath, currentMode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    os.replace(tempDriverPath, chromeDriverPath)
                finally:
                    if os.path.exists(tempDriverPath):
                        os.remove(tempDriverPath)
                return chromeDriverPath

    raise RuntimeError("Downloaded ChromeDriver archive did not contain {0}".format(binaryName))


def downloadChromedriver(chromeVersion, chromeDriverPath=None, logFunc=None):
    chromeDriverPath = chromeDriverPath or getChromedriverPath()
    platformKey = getChromePlatformKey()
    downloadUrl, driverVersion = getChromedriverDownloadUrl(chromeVersion, platformKey=platformKey)

    if logFunc:
        logFunc("Downloading ChromeDriver {0} for Chrome {1} ({2})".format(driverVersion, chromeVersion, platformKey))

    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tempFile:
        zipPath = tempFile.name

    try:
        urllib.request.urlretrieve(downloadUrl, zipPath)
        installedPath = installChromedriverFromZip(zipPath, chromeDriverPath)
        notifyChromedriverDownloaded(chromeVersion, driverVersion, platformKey, installedPath, logFunc=logFunc)
        return installedPath
    finally:
        try:
            os.remove(zipPath)
        except OSError:
            pass


def ensureChromedriver(chromeVersion=None, errorMessage=None, chromeDriverPath=None, logFunc=None, force=False):
    chromeDriverPath = chromeDriverPath or getChromedriverPath()
    chromeVersion = chromeVersion or parseChromeVersion(errorMessage)
    chromeVersion = chromeVersion or getInstalledChromeVersion(parseChromeBinaryPath(errorMessage))

    if not chromeVersion:
        if os.path.exists(chromeDriverPath):
            return chromeDriverPath
        raise RuntimeError("Could not determine installed Chrome version for ChromeDriver download")

    if not force and os.path.exists(chromeDriverPath):
        chromeDriverVersion = getChromedriverVersion(chromeDriverPath)
        if isMatchingMajorVersion(chromeVersion, chromeDriverVersion):
            return chromeDriverPath
        if chromeDriverVersion and logFunc:
            logFunc("ChromeDriver {0} does not match Chrome {1}; downloading matching driver.".format(
                chromeDriverVersion,
                chromeVersion
            ))

    if force or not os.path.exists(chromeDriverPath) or chromeVersion:
        return downloadChromedriver(chromeVersion, chromeDriverPath=chromeDriverPath, logFunc=logFunc)

    return chromeDriverPath


def isChromeDriverVersionError(error):
    message = str(error)
    return "This version of ChromeDriver only supports Chrome version" in message and \
        "Current browser version is" in message


def notifyChromedriverDownloaded(chromeVersion, driverVersion, platformKey, chromeDriverPath, logFunc=None):
    subject = "ChromeDriver downloaded"
    body = "Downloaded ChromeDriver {0} for Chrome {1} on {2}.\n\nInstalled at: {3}".format(
        driverVersion,
        chromeVersion,
        platformKey,
        chromeDriverPath
    )

    try:
        from util import Const
        if not Const.OPERATOR_REDDIT_USERNAME:
            return
        from reddit.post_to_reddit import sendMessageToRedditor
        sendMessageToRedditor(Const.OPERATOR_REDDIT_USERNAME, subject, body)
    except Exception as e:
        if logFunc:
            logFunc("Failed to send ChromeDriver download notification: {0}".format(e))
