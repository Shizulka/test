import json
import logging
import os
import time
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import requests

from search import Item, is_available, mercari_details, search

SITE_NAME = {
    "mercari": "メルカリ",
    "yahoo": "Yahoo!オークション",
    "paypay": "Yahoo!フリマ",
    "rakuma": "楽天ラクマ",
}

STATE_FILE = Path("state.json")
SETTINGS_FILE = Path("settings.json")
MAX_AGE = timedelta(hours=48)


def load_json() -> dict:
    with SETTINGS_FILE.open("r", encoding="utf-8") as data_file:
        data = json.load(data_file)

    return {
        "keywords": data.get("keywords", []),
        "price_min": data.get("price_min") or {},
        "price_max": data.get("price_max") or {},
        "discord_hook_url": (os.getenv("DISCORD_HOOK_URL") or data.get("discord_hook_url") or None),
        "telegram_token": (os.getenv("TELEGRAM_TOKEN") or data.get("telegram_token") or None),
        "telegram_chat_id": (os.getenv("TELEGRAM_CHAT_ID") or data.get("telegram_chat_id") or None),
        "proxies": data.get("proxies") or None,
        "exclude": data.get("exclude") or [],
        "image_display": data.get("image_display", True),
        "mercari_settings": data.get("mercari_settings", {}),
    }


def load_state() -> dict[str, dict]:
    if not STATE_FILE.exists():
        return {}
    try:
        with STATE_FILE.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except Exception as e:
        logging.warning(f"Failed to load {STATE_FILE}, starting fresh: {e}")
        return {}


def save_state(state: dict[str, dict]) -> None:
    tmp_file = STATE_FILE.with_suffix(".json.tmp")
    with tmp_file.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    tmp_file.replace(STATE_FILE)


def item_to_dict(item: Item) -> dict:
    return {
        "site": item.site,
        "productID": item.productID,
        "productName": item.productName,
        "productURL": item.productURL,
        "imageURL": item.imageURL,
        "price": str(item.price) if item.price is not None else None,
    }


def notify(
    style: str,
    item: Item,
    args: dict,
    old_price: int | None = None,
    discord_hook_url: str | None = None,
    telegram_token: str | None = None,
    telegram_chat_id: str | None = None,
) -> None:
    proxies = args.get("proxies")
    mercari_extra = {}

    if item.site == "mercari":
        ext = args.get("mercari_settings", {}).get("extra_display") or {}
        if any(ext.values()):
            mercari_url = f"https://zenmarket.jp/ja/mercariproduct.aspx?itemCode={item.productID}"
            condition, seller_id, seller_name, seller_rate = mercari_details(mercari_url, args)
            if ext.get("seller"):
                mercari_extra["セラー"] = f"{seller_name} (ID: {seller_id}; 評価: ★{seller_rate})"
            if ext.get("condition"):
                mercari_extra["商品の状態"] = f"#{condition}"

    price_text = f"{item.price} 円" if old_price is None else f"~~{old_price}~~ {item.price} 円"
    tg_price_text = f"{item.price} 円" if old_price is None else f"<del>{old_price}</del> {item.price} 円"

    for attempt in range(3):
        try:
            if style == "discord" and discord_hook_url:
                embed = {
                    "title": f"[{SITE_NAME.get(item.site, item.site)}] {item.productName}",
                    "url": item.productURL,
                    "fields": [{"name": "価格:", "value": price_text, "inline": False}]
                    + [{"name": f"{k}:", "value": v, "inline": False} for k, v in mercari_extra.items()],
                }
                if args.get("image_display") and item.imageURL:
                    embed["image"] = {"url": item.imageURL}

                response = requests.post(
                    discord_hook_url,
                    data=json.dumps({"embeds": [embed], "username": "Mercari"}),
                    headers={"Content-Type": "application/json"},
                    proxies=proxies,
                    timeout=20,
                )
            elif style == "telegram" and telegram_token and telegram_chat_id:
                extra_block = (
                    "\n" + "\n".join(f"<b>{k}:</b>\n{v}" for k, v in mercari_extra.items())
                    if mercari_extra
                    else ""
                )
                message = (
                    f'<a href="{item.productURL}"><b>[{SITE_NAME.get(item.site, item.site)}] {item.productName}</b></a>\n'
                    f"<b>価格:</b>\n{tg_price_text}{extra_block}"
                )

                if args.get("image_display") and item.imageURL:
                    img_res = requests.get(item.imageURL, proxies=proxies, timeout=20)
                    img_res.raise_for_status()
                    files = {"photo": ("image.jpg", BytesIO(img_res.content))}
                    response = requests.post(
                        f"https://api.telegram.org/bot{telegram_token}/sendPhoto",
                        data={"chat_id": telegram_chat_id, "caption": message, "parse_mode": "HTML"},
                        files=files,
                        proxies=proxies,
                        timeout=30,
                    )
                else:
                    response = requests.post(
                        f"https://api.telegram.org/bot{telegram_token}/sendMessage",
                        json={
                            "chat_id": telegram_chat_id,
                            "text": message,
                            "parse_mode": "HTML",
                            "disable_web_page_preview": False,
                        },
                        proxies=proxies,
                        timeout=20,
                    )
            else:
                return

            if response.ok:
                time.sleep(1)
                return
            logging.warning(f"Notify {style} HTTP {response.status_code}: {response.text[:200]}")
        except Exception as e:
            logging.warning(f"Notify {style} attempt {attempt + 1} failed: {e}")

        time.sleep(5)


def run() -> None:
    args = load_json()
    state = load_state()
    is_first_run = len(state) == 0

    new_items: dict[str, Item] = {}
    reduced_items: dict[str, tuple[Item, int]] = {}
    excludes = args["exclude"]

    for keyword in args["keywords"]:
        found = search(keyword, args)
        for item in found:
            if not item.productName or item.price is None:
                continue
            if any(e in item.productName for e in excludes):
                continue

            try:
                price_int = int(item.price)
            except (TypeError, ValueError):
                continue

            if keyword in args["price_min"] and price_int < int(args["price_min"][keyword]):
                continue
            if keyword in args["price_max"] and price_int > int(args["price_max"][keyword]):
                continue

            if item.id not in state:
                # старі лоти, що вперше потрапили у видачу, лише запам'ятовуємо
                is_old = item.created is not None and datetime.now(item.created.tzinfo) - item.created > MAX_AGE
                if not is_first_run and not is_old:
                    new_items[item.id] = item
                state[item.id] = item_to_dict(item)
            else:
                old_raw = state[item.id].get("price")
                try:
                    old_price = int(old_raw)
                except (TypeError, ValueError):
                    old_price = price_int

                if price_int < old_price:
                    reduced_items[item.id] = (item, old_price)
                state[item.id] = item_to_dict(item)

    if is_first_run:
        logging.info(f"Initial baseline saved ({len(state)} items). No notifications sent.")
        save_state(state)
        return

    for item_id, item in new_items.items():
        if not is_available(item):
            logging.info(f"Skipped unavailable item: {item.productURL}")
            continue
        logging.info(f"Found new item: {item.productURL}")
        if args["discord_hook_url"]:
            notify("discord", item, args, discord_hook_url=args["discord_hook_url"])
        if args["telegram_token"] and args["telegram_chat_id"]:
            notify(
                "telegram",
                item,
                args,
                telegram_token=args["telegram_token"],
                telegram_chat_id=args["telegram_chat_id"],
            )

    for item_id, (item, old_price) in reduced_items.items():
        logging.info(f"Price drop ({old_price} -> {item.price}): {item.productURL}")
        if args["discord_hook_url"]:
            notify("discord", item, args, old_price=old_price, discord_hook_url=args["discord_hook_url"])
        if args["telegram_token"] and args["telegram_chat_id"]:
            notify(
                "telegram",
                item,
                args,
                old_price=old_price,
                telegram_token=args["telegram_token"],
                telegram_chat_id=args["telegram_chat_id"],
            )

    if not new_items and not reduced_items:
        logging.info("No new items or price drops found.")

    save_state(state)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        datefmt="%Y-%m-%d %H:%M:%S",
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    run()
