"""Minimal client for Vinted's public catalog API (the same one the website uses).

Vinted has no official public API. The site hands out an anonymous session cookie
(`access_token_web`) on the first page load; with it, /api/v2/catalog/items works
without logging in. The client refreshes the cookie on 401/403 and backs off on 429.
"""
import asyncio
import logging
import os
import random
import time
from urllib.parse import parse_qs, urlparse

import httpx

log = logging.getLogger("vinted")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
]

# Vinted "status" (condition) ids
STATUSES = {
    "6": "Новое с биркой",
    "1": "Новое без бирки",
    "2": "Очень хорошее",
    "3": "Хорошее",
    "4": "Удовлетворительное",
}

# Default country site; override with VC_DOMAIN=fr / de / pl ...
DEFAULT_DOMAIN = os.environ.get("VC_DOMAIN", "lt")

DOMAINS = ["lt", "lv", "ee", "pl", "de", "fr", "it", "es", "nl", "be", "at", "cz", "sk", "pt", "lu", "co.uk", "com", "se", "dk", "fi", "ro", "hu", "hr", "gr", "ie"]


class VintedError(Exception):
    pass


def _money(v):
    if v is None:
        return None
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def normalize(it: dict, base: str) -> dict:
    """Bring an API item to a flat dict; tolerant to both old and new payload formats."""
    photo = it.get("photo") or ((it.get("photos") or [None])[0]) or {}
    price = _money(it.get("price"))
    currency = (it.get("price") or {}).get("currency_code") if isinstance(it.get("price"), dict) else it.get("currency")
    created = None
    hr = photo.get("high_resolution") or {}
    if hr.get("timestamp"):
        created = float(hr["timestamp"])
    user = it.get("user") or {}
    url = it.get("url") or f"{base}/items/{it.get('id')}"
    if url.startswith("/"):
        url = base + url
    return {
        "vinted_id": int(it["id"]),
        "title": it.get("title") or "",
        "brand": (it.get("brand_title") or "").strip(),
        "size": it.get("size_title") or "",
        "status": it.get("status") or "",
        "price": price,
        "total": _money(it.get("total_item_price")),
        "currency": currency or "EUR",
        "url": url,
        "photo": photo.get("url") or "",
        "seller": user.get("login") or "",
        "seller_id": user.get("id"),
        "favourites": int(it.get("favourite_count") or 0),
        "views": int(it.get("view_count") or 0),
        "created_ts": created,
    }


def filter_params(f: dict, page: int = 1, per_page: int = 96) -> dict:
    p = {"page": page, "per_page": per_page, "order": "newest_first"}
    if f.get("search_text"):
        p["search_text"] = f["search_text"]
    for key in ("catalog_ids", "brand_ids", "size_ids", "status_ids"):
        if f.get(key):
            p[key] = ",".join(x.strip() for x in str(f[key]).split(",") if x.strip())
    if f.get("price_from") not in (None, ""):
        p["price_from"] = f["price_from"]
    if f.get("price_to") not in (None, ""):
        p["price_to"] = f["price_to"]
    return p


def parse_catalog_url(url: str) -> dict:
    """Turn a URL copied from the Vinted website search into filter fields."""
    u = urlparse(url.strip())
    host = u.netloc.lower()
    domain = DEFAULT_DOMAIN
    if "vinted." in host:
        domain = host.split("vinted.", 1)[1]
    q = parse_qs(u.query)

    def multi(*names):
        vals = []
        for n in names:
            for v in q.get(n, []):
                vals.extend(x for x in v.split(",") if x)
        return ",".join(dict.fromkeys(vals))

    out = {
        "domain": domain,
        "search_text": (q.get("search_text") or [""])[0],
        "catalog_ids": multi("catalog[]", "catalog_ids[]", "catalog_ids", "catalog"),
        "brand_ids": multi("brand_ids[]", "brand_ids", "brand_id"),
        "size_ids": multi("size_ids[]", "size_ids"),
        "status_ids": multi("status_ids[]", "status_ids", "status[]"),
        "price_from": _money((q.get("price_from") or [None])[0]),
        "price_to": _money((q.get("price_to") or [None])[0]),
    }
    # /catalog/1206-mens-jackets style path
    parts = [p for p in u.path.split("/") if p]
    if not out["catalog_ids"] and len(parts) >= 2 and parts[0] == "catalog":
        cid = parts[1].split("-")[0]
        if cid.isdigit():
            out["catalog_ids"] = cid
    return out


class VintedClient:
    def __init__(self, domain: str = DEFAULT_DOMAIN, proxy: str | None = None):
        self.base = f"https://www.vinted.{domain}"
        self.proxy = proxy or os.environ.get("VC_PROXY") or None
        self._client: httpx.AsyncClient | None = None
        self._session_ok = False
        self._last_req = 0.0
        self._lock = asyncio.Lock()
        self.min_gap = float(os.environ.get("VC_MIN_GAP", "3"))  # seconds between requests per domain

    def _new_client(self):
        kw = dict(
            headers={
                "User-Agent": random.choice(USER_AGENTS),
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "application/json, text/plain, */*",
            },
            follow_redirects=True,
            timeout=25,
        )
        if self.proxy:
            kw["proxy"] = self.proxy
        return httpx.AsyncClient(**kw)

    async def _refresh_session(self):
        if self._client:
            await self._client.aclose()
        self._client = self._new_client()
        r = await self._client.get(self.base + "/", headers={"Accept": "text/html"})
        if r.status_code >= 400:
            raise VintedError(f"Главная страница вернула {r.status_code}")
        self._session_ok = True

    async def _throttle(self):
        wait = self._last_req + self.min_gap + random.uniform(0, 1.5) - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_req = time.time()

    async def get_json(self, path: str, params: dict | None = None) -> dict:
        async with self._lock:
            last = ""
            for attempt in range(4):
                try:
                    if not self._session_ok:
                        await self._refresh_session()
                    await self._throttle()
                    r = await self._client.get(self.base + path, params=params)
                except httpx.HTTPError as e:
                    last = f"сеть: {e!r}"
                    await asyncio.sleep(3 * (attempt + 1))
                    continue
                if r.status_code in (401, 403):
                    last = f"HTTP {r.status_code} (сессия/антибот)"
                    self._session_ok = False
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                if r.status_code == 429:
                    last = "HTTP 429 (слишком часто)"
                    await asyncio.sleep(20 * (attempt + 1))
                    continue
                if r.status_code >= 400:
                    raise VintedError(f"HTTP {r.status_code}: {r.text[:200]}")
                return r.json()
            raise VintedError(last or "не удалось получить ответ")

    async def search(self, f: dict, page: int = 1, per_page: int = 96) -> list[dict]:
        data = await self.get_json("/api/v2/catalog/items", filter_params(f, page, per_page))
        return [normalize(i, self.base) for i in data.get("items", []) if i.get("id")]

    async def item_state(self, vinted_id: int) -> str | None:
        """Best effort: 'sold' / 'reserved' / 'active' / None if unknown."""
        try:
            data = await self.get_json(f"/api/v2/items/{vinted_id}")
        except VintedError:
            return None
        it = data.get("item") or {}
        if it.get("is_closed") or it.get("is_sold"):
            return "sold"
        if it.get("is_reserved"):
            return "reserved"
        return "active" if it else None

    async def close(self):
        if self._client:
            await self._client.aclose()


_clients: dict[str, object] = {}


def get_client(domain: str):
    if os.environ.get("VC_DEMO") == "1":
        from .demo import DemoClient
        return _clients.setdefault("demo:" + domain, DemoClient(domain))
    return _clients.setdefault(domain, VintedClient(domain))
