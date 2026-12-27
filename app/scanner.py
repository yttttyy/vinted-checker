"""Background loop: runs every enabled filter on its own interval, stores and scores items."""
import asyncio
import logging
import random
import time

from . import analyzer, db, notify
from .vinted import DEFAULT_DOMAIN, VintedError, get_client

log = logging.getLogger("scanner")

ITEM_COLS = ["title", "brand", "size", "status", "price", "total", "currency", "url", "photo",
             "seller", "seller_id", "favourites", "views", "created_ts"]
EVAL_COLS = ["ref_price", "ref_n", "ref_level", "cost", "expected_sale", "profit", "roi",
             "discount", "score", "is_deal"]

# The relevance order changes slowly, so it is read deeper but less often.
REL_PAGES = 3
REL_FIRST_PAGES = 10  # the first time take everything Vinted gives (960 listings)
REL_INTERVAL = 600

_running: set[int] = set()
_tasks: set[asyncio.Task] = set()


def spawn(coro) -> None:
    """Background task; asyncio itself keeps only a weak reference, so hold one."""
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


status = {"started": None, "loop_errors": 0}


async def fetch(client, f: dict, force: bool) -> list[dict]:
    mode = f.get("sort_mode") or "new"
    found = {}
    if mode != "relevance":
        for it in await client.search({**f, "order": "newest_first"}):
            found.setdefault(it["vinted_id"], it)
    if mode != "new" and (force or not f.get("last_rel") or db.now() - f["last_rel"] >= REL_INTERVAL):
        for page in range(1, (REL_PAGES if f.get("last_rel") else REL_FIRST_PAGES) + 1):
            try:
                batch = await client.search({**f, "order": "relevance"}, page=page)
            except VintedError as e:
                if page == 1:
                    raise
                log.warning("filter %s: stopped at page %s: %s", f["id"], page, e)
                return list(found.values())  # keep what we have, go deep again next time
            for it in batch:
                found.setdefault(it["vinted_id"], it)
            if len(batch) < 90:  # last page (a full one may lack a row or two)
                break
        db.execute("UPDATE filters SET last_rel=? WHERE id=?", (db.now(), f["id"]))
    return list(found.values())


async def scan_filter(f: dict, force: bool = False) -> dict:
    if f["id"] in _running:
        return {"skipped": True}
    _running.add(f["id"])
    t0 = time.time()
    fetched = new = deals = 0
    err = None
    try:
        client = get_client(f.get("domain") or DEFAULT_DOMAIN)
        items = await fetch(client, f, force)
        fetched = len(items)
        items = [i for i in items if i.get("price") and
                 analyzer.passes_words(i["title"], f.get("include_words"), f.get("exclude_words"))]
        now = db.now()
        existing = {r["vinted_id"]: r for r in db.query(
            "SELECT vinted_id, price FROM items WHERE filter_id=? AND vinted_id IN (%s)"
            % ",".join("?" * len(items)), (f["id"], *[i["vinted_id"] for i in items]))} if items else {}

        # 1) store raw items first so the market includes them
        for it in items:
            old = existing.get(it["vinted_id"])
            if old is None:
                new += 1
                db.execute(
                    "INSERT INTO items(filter_id, vinted_id, %s, first_seen, last_seen) VALUES(?,?,%s,?,?)"
                    % (",".join(ITEM_COLS), ",".join("?" * len(ITEM_COLS))),
                    (f["id"], it["vinted_id"], *[it[c] for c in ITEM_COLS], now, now))
                db.execute("INSERT INTO price_history VALUES(?,?,?)", (it["vinted_id"], it["price"], now))
            else:
                db.execute("UPDATE items SET price=?, total=?, favourites=?, views=?, last_seen=?, state='active' "
                           "WHERE filter_id=? AND vinted_id=?",
                           (it["price"], it["total"], it["favourites"], it["views"], now, f["id"], it["vinted_id"]))
                if old["price"] != it["price"]:
                    db.execute("INSERT INTO price_history VALUES(?,?,?)", (it["vinted_id"], it["price"], now))

        # 2) re-score recent items against the updated market
        market = analyzer.Market(f)
        recent = db.query("SELECT * FROM items WHERE filter_id=? AND first_seen>=?",
                          (f["id"], now - 48 * 3600))
        to_notify = []
        for row in recent:
            ev = analyzer.evaluate(row, market)
            db.execute("UPDATE items SET %s WHERE id=?" % ",".join(f"{c}=?" for c in EVAL_COLS),
                       (*[ev[c] for c in EVAL_COLS], row["id"]))
            if ev["is_deal"]:
                deals += 1
                if not row["notified"] and f.get("notify") and row["first_seen"] >= now - 3600:
                    to_notify.append({**row, **ev})
        for it in to_notify:
            if await notify.send_deal(f, it):
                db.execute("UPDATE items SET notified=1 WHERE id=?", (it["id"],))
    except Exception as e:  # noqa: BLE001 — surface any error in the UI
        err = str(e) or e.__class__.__name__
        log.warning("filter %s failed: %s", f["id"], err)
    finally:
        _running.discard(f["id"])
    dur = round(time.time() - t0, 2)
    db.execute("UPDATE filters SET last_run=?, last_error=?, last_count=? WHERE id=?",
               (db.now(), err, fetched, f["id"]))
    db.execute("INSERT INTO scan_log(filter_id, ts, fetched, new, deals, error, duration) VALUES(?,?,?,?,?,?,?)",
               (f["id"], db.now(), fetched, new, deals, err, dur))
    return {"fetched": fetched, "new": new, "deals": deals, "error": err, "duration": dur}


async def check_starred():
    """Every ~10 min, check whether starred items got sold/reserved (best effort)."""
    rows = db.query("SELECT i.id, i.vinted_id, f.domain FROM items i JOIN filters f ON f.id=i.filter_id "
                    "WHERE i.starred=1 AND i.state<>'sold'")
    for r in rows:
        st = await get_client(r["domain"]).item_state(r["vinted_id"])
        if st:
            db.execute("UPDATE items SET state=? WHERE id=?", (st, r["id"]))


async def loop():
    status["started"] = time.time()
    last_starred = 0.0
    while True:
        try:
            now = db.now()
            for f in db.query("SELECT * FROM filters WHERE enabled=1"):
                interval = max(30, int(f["interval_sec"] or 120))
                if f["sort_mode"] == "relevance":
                    interval = max(interval, REL_INTERVAL)
                if not f["last_run"] or now - f["last_run"] >= interval + random.uniform(0, 10):
                    spawn(scan_filter(f))
            if now - last_starred > 600:
                last_starred = now
                spawn(check_starred())
            # retention: drop non-starred items older than 60 days
            if random.random() < 0.01:
                db.execute("DELETE FROM items WHERE starred=0 AND last_seen<?", (now - 60 * 86400,))
                db.execute("DELETE FROM scan_log WHERE ts<?", (now - 7 * 86400,))
        except Exception as e:  # noqa: BLE001
            status["loop_errors"] += 1
            log.exception("scheduler loop: %s", e)
        await asyncio.sleep(5)
