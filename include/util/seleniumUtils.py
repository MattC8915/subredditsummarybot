import itertools
import os
import re
import sys
import time
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from bs4.element import Tag
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, ElementClickInterceptedException
from selenium.webdriver.chrome.webdriver import WebDriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as ec
from selenium.webdriver.support.wait import WebDriverWait
from util.url_util import getCleanLink
from util.url_util import getGoogleRedirect

from util.Const import isVps
from util.chromedriver_downloader import configureChromeOptions, ensureChromedriver, getChromedriverPath, \
    isChromeDriverVersionError
from util.logging import log

chrome_driver: WebDriver = None

key_for_returning_item = "returnTheActualItem"

is_linux = sys.platform == "linux" or sys.platform == "linux2"
path_to_webdriver = os.path.expanduser("~/java/chromedriver")

CHROME_DRIVER_TIMEOUT = 30  # 10
CHROME_DRIVER_WAIT_AFTER_LOAD = 5  # 3


def initializeWebDriver(user_agent=False):
    global chrome_driver, path_to_webdriver, is_linux
    path_to_webdriver = getChromedriverPath()
    log.logMessage("initializing webdriver: {0}".format(path_to_webdriver))

    options = webdriver.ChromeOptions()
    configureChromeOptions(options, logFunc=log.logMessage)
    use_headless = isVps()
    if use_headless:
        log.logMessage("headless browsing..")
        options.add_argument("--headless")
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
    else:
        log.logMessage("browsing with a head")
    options.add_argument("--mute-audio")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-notifications")

    options.add_argument("enable-automation")
    options.add_argument("--disable-browser-side-navigation")
    if user_agent:
        options.add_argument(
            '--user-agent="Mozilla/5.0 (Windows Phone 10.0; Android 4.2.1; Microsoft; Lumia 640 XL LTE) '
            'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/42.0.2311.135 Mobile Safari/537.36 '
            'Edge/12.10166"')

    ensureChromedriver(chromeDriverPath=path_to_webdriver, logFunc=log.logMessage)
    try:
        chrome_driver = webdriver.Chrome(path_to_webdriver, chrome_options=options)
    except Exception as e:
        if not isChromeDriverVersionError(e):
            raise e
        log.logMessage("ChromeDriver version mismatch detected. Downloading matching driver and retrying.")
        ensureChromedriver(errorMessage=e, chromeDriverPath=path_to_webdriver, logFunc=log.logMessage, force=True)
        chrome_driver = webdriver.Chrome(path_to_webdriver, chrome_options=options)
    chrome_driver.set_page_load_timeout(CHROME_DRIVER_TIMEOUT)


def getChromeDriver():
    global chrome_driver
    if chrome_driver is None:
        initializeWebDriver()
    return chrome_driver


def getChromeDriverCurrentUrl():
    global chrome_driver
    if chrome_driver:
        return chrome_driver.current_url
    return None


def closeChromeDriver():
    global chrome_driver
    if chrome_driver:
        chrome_driver.quit()
    chrome_driver = None


def runWithChromeDriverCleanup(callback):
    try:
        return callback()
    finally:
        closeChromeDriver()


def chromeDriverPressBack():
    global chrome_driver
    chrome_driver.back()


def switchToIFrame(frame):
    global chrome_driver
    xpath = getXpathFromSoupElement(frame)

    chrome_frame = chrome_driver.find_element(By.XPATH, xpath)
    try:
        chrome_driver.switch_to.frame(chrome_frame)
    except Exception as e:
        log.logException(e)
    return getCurrentChromeDriverSoup()


def getCurrentChromeDriverSoup():
    global chrome_driver
    soup = BeautifulSoup(chrome_driver.page_source or "", features="html.parser")
    return soup


def parseUrl(link):
    if not link:
        return None
    if "http" not in link[:4]:
        link = link.lstrip("/")
        link = "https://" + link
    parsed = urlparse(link)
    return parsed


def addHttpProtocolToUrl(url):
    if not url:
        return url
    url = url if "http" in url[:4] else "https://" + url
    url = url.replace("http://", "https://")
    return url


def getSoupFromHtmlString(html):
    return BeautifulSoup(html, features="html.parser")


def getJsDerivedHtml(link, press_back_afterwards=False, extra_steps=None, sleep_time=None):
    global chrome_driver
    log.logMessage("Get html for " + link)
    if link is None:
        return None
    if chrome_driver is None:
        initializeWebDriver()
        previous_url = ""
    else:
        previous_url = chrome_driver.current_url
    req_url = addHttpProtocolToUrl(link)
    if not chrome_driver.current_url == link:
        try:
            chrome_driver.get(req_url)
        except TimeoutException as e:
            time.sleep(5)
            if chrome_driver.current_url == previous_url:
                return BeautifulSoup("<html><head></head><body></body></html>", features="html.parser")
    else:
        log.logMessage("Selenium is already on this page")

    sleep = sleep_time or CHROME_DRIVER_WAIT_AFTER_LOAD
    time.sleep(sleep)
    soup = BeautifulSoup(chrome_driver.page_source or "", features="html.parser")
    if extra_steps:
        extra_steps(soup)
        soup = BeautifulSoup(chrome_driver.page_source or "", features="html.parser")

    if press_back_afterwards:
        chromeDriverPressBack()
    return soup


def getXpathFromSoupElement(element):
    """
    Generate xpath of soup element
    :param element: bs4 text or node
    :return: xpath as string
    """
    components = []
    if not element:
        return None
    next_child = element if element.name else element.parent
    for parent in next_child.parents:
        """
        @type parent: bs4.element.Tag
        """
        previous = itertools.islice(parent.children, 0, parent.contents.index(next_child))
        xpath_tag = next_child.name
        xpath_index = sum(1 for i in previous if i.name == xpath_tag) + 1
        components.append(xpath_tag if xpath_index == 1 else '%s[%d]' % (xpath_tag, xpath_index))
        next_child = parent
    components.reverse()
    return '/%s' % '/'.join(components)


def findLinkByHref(url):
    return getChromeDriver().find_element(By.XPATH, f'//a[@href="{url}"]')


def findByXpath(xpath):
    try:
        return getChromeDriver().find_element(By.XPATH, xpath)
    except Exception as e:
        return None


def waitForElementById(the_id):
    element = WebDriverWait(getChromeDriver(), 10).until(ec.presence_of_element_located((By.ID, the_id)))
    return element


def waitForElementByClass(the_class):
    element = WebDriverWait(getChromeDriver(), 10).until(ec.presence_of_element_located((By.CLASS_NAME, the_class)))
    return element


def clickOnSoupElement(soup_element, return_new_soup_after=False, time_to_wait=None):
    xpath = getXpathFromSoupElement(soup_element)
    if xpath:
        driver = getChromeDriver()
        button_element = driver.find_element(By.XPATH, xpath)
        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", button_element)
            time.sleep(0.5)
            button_element.click()
        except ElementClickInterceptedException:
            driver.execute_script("arguments[0].click();", button_element)
    if return_new_soup_after:
        if time_to_wait:
            time.sleep(time_to_wait)
        return getCurrentChromeDriverSoup()


def enterTextIntoHtmlElement(soup_element, text_to_enter, press_enter_after=False):
    if not soup_element or not text_to_enter:
        return
    xpath = getXpathFromSoupElement(soup_element)
    if xpath:
        text_field_element = getChromeDriver().find_element(By.XPATH, xpath)
        text_field_element.send_keys(text_to_enter)

        if press_enter_after:
            time.sleep(5)
            text_field_element.send_keys(Keys.RETURN)


def foundPropertyInAttributesInexact(attributes, property_key, prop_to_find):
    """
    Returns true if the given property is found in the attributes dict. INEXACT match
    :param attributes:
    :param property_key:
    :param prop_to_find:
    :return:
    """
    if property_key in attributes and prop_to_find in attributes[property_key]:
        return True
    elif property_key in attributes and type(attributes[property_key]) is list:
        for attr in attributes[property_key]:
            if prop_to_find in attr:
                return True
    elif property_key in attributes:
        property_val = attributes[property_key]
        match = re.search(prop_to_find, property_val)
        if match:
            return True
    return False


def foundPropertyInAttributes(attributes, property_key, prop_to_find):
    """
    Returns true if the given property is found in the attributes dict
    :param attributes:
    :param property_key:
    :param prop_to_find:
    :return:
    """
    return property_key in attributes and (attributes[property_key] == prop_to_find
                                           or (type(attributes[property_key]) is list and
                                               prop_to_find in attributes[property_key]))


def findPropertyInSoupList(contents, prop_to_find, property_key="property", content_key="content", inexact=False):
    """

    :param contents: a lit of Tag objects to search through
    :param prop_to_find: the value you are looking to match on
    :param property_key: the property that will contain the prop_to_find value
    :param content_key: once we find the correct element, what prop should we return?
    :param inexact: true or false
    :return:
    """
    for item in contents:
        if type(item) == Tag:
            att = item.attrs
            if foundPropertyInAttributes(att, property_key, prop_to_find) or \
                    (inexact and foundPropertyInAttributesInexact(att, property_key, prop_to_find)):
                if content_key == key_for_returning_item:
                    return item
                return att[content_key]
        try:
            if item.contents:
                nested = findPropertyInSoupList(item.contents, prop_to_find, property_key, content_key, inexact)
                if nested is not None:
                    return nested
        except AttributeError:
            pass
    return None


def getRedirectedUrl(link, press_back_after=False, return_status_too=False, return_orig_if_no_redirect=False):
    non_redirect_return_val = addHttpProtocolToUrl(link) if return_orig_if_no_redirect else None
    if not link:
        return non_redirect_return_val
    getJsDerivedHtml(link)
    redirect = getChromeDriverCurrentUrl()
    if press_back_after:
        chromeDriverPressBack()
    clean_redirect = getCleanLink(redirect)
    clean_redirect = None if not clean_redirect else clean_redirect.lower()
    clean_link = getCleanLink(link)
    clean_link = None if not clean_link else clean_link.lower()
    links_are_same = clean_redirect == clean_link
    if not links_are_same:
        if "accounts.google.com/signin" in redirect or "accounts.google.com/ServiceLogin" in redirect:
            return getGoogleRedirect(redirect)
        return addHttpProtocolToUrl(redirect) or non_redirect_return_val
    return non_redirect_return_val
