import time
import logging
from datetime import datetime, timedelta
from pathlib import Path

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.select import WebElement
import re
import pandas as pd

from jobs.api_client import API_BASE_URL, get_authorization_headers

logger = logging.getLogger(__name__)

TARGET_YEAR = 2026

interest_expense_url = "https://www.tradingview.com/symbols/NASDAQ-TSLA/financials-income-statement/?selected=total_revenue%2Cgross_profit%2Coper_income%2Cpretax_income%2Ctotal_non_oper_income%2Cinterest_expense_on_debt"
interest_expense_data_name = "Interest expense on debt"

def get_timestamp_a_week_ago():
    # Calculate the datetime 7 days ago
    seven_days_ago = datetime.now() - timedelta(days=7)
    # Convert to a 13-digit millisecond timestamp
    timestamp_ms = int(seven_days_ago.timestamp() * 1000)
    return timestamp_ms

def get_tickers(timestamp:str):
    options = Options()
    # Direct Selenium to the native Debian package locations
    options.binary_location = "/usr/bin/chromium" 
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    # Pass the native system driver path explicitly
    service = Service(executable_path="/usr/bin/chromedriver")
    driver = webdriver.Chrome(service=service, options=options)
    url = f"https://www.tradingview.com/earnings-calendar/?countries=us&timestamp={timestamp}"
    driver.get(url)
    time.sleep(10)
    # Wait for the financials table to appear
    table = WebDriverWait(driver, 5).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "div[class*='table']"))
    )
    symbol = driver.find_elements(By.CSS_SELECTOR, "div[class*='symbolWrap']")
    tickers = []
    for i in range(len(symbol)):
        a = symbol[i].find_element(By.TAG_NAME,'a')
        ticker_exchange = a.get_attribute("href").split("/")[-2]
        ticker = ticker_exchange.split("-")[1]
        exchange = ticker_exchange.split("-")[0]
        if exchange in ["NYSE","NASDAQ"]:
            new_element = {"exchange":exchange,"ticker":ticker}
            tickers.append(new_element)
    driver.quit()
    return tickers

def clean_text(txt: str) -> str:
    """Remove invisible Unicode formatting chars and normalize minus/dashes."""
    if txt is None:
        return ''
    # remove directional/formatting/invisible characters
    txt = re.sub(r'[\u200B-\u200F\u202A-\u202F\u2060-\u206F\uFEFF]', '', txt)
    # normalize common Unicode minus/dash characters to ASCII minus
    txt = txt.replace('\u2212', '-')  # unicode minus
    txt = txt.replace('\u2013', '-')  # en dash
    txt = txt.replace('\u2014', '-')  # em dash
    # trim and collapse multiple spaces (including exotic spaces)
    txt = re.sub(r'\s+', ' ', txt).strip()
    return txt

def text_to_number(txt, suffix_set='billion') -> float:
    """
    Convert strings like '5.88 B', '−1.98\u202fB', '(1.2M)', '2.1M', '3,450' into numeric values.
    Returns int when integer-valued, otherwise float. Returns None if parsing fails.
    """
    if txt is None:
        return None

    s = clean_text(txt)
    if not s:
        return None

    # common approximations and noise characters
    s = s.replace('~', '').replace('≈', '')
    s = s.replace(' ', '')         # remove thousands separators
    s = s.replace('\u202f', ' ')   # narrow NBSP -> space (if any remain)
    s = s.replace('\u00A0', ' ')   # non-breaking space -> space
    s = s.replace(',', '')         # remove thousands separators
    s = s.strip().lower()

    # parentheses indicate negative in some reports: "(1.2B)" -> -1.2B
    is_parentheses_negative = False
    if s.startswith('(') and s.endswith(')'):
        is_parentheses_negative = True
        s = s[1:-1].strip()

    # find first numeric token + optional suffix
    m = re.search(r'([+-]?\d+(?:\.\d+)?)\s*(k|m|b|t|thousand|million|billion|trillion)?', s)
    if not m:
        return None

    num = float(m.group(1))
    suffix = m.group(2) or suffix_set

    # if number had an explicit leading sign we keep it; otherwise apply parentheses-negation
    if not str(m.group(1)).startswith(('+', '-')) and is_parentheses_negative:
        num = -num

    multipliers = {
        'k': 1_000,
        'm': 1_000_000,
        'b': 1_000_000_000,
        't': 1_000_000_000_000,
        'thousand': 1_000,
        'million': 1_000_000,
        'billion': 1_000_000_000,
        'trillion': 1_000_000_000_000,
    }

    if suffix:
        num *= multipliers.get(suffix, 1)

    # return int when whole number
    if num.is_integer():
        return int(num)
    return float(num)

def get_interest_expense(exchange:str, tickers:list[str], year: int = TARGET_YEAR):
    for ticker in tickers:
        options = Options()
        options.binary_location = "/usr/bin/chromium"
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        service = Service(executable_path="/usr/bin/chromedriver")
        driver = webdriver.Chrome(service=service, options=options)
        url = f"https://tradingview.com/symbols/{exchange}-{ticker}/financials-income-statement/?selected=total_revenue%2Cgross_profit%2Coper_income%2Cpretax_income%2Ctotal_non_oper_income%2Cinterest_expense_on_debt"
        driver.get(url)
        try:
            table = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "div[class*='tableWrap']"))
            )
            header_row = table.find_elements(By.CSS_SELECTOR, 'div[class*="stickyContainer"]')[0]
            target_year = header_row.find_elements(By.XPATH, f"//span[contains(@class, 'conten') and contains(text(), '{year}')]")
            next_year = header_row.find_elements(By.XPATH, f"//span[contains(@class, 'conten') and contains(text(), '{year + 1}')]")
            if len(target_year) > 0 and len(next_year) <= 0:
                interest_row = driver.find_elements(By.CSS_SELECTOR, f'[data-name="{interest_expense_data_name}"]')
                if not interest_row:
                    interest_row = driver.find_elements(By.CSS_SELECTOR, '[data-name="Interest expense"]')
                if not interest_row:
                    driver.quit()
                    return None
                values = interest_row[0].find_elements(By.CSS_SELECTOR, "div[class*='container']")
                if len(values) < 2:
                    driver.quit()
                    return None
                value = text_to_number(clean_text(values[-2].text).split(" ")[0])
                driver.quit()
                return value
            driver.quit()
            return None
        except Exception:
            driver.quit()
            return None


def get_net_income(exchange:str,tickers:list[str], year: int = TARGET_YEAR):
    for ticker in tickers:
        options = Options()
        # Direct Selenium to the native Debian package locations
        options.binary_location = "/usr/bin/chromium" 
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        # Pass the native system driver path explicitly
        service = Service(executable_path="/usr/bin/chromedriver")
        driver = webdriver.Chrome(service=service, options=options)
        url = f"https://tradingview.com/symbols/{exchange}-{ticker}/financials-income-statement/?selected=total_revenue%2Cgross_profit%2Coper_income%2Cpretax_income"
        driver.get(url)
        try:
            table = WebDriverWait(driver, 5).until(EC.presence_of_element_located((By.CSS_SELECTOR, "div[class*='tableWrap']")))
            header_row = table.find_elements(By.CSS_SELECTOR, 'div[class*="stickyContainer"]')[0]   
            target_year = header_row.find_elements(By.XPATH, f"//span[contains(@class, 'conten') and contains(text(), '{year}')]")
            next_year = header_row.find_elements(By.XPATH, f"//span[contains(@class, 'conten') and contains(text(), '{year + 1}')]")
            if len(target_year)>0 and len(next_year)<=0:
                net_income_row = driver.find_elements(By.CSS_SELECTOR, '[data-name="Net income"]')
                values = net_income_row[0].find_elements(By.CSS_SELECTOR, "div[class*='container']")  
                value = text_to_number(clean_text(values[-2].text).split(" ")[0])
                driver.quit()
                return value
            else:
                driver.quit()
                return None
        except:
            driver.quit()
            return None

def get_free_cash_flow_for_year(exchange: str, ticker: str, year: int):
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")

    chromium_path = Path("/usr/bin/chromium")
    driver_path = Path("/usr/bin/chromedriver")
    driver = None
    try:
        if chromium_path.is_file() and driver_path.is_file():
            options.binary_location = str(chromium_path)
            service = Service(executable_path=str(driver_path))
            driver = webdriver.Chrome(service=service, options=options)
        else:
            driver = webdriver.Chrome(options=options)

        driver.set_page_load_timeout(30)
        url = f"https://www.tradingview.com/symbols/{exchange}-{ticker}/financials-cash-flow/"
        driver.get(url)
        table = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, 'div[class*="tableWrap"]'))
        )
        header_row = table.find_elements(By.CSS_SELECTOR, 'div[class*="stickyContainer"]')[0]
        annual_years = set()
        for element in header_row.find_elements(By.CSS_SELECTOR, "span"):
            year_text = clean_text(element.text)
            if re.fullmatch(r"\d{4}", year_text):
                annual_years.add(int(year_text))

        if year not in annual_years:
            return None

        rows = driver.find_elements(By.CSS_SELECTOR, '[data-name="Free cash flow"]')
        if not rows:
            return None

        values = rows[0].find_elements(By.CSS_SELECTOR, 'div[class*="container"]')
        value_index = len(values) - 2 - (max(annual_years) - year)
        if value_index < 0 or value_index >= len(values) - 1:
            return None

        value_text = clean_text(values[value_index].text).split("\n")[0]
        return text_to_number(value_text)
    except Exception:
        logger.exception("Failed to get free cash flow for %s %s in %s", exchange, ticker, year)
        return None
    finally:
        if driver is not None:
            driver.quit()

def run_update():
    from jobs.us_price_earnings_update import get_price_earnings

    timestamp = get_timestamp_a_week_ago()
    tickers = get_tickers(timestamp=timestamp)
    #NYSE
    for ticker in tickers:  
        net_income_2026 = get_net_income(ticker["exchange"],[ticker["ticker"]])
        if net_income_2026 is not None:
            net_income_payload = {
                                'year': TARGET_YEAR,
                                'value': net_income_2026
                            }
            net_income_response = requests.post(
                f'{API_BASE_URL}/valuation/{ticker["exchange"]}/{ticker["ticker"]}/net-income',
                                json=net_income_payload,
                                verify=False,
                                headers=get_authorization_headers(),
                            )
            if net_income_response.status_code == 200:
                print(f"Successfully updated net income for {ticker} for {TARGET_YEAR}")
            else:
                print(f"Failed to update net income for {ticker} for {TARGET_YEAR}")

        free_cash_flow_2026 = get_free_cash_flow_for_year(
            ticker["exchange"], ticker["ticker"], TARGET_YEAR
        )
        if free_cash_flow_2026 is not None:
            free_cash_flow_payload = {
                "year": TARGET_YEAR,
                "value": free_cash_flow_2026,
            }
            free_cash_flow_response = requests.post(
                f'{API_BASE_URL}/valuation/{ticker["exchange"]}/{ticker["ticker"]}/free-cash-flow',
                json=free_cash_flow_payload,
                verify=False,
                headers=get_authorization_headers(),
            )
            if free_cash_flow_response.status_code == 200:
                print(f"Successfully updated free cash flow for {ticker} for {TARGET_YEAR}")
            else:
                print(f"Failed to update free cash flow for {ticker} for {TARGET_YEAR}")

        interest_expense_2026 = get_interest_expense(ticker["exchange"],[ticker["ticker"]])
        if interest_expense_2026 is not None:
            interest_expense_payload = {'interestExpense': interest_expense_2026}
            interest_expense_response = requests.patch(
                f'{API_BASE_URL}/asset-fundamentals/{ticker["exchange"]}/{ticker["ticker"]}',
                json=interest_expense_payload,
                verify=False,
                headers=get_authorization_headers(),
            )
            if interest_expense_response.status_code == 200:
                print(f"Successfully updated interest expense for {ticker} for {TARGET_YEAR}")
            else:
                print(f"Failed to update interest expense for {ticker} for {TARGET_YEAR}")

        try:
            price_earnings_by_year = get_price_earnings(
                ticker["exchange"], ticker["ticker"]
            )
        except Exception:
            logger.exception(
                "Failed to scrape P/E for %s %s",
                ticker["exchange"],
                ticker["ticker"],
            )
            continue

        for year, value in price_earnings_by_year.items():
            try:
                response = requests.post(
                    f'{API_BASE_URL}/valuation/{ticker["exchange"]}/{ticker["ticker"]}/price-earnings',
                    json={"year": year, "value": value},
                    timeout=20,
                    headers=get_authorization_headers(),
                )
            except requests.RequestException:
                logger.exception(
                    "Failed to submit P/E for %s %s in %s",
                    ticker["exchange"],
                    ticker["ticker"],
                    year,
                )
                continue

            if response.status_code == 200:
                logger.info(
                    "Updated P/E for %s %s in %s",
                    ticker["exchange"],
                    ticker["ticker"],
                    year,
                )
            else:
                logger.error(
                    "P/E update failed for %s %s in %s: HTTP %s",
                    ticker["exchange"],
                    ticker["ticker"],
                    year,
                    response.status_code,
                )
    