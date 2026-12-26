import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import analyzer, db, notify, scanner
from .vinted import DEFAULT_DOMAIN, DOMAINS, STATUSES, VintedError, get_client, has_search, item_ref, parse_catalog_url

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
STATIC = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(app):
    db.conn()
    task = asyncio.create_task(scanner.loop())
    yield
    task.cancel()


app = FastAPI(title="Vinted Checker", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


# ---------------- filters ----------------

class FilterIn(BaseModel):
    name: str
    domain: str = DEFAULT_DOMAIN
    search_text: str = ""
    catalog_ids: str = ""
    brand_ids: str = ""
    size_ids: str = ""
    status_ids: str = ""
    price_from: Optional[float] = None
    price_to: Optional[float] = None
    include_words: str = ""
    exclude_words: str = ""
    extra_params: str = ""
    interval_sec: int = 120
    min_profit: float = 5
    min_discount: float = 0.25
    shipping_cost: float = 3.5
    resale_discount: float = 0.05
    min_samples: int = 10
    window_days: int = 14
    enabled: bool = True
    notify: bool = True


FIELDS = list(FilterIn.model_fields)


@app.get("/api/meta")
def meta():
    return {"domains": DOMAINS, "default_domain": DEFAULT_DOMAIN, "statuses": STATUSES, "demo": os.environ.get("VC_DEMO") == "1"}


@app.get("/api/filters")
def list_filters():
    rows = db.query("SELECT * FROM filters ORDER BY id")
    since = db.now() - 86400
    for r in rows:
        c = db.one("SELECT COUNT(*) n, SUM(is_deal) d FROM items WHERE filter_id=? AND first_seen>=?", (r["id"], since))
        r["items_24h"], r["deals_24h"] = c["n"] or 0, c["d"] or 0
        r["total_items"] = db.one("SELECT COUNT(*) n FROM items WHERE filter_id=?", (r["id"],))["n"]
    return rows


@app.post("/api/filters")
async def create_filter(f: FilterIn):
    d = f.model_dump()
    fid = db.execute("INSERT INTO filters(%s, created_at) VALUES(%s, ?)" % (",".join(FIELDS), ",".join("?" * len(FIELDS))),
                     (*[d[k] for k in FIELDS], db.now()))
    row = db.one("SELECT * FROM filters WHERE id=?", (fid,))
    if row["enabled"]:
        asyncio.create_task(scanner.scan_filter(row))
    return row


@app.put("/api/filters/{fid}")
def update_filter(fid: int, f: FilterIn):
    d = f.model_dump()
    if not db.one("SELECT id FROM filters WHERE id=?", (fid,)):
        raise HTTPException(404)
    db.execute("UPDATE filters SET %s WHERE id=?" % ",".join(f"{k}=?" for k in FIELDS), (*[d[k] for k in FIELDS], fid))
    return db.one("SELECT * FROM filters WHERE id=?", (fid,))


@app.delete("/api/filters/{fid}")
def delete_filter(fid: int):
    db.execute("DELETE FROM items WHERE filter_id=?", (fid,))
    db.execute("DELETE FROM scan_log WHERE filter_id=?", (fid,))
    db.execute("DELETE FROM filters WHERE id=?", (fid,))
    return {"ok": True}


@app.post("/api/filters/{fid}/scan")
async def scan_now(fid: int):
    row = db.one("SELECT * FROM filters WHERE id=?", (fid,))
    if not row:
        raise HTTPException(404)
    return await scanner.scan_filter(row)


class UrlIn(BaseModel):
    url: str


async def resolve_url(url: str) -> dict:
    """Search URL -> filter fields. Item URL -> fields for "listings like this one"."""
    if not url.strip():
        raise HTTPException(400, "Вставьте ссылку на поиск Vinted")
    if item_ref(url):
        domain = parse_catalog_url(url)["domain"]
        try:
            return await get_client(domain).similar_filter(url)
        except VintedError as e:
            raise HTTPException(502, f"Vinted: {e}")
    out = parse_catalog_url(url)
    if not has_search(out):
        out["note"] = ("В ссылке нет параметров поиска — получится просто лента всех новых вещей. "
                       "Выберите на сайте категорию/бренд/модель или введите запрос и скопируйте ссылку уже после этого.")
    return out


@app.post("/api/parse-url")
async def parse_url(u: UrlIn):
    return await resolve_url(u.url)


# ---------------- monitors (simple mode: link in, feed out) ----------------

class MonitorIn(BaseModel):
    url: str


class MonitorPatch(BaseModel):
    name: Optional[str] = None
    show_from: Optional[float] = None
    show_to: Optional[float] = None
    enabled: Optional[bool] = None


@app.post("/api/monitors")
async def create_monitor(m: MonitorIn):
    """Create a filter from just a link. A price range in the link becomes the feed
    limit, so it can be changed later without losing already collected listings."""
    p = await resolve_url(m.url)
    if not has_search(p):
        raise HTTPException(400, p.get("note") or "В ссылке нет параметров поиска")
    slug = re.search(r"/catalog/\d+-([^/?#]+)", m.url)
    name = (p.get("name_hint") or p.get("search_text") or (slug.group(1).replace("-", " ") if slug else "")
            or "Категория " + (p.get("catalog_ids") or "без названия"))
    show_from, show_to = p.pop("price_from", None), p.pop("price_to", None)
    fields = {k: v for k, v in p.items() if k in FIELDS and v is not None}
    row = await create_filter(FilterIn(**{**fields, "name": name, "notify": False}))
    db.execute("UPDATE filters SET show_from=?, show_to=? WHERE id=?", (show_from, show_to, row["id"]))
    return {**db.one("SELECT * FROM filters WHERE id=?", (row["id"],)), "note": p.get("note")}


@app.patch("/api/monitors/{fid}")
def patch_monitor(fid: int, m: MonitorPatch):
    d = m.model_dump(exclude_unset=True)
    if not (d.get("name") or "").strip():
        d.pop("name", None)
    if d.get("enabled", 0) is None:
        d.pop("enabled")
    if not db.one("SELECT id FROM filters WHERE id=?", (fid,)):
        raise HTTPException(404)
    if d:
        db.execute("UPDATE filters SET %s WHERE id=?" % ",".join(f"{k}=?" for k in d), (*d.values(), fid))
    return db.one("SELECT * FROM filters WHERE id=?", (fid,))


# ---------------- items ----------------

SORTS = {"new": "i.first_seen DESC, i.id ASC", "score": "i.score DESC", "profit": "i.profit DESC",
         "discount": "i.discount DESC", "price": "i.price ASC"}


@app.get("/api/items")
def list_items(filter_id: Optional[int] = None, deals_only: bool = False, starred: bool = False,
               min_score: float = 0, q: str = "", sort: str = "new", hours: float = 0,
               limit: int = 60, offset: int = 0):
    where, args = ["i.hidden=0", "(f.show_from IS NULL OR i.price>=f.show_from)",
                   "(f.show_to IS NULL OR i.price<=f.show_to)"], []
    if filter_id:
        where.append("i.filter_id=?"); args.append(filter_id)
    if deals_only:
        where.append("i.is_deal=1")
    if starred:
        where.append("i.starred=1")
    if min_score:
        where.append("i.score>=?"); args.append(min_score)
    if q:
        where.append("(i.title LIKE ? OR i.brand LIKE ?)"); args += [f"%{q}%", f"%{q}%"]
    if hours:
        where.append("i.first_seen>=?"); args.append(db.now() - hours * 3600)
    order = SORTS.get(sort, SORTS["new"])
    src = " FROM items i JOIN filters f ON f.id=i.filter_id WHERE " + " AND ".join(where)
    # one listing can be caught by several monitors: show it once
    sql = f"SELECT i.*, f.name AS filter_name{src} GROUP BY i.vinted_id ORDER BY {order} LIMIT ? OFFSET ?"
    rows = db.query(sql, (*args, min(limit, 300), offset))
    total = db.one("SELECT COUNT(DISTINCT i.vinted_id) n" + src, args)["n"]
    return {"items": rows, "total": total}


@app.get("/api/items/{iid}")
def item_detail(iid: int):
    it = db.one("SELECT i.*, f.name AS filter_name FROM items i JOIN filters f ON f.id=i.filter_id WHERE i.id=?", (iid,))
    if not it:
        raise HTTPException(404)
    comps = analyzer.item_comparables(it)
    return {
        "item": it,
        "comparables": comps,
        "comparables_stats": analyzer.describe([c["price"] for c in comps]),
        "price_history": db.query("SELECT price, ts FROM price_history WHERE vinted_id=? ORDER BY ts", (it["vinted_id"],)),
        "seller_items": db.query("SELECT id, title, price, first_seen FROM items WHERE seller_id=? AND id<>? "
                                 "ORDER BY first_seen DESC LIMIT 20", (it["seller_id"], iid)) if it["seller_id"] else [],
    }


class ItemFlags(BaseModel):
    starred: Optional[bool] = None
    hidden: Optional[bool] = None


@app.post("/api/items/{iid}")
def item_flags(iid: int, fl: ItemFlags):
    if fl.starred is not None:
        db.execute("UPDATE items SET starred=? WHERE vinted_id=(SELECT vinted_id FROM items WHERE id=?)", (int(fl.starred), iid))
    if fl.hidden is not None:
        db.execute("UPDATE items SET hidden=? WHERE vinted_id=(SELECT vinted_id FROM items WHERE id=?)", (int(fl.hidden), iid))
    return {"ok": True}


# ---------------- analytics ----------------

@app.get("/api/analytics/{fid}")
def analytics(fid: int, days: int = 14):
    return analyzer.filter_analytics(fid, days)


class ProbeIn(BaseModel):
    url: str = ""
    filter: Optional[FilterIn] = None
    pages: int = 2


@app.post("/api/probe")
async def probe(p: ProbeIn):
    """One-off market research: fetch a few pages, return price stats without saving."""
    f = p.filter.model_dump() if p.filter else {}
    note = None
    if p.url:
        parsed = await resolve_url(p.url)
        note = parsed.pop("note", None)
        parsed.pop("name_hint", None)
        f.update({k: v for k, v in parsed.items() if v not in (None, "")})
    if not has_search(f):
        raise HTTPException(400, note or "В ссылке нет параметров поиска")
    f.setdefault("domain", DEFAULT_DOMAIN)
    f["id"] = "probe"
    client = get_client(f["domain"])
    items = []
    try:
        for page in range(1, max(1, min(p.pages, 5)) + 1):
            batch = await client.search(f, page=page)
            items += batch
            if len(batch) < 96:
                break
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Vinted: {e}")
    prices = [i["price"] for i in items if i["price"]]
    by_brand = {}
    for i in items:
        by_brand.setdefault(i["brand"] or "—", []).append(i["price"])
    brands = sorted(({"key": k, **analyzer.describe(v)} for k, v in by_brand.items()), key=lambda x: -x["n"])
    brand_median = {b["key"]: b["median"] for b in brands if b["n"] >= 5}
    overall = analyzer.describe(prices)
    for i in items:
        ref = brand_median.get(i["brand"] or "—") or overall.get("median")
        i["ref_price"] = ref
        i["discount"] = round(1 - i["price"] / ref, 3) if ref and i["price"] else None
    items.sort(key=lambda i: -(i["discount"] or -9))
    return {"params": f, "note": note, "stats": overall, "brands": brands[:30], "items": items[:60]}


# ---------------- settings ----------------

SETTING_KEYS = ["tg_token", "tg_chat_id", "tg_min_score"]


@app.get("/api/settings")
def get_settings():
    return {k: db.get_setting(k) for k in SETTING_KEYS}


@app.post("/api/settings")
def save_settings(s: dict):
    for k in SETTING_KEYS:
        if k in s:
            db.set_setting(k, str(s[k] or ""))
    return {"ok": True}


@app.post("/api/settings/test-telegram")
async def test_tg():
    ok = await notify.send_text("✅ Vinted Checker: тестовое сообщение")
    return {"ok": ok}


@app.get("/api/status")
def status():
    from .vinted import _clients
    modes = {k: getattr(c, "last_mode", None) for k, c in _clients.items() if getattr(c, "last_mode", None)}
    return {**scanner.status, "running": sorted(scanner._running), "demo": os.environ.get("VC_DEMO") == "1",
            "transport": modes,
            "items": db.one("SELECT COUNT(*) n FROM items")["n"],
            "deals_24h": db.one("SELECT COUNT(*) n FROM items WHERE is_deal=1 AND first_seen>=?", (db.now() - 86400,))["n"]}
