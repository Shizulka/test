import logging
import re
import time

import requests
from bs4 import BeautifulSoup

MERCARI_CONDITIONS = {
    "新品、未使用": "0",
    "未使用に近い": "1",
    "目立った傷や汚れなし": "2",
    "やや傷や汚れあり": "3",
    "傷や汚れあり": "4",
    "中古": "5",
}


class Item:
    def __init__(self, site: str, productID: str):
        self.site = site
        self.productID = productID
        self.id = f"[{self.site}]{self.productID}"
        self.productName = None
        self.productURL = None
        self.imageURL = None
        self.price = None


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}


def parse_zenmarket_item(site, element):
    if site == "yahoo":
        url = element.find("a", class_="auction-url")
        if not url or not url.get("href"):
            return None
        name = url.get_text(strip=True)
    else:
        url = element.find("a", class_="product-link")
        title_el = element.find("h3", class_="item-title")
        if not url or not url.get("href") or not title_el:
            return None
        name = title_el.get_text(strip=True)

    match = re.search(r"itemCode=(\w+)", url["href"])
    if not match:
        return None

    item = Item(site, productID=match.group(1))
    item.productName = name

    if site == "mercari":
        shop = False
        for div in element.find_all("div", class_="notranslate"):
            style = div.get("style", "")
            if "display: block" in style and "ショップ" in div.get_text():
                shop = True
                break
        item.productURL = (
            f"https://jp.mercari.com/shops/product/{item.productID}"
            if shop
            else f"https://jp.mercari.com/item/{item.productID}"
        )
    elif site == "yahoo":
        item.productURL = f"https://page.auctions.yahoo.co.jp/jp/auction/{item.productID}"
    elif site == "rakuma":
        item.productURL = f"https://item.fril.jp/{item.productID}"

    img = element.find("img")
    item.imageURL = img.get("src") if img else None

    amount = element.find("span", class_="amount")
    raw_jpy = amount.get("data-jpy", "") if amount else ""
    digits = re.sub(r"[^\d]", "", raw_jpy)
    if not digits:
        return None
    item.price = digits
    return item


def parse_paypay_item(element):
    href = element.get("href", "")
    if not href.startswith("/item/"):
        return None

    img = element.find("img")
    params = element.get("data-cl-params", "")
    match = re.search(r"price:(\d+)", params)
    if not img or not match:
        return None

    item = Item("paypay", productID=href.split("/")[-1])
    item.productName = (img.get("alt") or "").strip()
    item.productURL = f"https://paypayfleamarket.yahoo.co.jp/item/{item.productID}"
    item.imageURL = img.get("src")
    item.price = match.group(1)
    return item


def parse_item(site, element):
    if site == "paypay":
        return parse_paypay_item(element)
    if site in ("mercari", "yahoo", "rakuma"):
        return parse_zenmarket_item(site, element)
    return None


def search(keyword, args, sites=None, maximum_page=2) -> list[Item]:
    proxies = args.get("proxies")
    if sites is None:
        sites = ["mercari", "yahoo", "paypay", "rakuma"]

    results = []
    condition_filters = (args.get("mercari_settings") or {}).get("condition_filters") or {}
    conditions = [MERCARI_CONDITIONS[k] for k, v in condition_filters.items() if v and k in MERCARI_CONDITIONS]

    for site in sites:
        for page in range(1, maximum_page + 1):
            responses = []
            for _ in range(3):
                responses = []
                try:
                    if site == "mercari":
                        responses.append(
                            requests.post(
                                f"https://zenmarket.jp/ja/{site}.aspx?q={keyword}&sort=new&order=desc&p={page}&condition={','.join(conditions)}",
                                headers=HEADERS,
                                proxies=proxies,
                                timeout=20,
                            )
                        )
                    elif site == "yahoo":
                        responses.append(
                            requests.post(
                                f"https://zenmarket.jp/ja/{site}.aspx?q={keyword}&sort=new&order=desc&p={page}",
                                headers=HEADERS,
                                proxies=proxies,
                                timeout=20,
                            )
                        )
                    elif site == "paypay":
                        responses.append(
                            requests.post(
                                f"https://paypayfleamarket.yahoo.co.jp/search/{keyword}?page={page}",
                                headers=HEADERS,
                                proxies=proxies,
                                timeout=20,
                            )
                        )
                    elif site == "rakuma":
                        for t in (1, 2):
                            responses.append(
                                requests.post(
                                    f"https://zenmarket.jp/ja/rakuma.aspx?sellerType={t}&q={keyword}&sort=new&order=desc&p={page}",
                                    headers=HEADERS,
                                    proxies=proxies,
                                    timeout=20,
                                )
                            )
                except Exception as e:
                    logging.warning(f"Search error ({site}, p={page}): {e}")
                    time.sleep(2)
                    continue

                if responses and all(r.status_code in (200, 404) for r in responses):
                    break
                time.sleep(2)

            for r in responses:
                logging.info(f"{site} p={page} '{keyword}': HTTP {r.status_code}, {len(r.content)} bytes, parsed before: {len(results)}")
                if r.status_code != 200:
                    continue
                soup = BeautifulSoup(r.content, "html.parser")
                logging.info(f"DEBUG {site}: title={soup.title.get_text(strip=True) if soup.title else None!r}, itemCode={r.text.count('itemCode=')}, product={len(soup.find_all('div', class_='product'))}, yahoo={len(soup.find_all('div', class_='yahoo-search-result'))}")
                if site == "yahoo":
                    elements = soup.find_all("div", class_="yahoo-search-result")
                elif site in ("mercari", "rakuma"):
                    elements = soup.find_all("div", class_="product")
                else:
                    elements = soup.find_all("a", href=True)

                for el in elements:
                    parsed = parse_item(site, el)
                    if parsed:
                        results.append(parsed)

    return results


def mercari_details(url, args):
    proxies = args.get("proxies")
    for _ in range(3):
        try:
            response = requests.get(url, headers=HEADERS, proxies=proxies, timeout=20)
            if response.ok:
                soup = BeautifulSoup(response.content, "html.parser")
                condition_span = soup.find("span", {"id": "lblConditionName"})
                condition = condition_span.get_text(strip=True) if condition_span else "不明"

                seller_span = soup.find("span", {"id": "seller"})
                seller_id = seller_span.get("sellerid", "不明") if seller_span else "不明"
                seller_name = seller_span.get_text(strip=True) if seller_span else "不明"

                rate_span = soup.find("span", {"id": "sellerRate_ratingValue"})
                try:
                    seller_rate = round(float(rate_span.get_text(strip=True)), 2) if rate_span else "不明"
                except (TypeError, ValueError):
                    seller_rate = "不明"

                time.sleep(1)
                return condition, seller_id, seller_name, seller_rate
        except Exception as e:
            logging.warning(f"mercari_details error: {e}")
        time.sleep(5)

    return "不明", "不明", "不明", "不明"
