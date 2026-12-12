import unittest
from unittest.mock import patch

from util import chromedriver_downloader as downloader


class ChromedriverDownloaderTest(unittest.TestCase):
    def testParseChromeVersionFromSeleniumMismatch(self):
        message = """
        Message: session not created: This version of ChromeDriver only supports Chrome version 148
        Current browser version is 147.0.7727.138 with binary path /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
        """

        self.assertEqual("147.0.7727.138", downloader.parseChromeVersion(message))

    def testParseChromeDriverVersion(self):
        self.assertEqual(
            "148.0.7778.96",
            downloader.parseChromeVersion("ChromeDriver 148.0.7778.96 (abc123)")
        )

    def testParseChromeBinaryPathFromSeleniumMismatch(self):
        message = "Current browser version is 147.0.7727.138 with binary path /Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

        self.assertEqual(
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            downloader.parseChromeBinaryPath(message)
        )

    def testChromeBinaryPathCanComeFromEnvironment(self):
        with patch.dict(
                "os.environ",
                {"SUMMARYBOT_CHROME_BINARY_PATH": "~/chrome-for-summarybot/Chrome"},
                clear=True):
            self.assertEqual(
                downloader.expandPath("~/chrome-for-summarybot/Chrome"),
                downloader.getChromeBinaryPath()
            )

    def testChromedriverPathIgnoresEnvironment(self):
        with patch.dict("os.environ", {"CHROMEDRIVER_PATH": "/tmp/ignored"}, clear=True):
            self.assertEqual(downloader.CHROMEDRIVER_PATH, downloader.getChromedriverPath())

    def testConfigureChromeOptionsSetsBinaryLocation(self):
        class Options:
            pass

        options = Options()
        with patch.dict("os.environ", {"CHROME_BINARY_PATH": "/tmp/chrome"}, clear=True):
            self.assertEqual("/tmp/chrome", downloader.configureChromeOptions(options))
            self.assertEqual("/tmp/chrome", options.binary_location)

    def testSelectsExactChromedriverVersionWhenAvailable(self):
        versionsData = {
            "versions": [
                {
                    "version": "147.0.7727.137",
                    "downloads": {"chromedriver": [{"platform": "mac-arm64", "url": "old"}]}
                },
                {
                    "version": "147.0.7727.138",
                    "downloads": {"chromedriver": [{"platform": "mac-arm64", "url": "exact"}]}
                }
            ]
        }

        url, version = downloader.getChromedriverDownloadUrl(
            "147.0.7727.138",
            platformKey="mac-arm64",
            versionsData=versionsData
        )

        self.assertEqual("exact", url)
        self.assertEqual("147.0.7727.138", version)

    def testFallsBackToNewestMatchingMajorVersion(self):
        versionsData = {
            "versions": [
                {
                    "version": "147.0.7727.137",
                    "downloads": {"chromedriver": [{"platform": "mac-arm64", "url": "older"}]}
                },
                {
                    "version": "147.0.7727.140",
                    "downloads": {"chromedriver": [{"platform": "mac-arm64", "url": "newer"}]}
                },
                {
                    "version": "148.0.0.1",
                    "downloads": {"chromedriver": [{"platform": "mac-arm64", "url": "wrong-major"}]}
                }
            ]
        }

        url, version = downloader.getChromedriverDownloadUrl(
            "147.0.7727.138",
            platformKey="mac-arm64",
            versionsData=versionsData
        )

        self.assertEqual("newer", url)
        self.assertEqual("147.0.7727.140", version)

    def testMatchingMajorVersion(self):
        self.assertTrue(downloader.isMatchingMajorVersion("148.0.7778.97", "148.0.7778.96"))
        self.assertFalse(downloader.isMatchingMajorVersion("148.0.7778.97", "147.0.7727.117"))


if __name__ == "__main__":
    unittest.main()
