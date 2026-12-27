"""Client for Vinted search (unofficial: Vinted has no public API).

History: until ~2026-09-08 the site served `/api/v2/catalog/items`; that route now
returns 404. Two transports replace it, tried in this order:

1. "api"  — JSON from `https://api.vinted.<tld>/svc-catalogue/items`, with the
   anonymous session (cookies + X-Anon-Id) from the home page. Light (~100 KB).
2. "page" — the catalog page itself, `https://www.vinted.<tld>/catalog?...` with the
   `RSC: 1` header: Next.js returns its server-component payload, which embeds the
   96 result rows. Heavy (several MB) but it is what the website itself renders.

If "api" fails (404/400/not JSON), the client switches to "page" and retries "api"
again a few hours later. Force one with VC_MODE=api or VC_MODE=page.
"""
import asyncio
import json
import logging
import os
import random
import re
import time
from urllib.parse import parse_qsl, urlencode, urlparse

import httpx

log = logging.getLogger("vinted")

# Checked 2026-12-27: Vinted answers 403 to this client when it claims to be Chrome.
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:145.0) Gecko/20100101 Firefox/145.0",
]

# Vinted "status" (condition) ids used in search filters
STATUSES = {
    "6": "Новое с биркой",
    "1": "Новое без бирки",
    "2": "Очень хорошее",
    "3": "Хорошее",
    "4": "Удовлетворительное",
    "7": "Не полностью работает",
}

# Default country site; override with VC_DOMAIN=fr / de / pl ...
DEFAULT_DOMAIN = os.environ.get("VC_DOMAIN", "lt")

DOMAINS = ["lt", "lv", "ee", "pl", "de", "fr", "it", "es", "nl", "be", "at", "cz", "sk", "pt", "lu", "co.uk", "com", "se", "dk", "fi", "ro", "hu", "hr", "gr", "ie"]

LOCALES = {"lt": "lt-LT", "lv": "lv-LV", "ee": "et-EE", "pl": "pl-PL", "de": "de-DE", "fr": "fr-FR",
           "it": "it-IT", "es": "es-ES", "nl": "nl-NL", "be": "fr-BE", "at": "de-AT", "cz": "cs-CZ",
           "sk": "sk-SK", "pt": "pt-PT", "lu": "fr-LU", "co.uk": "en-GB", "com": "en-US", "se": "sv-SE",
           "dk": "da-DK", "fi": "fi-FI", "ro": "ro-RO", "hu": "hu-HU", "hr": "hr-HR", "gr": "el-GR",
           "ie": "en-IE"}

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


def _g(d: dict, *keys):
    """First non-empty value among snake_case / camelCase spellings."""
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def normalize(it: dict, base: str) -> dict | None:
    """Flatten one search row. Accepts the old snake_case API items, the svc-catalogue
    items and the camelCase `productItem` rows embedded in the catalog page."""
    if isinstance(it.get("productItem"), dict):
        it = it["productItem"]
    vid = _int(_g(it, "id"), 0) or _int((_g(it, "item_box", "itemBox") or {}).get("item_id"), 0)
    if not vid:
        return None
    price_raw = it.get("price")
    currency = None
    if isinstance(price_raw, dict):
        currency = _g(price_raw, "currency_code", "currencyCode")
    currency = currency or it.get("currency") or "EUR"

    photos = it.get("photos") if isinstance(it.get("photos"), list) else []
    photo = it.get("photo") if isinstance(it.get("photo"), dict) else (photos[0] if photos and isinstance(photos[0], dict) else {})
    photo_url = _g(photo, "url", "fullSizeUrl", "full_size_url") or _g(it, "thumbnailUrl", "thumbnail_url") or ""
    if not isinstance(photo_url, str):
        photo_url = ""
    hr = _g(photo, "high_resolution", "highResolution") or {}
    created = float(hr["timestamp"]) if isinstance(hr, dict) and hr.get("timestamp") else None

    box = _g(it, "item_box", "itemBox") or {}
    first_line = (_g(box, "first_line", "firstLine") or "").strip()
    second_line = (_g(box, "second_line", "secondLine") or "").strip()

    brand = _g(it, "brand_title", "brandTitle")
    if not brand and isinstance(it.get("brand"), dict):
        brand = _g(it["brand"], "title", "name")
    size = _g(it, "size_title", "sizeTitle") or ""
    status = it.get("status")
    if isinstance(status, dict):
        status = _g(status, "title", "value", "name")
    # The item box second line is "<size> · <condition>" or just "<condition>"
    parts = [p.strip() for p in re.split(r"\s*[·•|]\s*", second_line) if p.strip()]
    if not status and parts:
        status = parts[-1]
    if not size and len(parts) > 1:
        size = parts[0]
    # without a brand Vinted puts the title there
    if not brand and first_line and first_line != (it.get("title") or "").strip():
        brand = first_line  # Vinted-normalised brand (+ model for electronics)

    user = it.get("user") if isinstance(it.get("user"), dict) else {}
    url = it.get("url") or it.get("path") or f"/items/{vid}"
    if url.startswith("/"):
        url = base + url
    return {
        "vinted_id": vid,
        "title": it.get("title") or first_line or "",
        "brand": (brand or "").strip(),
        "size": size or "",
        "status": status or "",
        "price": _money(price_raw),
        "total": _money(_g(it, "total_item_price", "totalItemPrice")),
        "currency": currency,
        "url": url,
        "photo": photo_url,
        "seller": _g(user, "login", "name") or "",
        "seller_id": _int(user.get("id"), None),
        "favourites": _int(_g(it, "favourite_count", "favouriteCount"), 0),
        "views": _int(_g(it, "view_count", "viewCount"), 0),
        "created_ts": created,
        "promoted": bool(_g(it, "promoted", "isPromoted")),
    }


def _ids(v) -> list[str]:
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def api_params(f: dict, page: int = 1) -> dict:
    """Query for api.vinted.<tld>/svc-catalogue/items."""
    p = {"page": page, "per_page": 96, "order": f.get("order") or "newest_first"}
    if f.get("search_text"):
        p["search_text"] = f["search_text"]
    for field, attr in (("catalog_ids", "catalog"), ("brand_ids", "brand"),
                        ("size_ids", "size"), ("status_ids", "status")):
        if _ids(f.get(field)):
            p[f"attribute_ids[{attr}]"] = ",".join(_ids(f[field]))
    if f.get("price_from") not in (None, ""):
        p["price_from"] = f["price_from"]
    if f.get("price_to") not in (None, ""):
        p["price_to"] = f["price_to"]
    if "price_from" in p or "price_to" in p:
        p["currency"] = "EUR"
    return p


def page_params(f: dict, page: int = 1) -> list[tuple[str, str]]:
    """Query for www.vinted.<tld>/catalog — exactly what the website puts in its URL."""
    p: list[tuple[str, str]] = [("order", f.get("order") or "newest_first"), ("page", str(page))]
    if f.get("search_text"):
        p.append(("search_text", f["search_text"]))
    for field, name in (("catalog_ids", "catalog[]"), ("brand_ids", "brand_ids[]"),
                        ("size_ids", "size_ids[]"), ("status_ids", "status_ids[]")):
        p += [(name, x) for x in _ids(f.get(field))]
    for key in ("price_from", "price_to"):
        if f.get(key) not in (None, ""):
            p.append((key, str(f[key])))
    if f.get("price_from") not in (None, "") or f.get("price_to") not in (None, ""):
        p.append(("currency", "EUR"))
    p += parse_qsl(f.get("extra_params") or "")
    return p


# kept for the probe/backward compatibility
filter_params = api_params

# URL params that map onto filter fields or are per-visit noise
_KNOWN = {"search_text", "catalog[]", "catalog_ids[]", "catalog_ids", "catalog", "brand_ids[]", "brand_ids",
          "brand_id", "size_ids[]", "size_ids", "status_ids[]", "status_ids", "status[]", "price_from",
          "price_to", "currency", "order", "page", "per_page", "time", "search_id", "search_session_id",
          "disabled_personalization", "search_start_type", "referrer", "ref"}


def parse_catalog_url(url: str) -> dict:
    """Turn a URL copied from the Vinted website search into filter fields.
    Params without a dedicated field (e.g. brand_collection_ids[] — a phone model,
    color_ids[], material_ids[]) are kept in `extra_params` and sent as is."""
    url = url.strip()
    if url and "://" not in url:
        url = "https://" + url
    u = urlparse(url)
    host = u.netloc.lower()
    domain = DEFAULT_DOMAIN
    if "vinted." in host:
        domain = host.split("vinted.", 1)[1]
    pairs = parse_qsl(u.query, keep_blank_values=False)

    def multi(*names):
        vals = []
        for k, v in pairs:
            if k in names:
                vals.extend(x for x in v.split(",") if x)
        return ",".join(dict.fromkeys(vals))

    def first(name):
        return next((v for k, v in pairs if k == name), None)

    out = {
        "domain": domain,
        "search_text": first("search_text") or "",
        "catalog_ids": multi("catalog[]", "catalog_ids[]", "catalog_ids", "catalog"),
        "brand_ids": multi("brand_ids[]", "brand_ids", "brand_id"),
        "size_ids": multi("size_ids[]", "size_ids"),
        "status_ids": multi("status_ids[]", "status_ids", "status[]"),
        "price_from": _money(first("price_from")),
        "price_to": _money(first("price_to")),
        "order": first("order") or "",  # the site omits it for its default, relevance
        "extra_params": urlencode([(k, v) for k, v in pairs if k not in _KNOWN], safe="[]"),
    }
    # filters inside the path: /catalog/3678-headphones, /brand/113926-sony,
    # /catalog/3678-headphones/brand/113926-sony
    names = {}
    for kind, vid, slug in re.findall(r"/(catalog|brand)/(\d+)(?:-([^/]*))?", u.path):
        field = f"{kind}_ids"
        out[field] = ",".join(dict.fromkeys(_ids(out[field]) + [vid]))
        names[kind] = slug.replace("-", " ").strip()
    title = [names.get("brand", "").title(), names.get("catalog", ""), out["search_text"]]
    if any(names.values()):
        out["name_hint"] = " · ".join(x for x in title if x)
    return out


_ITEM_RX = re.compile(r"/items/(\d+)(?:-([^/?#]*))?")


def item_ref(url: str) -> tuple[int, str] | None:
    """(item id, slug words) if the URL points at a single listing, else None."""
    m = _ITEM_RX.search(urlparse(url if "://" in url else "https://" + url.strip()).path)
    if not m:
        return None
    return int(m.group(1)), (m.group(2) or "").replace("-", " ").strip()


def has_search(f: dict) -> bool:
    return any(f.get(k) for k in ("search_text", "catalog_ids", "brand_ids", "size_ids", "extra_params"))


# ---------- Next.js RSC ("flight") payload of the catalog page ----------

_NEXT_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,\s*("(?:[^"\\]|\\.)*")\]\)', re.S)


def flight_decode(text: str) -> str:
    """Raw flight payload from either an HTML page or an `RSC: 1` response."""
    if "self.__next_f.push" not in text:
        return text
    out = []
    for raw in _NEXT_CHUNK.findall(text):
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return "".join(out)


def _balanced(text: str, start: int) -> str | None:
    """The JSON array/object starting at text[start], respecting strings and escapes
    (titles contain quotes and brackets, so a regex would cut them)."""
    if start >= len(text) or text[start] not in "[{":
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def flight_values(payload: str, key: str):
    """Every decodable object/array value of `"key":` in the payload, in order."""
    needle = f'"{key}":'
    pos = 0
    while True:
        i = payload.find(needle, pos)
        if i < 0:
            return
        j = i + len(needle)
        while j < len(payload) and payload[j] in " \r\n\t":
            j += 1
        raw = _balanced(payload, j)
        if raw is None:
            pos = j
            continue
        pos = j + len(raw)
        try:
            yield json.loads(raw)
        except json.JSONDecodeError:
            continue


def flight_items(payload: str) -> list[dict]:
    """Result rows of a catalog page payload ([] if none)."""
    def is_row(r):
        return isinstance(r, dict) and ("productItem" in r or ("title" in r and "price" in r))
    for v in flight_values(payload, "items"):
        rows = v.get("items") if isinstance(v, dict) else v
        if isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows) and any(is_row(r) for r in rows):
            return [r for r in rows if is_row(r)]
    return []


class VintedClient:
    def __init__(self, domain: str = DEFAULT_DOMAIN, proxy: str | None = None):
        self.domain = domain
        self.base = f"https://www.vinted.{domain}"
        self.api_base = f"https://api.vinted.{domain}"
        self.locale = LOCALES.get(domain, "en-US")
        self.proxy = proxy or os.environ.get("VC_PROXY") or None
        self.mode = (os.environ.get("VC_MODE") or "auto").lower()  # auto | api | page
        self.last_mode = None
        self.waiting = None  # why the current request is being retried, for the UI
        self._api_retry_at = 0.0
        self._client: httpx.AsyncClient | None = None
        self._session_ok = False
        self._anon_id: str | None = None
        self._ua = random.choice(USER_AGENTS)
        self._last_req = 0.0
        self._lock = asyncio.Lock()
        self.min_gap = float(os.environ.get("VC_MIN_GAP", "3"))  # seconds between requests per domain

    # ---- session ----
    def _new_client(self):
        kw = dict(headers={"User-Agent": self._ua,
                           "Accept-Language": f"{self.locale},{self.locale.split('-')[0]};q=0.9,en;q=0.8"},
                  follow_redirects=True, timeout=30)
        if self.proxy:
            kw["proxy"] = self.proxy
        return httpx.AsyncClient(**kw)

    async def _refresh_session(self):
        if self._client:
            await self._client.aclose()
        self._ua = random.choice(USER_AGENTS)
        self._client = self._new_client()
        r = await self._client.get(self.base + "/", headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Upgrade-Insecure-Requests": "1", "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1"})
        if r.status_code >= 400:
            raise VintedError(f"главная страница {self.base} ответила HTTP {r.status_code} "
                              "(вероятно, защита от ботов; попробуйте позже или через VC_PROXY)")
        self._anon_id = (r.headers.get("x-anon-id") or self._client.cookies.get("anon_id") or "").strip() or None
        self._session_ok = True

    def _cookie_header(self) -> str:
        seen = {}
        for c in self._client.cookies.jar:
            seen[c.name] = c.value
        return "; ".join(f"{k}={v}" for k, v in seen.items())

    async def _throttle(self):
        wait = self._last_req + self.min_gap + random.uniform(0, 1.5) - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_req = time.time()

    def _retry(self, why: str) -> str:
        log.warning("vinted.%s: %s, повторяю", self.domain, why)
        self.waiting = why
        return why

    async def _get(self, url: str, params, headers_fn) -> httpx.Response:
        try:
            return await self._get_retrying(url, params, headers_fn)
        finally:
            self.waiting = None

    async def _get_retrying(self, url: str, params, headers_fn) -> httpx.Response:
        """GET with session bootstrap, throttling and retries on 401/403/429/network.
        Returns the response for any other status; the caller interprets it."""
        last = ""
        for attempt in range(4):
            try:
                if not self._session_ok:
                    await self._refresh_session()
                await self._throttle()
                r = await self._client.get(url, params=params, headers=headers_fn())
            except httpx.HTTPError as e:
                last = self._retry(f"сеть: {e.__class__.__name__}: {e}")
                self._session_ok = False
                await asyncio.sleep(3 * (attempt + 1))
                continue
            except VintedError as e:
                last = self._retry(str(e))
                await asyncio.sleep(5 * (attempt + 1))
                continue
            if r.status_code in (401, 403):
                last = self._retry(f"HTTP {r.status_code} (сессия истекла или защита от ботов)")
                self._session_ok = False
                await asyncio.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 429:
                last = self._retry("HTTP 429 (слишком частые запросы)")
                await asyncio.sleep(20 * (attempt + 1))
                continue
            return r
        raise VintedError(last or "не удалось получить ответ")

    # ---- transports ----
    async def _search_api(self, f: dict, page: int) -> list[dict] | None:
        """None means "this transport does not work here" (fall back), not "no results"."""
        def headers():
            h = {"Accept": "application/json, text/plain, */*", "Origin": self.base, "Referer": self.base + "/",
                 "Locale": self.locale, "Platform": "web", "X-Next-App": "marketplace-web",
                 "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-site",
                 "Cookie": self._cookie_header()}
            if self._anon_id:
                h["X-Anon-Id"] = self._anon_id
            return h
        r = await self._get(self.api_base + "/svc-catalogue/items", api_params(f, page), headers)
        if r.status_code != 200:
            log.info("%s api transport: HTTP %s, switching to catalog page", self.domain, r.status_code)
            return None
        try:
            data = r.json()
        except ValueError:
            log.info("%s api transport: response is not JSON, switching to catalog page", self.domain)
            return None
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return None
        return [x for x in (normalize(i, self.base) for i in rows if isinstance(i, dict)) if x]

    async def _search_page(self, f: dict, page: int) -> list[dict]:
        def headers():
            return {"Accept": "text/x-component", "RSC": "1", "Referer": self.base + "/catalog",
                    "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"}
        r = await self._get(self.base + "/catalog", page_params(f, page), headers)
        if r.status_code >= 400:
            raise VintedError(f"страница каталога: HTTP {r.status_code}")
        payload = flight_decode(r.text)
        rows = flight_items(payload)
        if not rows and "initialCatalogState" not in payload and "catalogItems" not in payload:
            self._session_ok = False
            raise VintedError("страница каталога пришла без данных (формат сменился или сработала защита от ботов)")
        return [x for x in (normalize(i, self.base) for i in rows) if x]

    async def search(self, f: dict, page: int = 1, per_page: int = 96) -> list[dict]:
        async with self._lock:
            use_api = self.mode == "api" or (self.mode == "auto" and not f.get("extra_params")
                                              and time.time() >= self._api_retry_at)
            if use_api:
                try:
                    res = await self._search_api(f, page)
                except VintedError as e:
                    if self.mode == "api":
                        raise
                    log.info("%s api transport failed (%s), trying catalog page", self.domain, e)
                    res = None
                if res is not None:
                    self.last_mode = "api"
                    return res
                if self.mode == "api":
                    raise VintedError("api.vinted: эндпоинт svc-catalogue не ответил данными")
                self._api_retry_at = time.time() + 6 * 3600
            self.last_mode = "page"
            return await self._search_page(f, page)

    async def similar_filter(self, url: str) -> dict:
        """Filter fields for "listings like this one": the item page links to its model
        (`model_nav` attribute -> catalog + brand_collection ids); otherwise brand + name."""
        ref = item_ref(url)
        vid, slug = ref
        payload = ""
        async with self._lock:
            try:
                r = await self._get(f"{self.base}/items/{vid}", None,
                                    lambda: {"Accept": "text/x-component", "RSC": "1", "Referer": self.base + "/"})
                if r.status_code == 404:
                    raise VintedError("объявление не найдено (возможно, удалено)")
                if r.status_code < 400:
                    payload = flight_decode(r.text)
            except VintedError as e:
                if "не найдено" in str(e):
                    raise
                log.info("item page %s: %s", vid, e)
        attrs = {}
        for v in flight_values(payload, "attributes"):
            if isinstance(v, list) and any(isinstance(a, dict) and a.get("code") for a in v):
                attrs = {a["code"]: (a.get("data") or {}) for a in v if isinstance(a, dict) and a.get("code")}
                break
        name = None
        for v in flight_values(payload, "jsonLd"):
            if isinstance(v, dict) and v.get("name"):
                name = v["name"]
                break
        model, brand = attrs.get("model_nav") or {}, attrs.get("brand") or {}
        if model.get("url"):
            out = parse_catalog_url(self.base + model["url"])
            out["note"] = f"Это ссылка на объявление. Анализирую все объявления модели «{model.get('value')}»."
            out["name_hint"] = model.get("value") or name or slug
        else:
            out = parse_catalog_url(self.base + "/catalog")
            out["search_text"] = name or slug
            if brand.get("id"):
                out["brand_ids"] = str(brand["id"])
            what = f"«{out['search_text']}»" + (f", бренд {brand.get('value')}" if brand.get("value") else "")
            out["note"] = (f"Это ссылка на объявление. Модель на нём не указана, ищу похожие по названию: {what}. "
                           "Точнее будет выбрать категорию и модель в фильтрах сайта и вставить ссылку на поиск.")
            out["name_hint"] = name or slug
        return out

    async def item_state(self, vinted_id: int) -> str | None:
        """Best effort: 'sold' / 'reserved' / 'gone' / 'active', None if unknown."""
        async with self._lock:
            try:
                r = await self._get(f"{self.base}/items/{vinted_id}", None,
                                    lambda: {"Accept": "text/x-component", "RSC": "1"})
            except VintedError:
                return None
        if r.status_code == 404:
            return "gone"
        if r.status_code != 200:
            return None
        t = r.text
        if re.search(r'"(?:isClosed|is_closed|isSold|is_sold)"\s*:\s*true', t):
            return "sold"
        if re.search(r'"(?:isReserved|is_reserved)"\s*:\s*true', t):
            return "reserved"
        return "active"

    async def close(self):
        if self._client:
            await self._client.aclose()


_clients: dict[str, object] = {}


def get_client(domain: str):
    if os.environ.get("VC_DEMO") == "1":
        from .demo import DemoClient
        return _clients.setdefault("demo:" + domain, DemoClient(domain))
    return _clients.setdefault(domain, VintedClient(domain))
