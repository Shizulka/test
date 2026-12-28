import asyncio
import logging
import time

from mercapi import Mercapi
from mercapi.requests import SearchRequestData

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
        self.created = None


def _is_regular(pid: str) -> bool:
    # звичайні лоти мають ID виду m123..., решта - Mercari Shops
    return pid.startswith("m") and pid[1:].isdigit()


def is_available(item: Item) -> bool:
    # для Mercari Shops цей запит, імовірно, не підходить, тому їх не перевіряємо
    if not _is_regular(item.productID):
        return True

    async def check():
        found = await Mercapi().item(item.productID)
        return found is not None and found.status == "on_sale"

    try:
        return asyncio.run(check())
    except Exception as e:
        logging.warning(f"Availability check failed for {item.productID}: {e}")
        return True  # краще зайве повідомлення, ніж пропущений лот


async def _fetch_mercari_async(keyword: str, maximum_page: int = 1) -> list[Item]:
    client = Mercapi()
    items: list[Item] = []
    seen_ids: set[str] = set()

    for page in range(1, maximum_page + 1):
        for attempt in range(3):
            try:
                res = await client.search(
                    keyword,
                    sort_by=SearchRequestData.SortBy.SORT_CREATED_TIME,
                    sort_order=SearchRequestData.SortOrder.ORDER_DESC,
                    status=[SearchRequestData.Status.STATUS_ON_SALE],
                )
                raw_items = getattr(res, "items", None) or []
                for raw in raw_items:
                    pid = str(getattr(raw, "id_", None) or getattr(raw, "id", "") or "").strip()
                    if not pid or pid in seen_ids:
                        continue
                    seen_ids.add(pid)

                    item = Item("mercari", pid)
                    item.productName = getattr(raw, "name", None)
                    price = getattr(raw, "price", None)
                    item.price = str(price) if price is not None else None

                    photos = getattr(raw, "thumbnails", None) or []
                    item.imageURL = photos[0] if photos else None
                    path = "item" if _is_regular(pid) else "shops/product"
                    item.productURL = f"https://jp.mercari.com/{path}/{pid}"
                    item.created = getattr(raw, "created", None)
                    items.append(item)
                break
            except Exception as e:
                logging.warning(f"Mercari search error (p={page}, attempt={attempt + 1}): {e}")
                await asyncio.sleep(2 * (attempt + 1))

        if page < maximum_page:
            await asyncio.sleep(1.5)

    return items


def search(keyword, args, sites=None, maximum_page=2) -> list[Item]:
    if sites is None:
        sites = ["mercari"]

    results: list[Item] = []
    for site in sites:
        if site != "mercari":
            logging.info(f"Skipping unsupported/disabled site: {site}")
            continue

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # На випадок виклику з уже активного event loop
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                found = pool.submit(asyncio.run, _fetch_mercari_async(keyword, maximum_page=1)).result()
        else:
            found = asyncio.run(_fetch_mercari_async(keyword, maximum_page=1))

        logging.info(f"mercari '{keyword}': fetched {len(found)} items")
        results.extend(found)
        time.sleep(1)

    return results


def mercari_details(url, args):
    return "不明", "不明", "不明", "不明"
