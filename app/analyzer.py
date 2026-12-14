"""Price analysis: market reference price, resale profit and deal score.

The "market" of an item is every listing collected by the same filter over the last
`window_days` days. Within it we look for the closest comparable group:
  1) same brand + same condition,  2) same brand,  3) whole filter,
and take the first group that has at least `min_samples` listings. The reference
price is the median after removing outliers (Tukey fences, 1.5 * IQR).

Economics of a flip on Vinted:
  buy cost      = price + buyer protection fee (0.70 + 5%, or exact from API) + shipping
  expected sale = reference * (1 - resale_discount)   (sell a bit under market to sell fast)
  profit        = expected sale - buy cost           (sellers pay no commission on Vinted)
"""
import re
import statistics
from collections import defaultdict

from . import db

LEVEL_WEIGHT = {"brand+status": 1.0, "brand": 0.85, "filter": 0.7, "none": 0.0}


def quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def trimmed(prices: list[float]) -> list[float]:
    s = sorted(p for p in prices if p and p > 0)
    if len(s) < 4:
        return s
    q1, q3 = quantile(s, 0.25), quantile(s, 0.75)
    iqr = q3 - q1
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    return [p for p in s if lo <= p <= hi]


def describe(prices: list[float]) -> dict:
    s = sorted(p for p in prices if p and p > 0)
    t = trimmed(s)
    if not s:
        return {"n": 0}
    return {
        "n": len(s),
        "n_clean": len(t),
        "min": s[0],
        "max": s[-1],
        "mean": round(statistics.fmean(t or s), 2),
        "median": round(statistics.median(t or s), 2),
        "q1": round(quantile(t or s, 0.25), 2),
        "q3": round(quantile(t or s, 0.75), 2),
    }


class Market:
    """Price groups of one filter, built once per scan."""

    def __init__(self, filter_row: dict):
        self.f = filter_row
        since = db.now() - float(filter_row.get("window_days") or 14) * 86400
        rows = db.query(
            "SELECT vinted_id, brand, status, price FROM items WHERE filter_id=? AND last_seen>=? AND price>0",
            (filter_row["id"], since),
        )
        self.by_bs = defaultdict(list)
        self.by_b = defaultdict(list)
        self.all = []
        for r in rows:
            b = (r["brand"] or "").lower()
            self.by_bs[(b, r["status"] or "")].append(r["price"])
            self.by_b[b].append(r["price"])
            self.all.append(r["price"])
        self._cache = {}

    def reference(self, brand: str, status: str) -> tuple[float | None, int, str]:
        key = ((brand or "").lower(), status or "")
        if key in self._cache:
            return self._cache[key]
        need = int(self.f.get("min_samples") or 10)
        res = (None, 0, "none")
        candidates = []
        if key[0]:
            candidates.append(("brand+status", self.by_bs.get(key, [])))
            candidates.append(("brand", self.by_b.get(key[0], [])))
        candidates.append(("filter", self.all))
        for level, prices in candidates:
            t = trimmed(prices)
            if len(t) >= need:
                res = (round(statistics.median(t), 2), len(t), level)
                break
        self._cache[key] = res
        return res


def buy_cost(price: float, total: float | None, shipping: float) -> float:
    if total and total > price:
        fee = total - price
    else:
        fee = 0.70 + 0.05 * price
    return round(price + fee + (shipping or 0), 2)


def evaluate(item: dict, market: Market) -> dict:
    f = market.f
    ref, n, level = market.reference(item.get("brand"), item.get("status"))
    price = item.get("price") or 0
    out = {"ref_price": ref, "ref_n": n, "ref_level": level, "cost": None, "expected_sale": None,
           "profit": None, "roi": None, "discount": None, "score": 0.0, "is_deal": 0}
    if not ref or not price:
        return out
    cost = buy_cost(price, item.get("total"), float(f.get("shipping_cost") or 0))
    expected = round(ref * (1 - float(f.get("resale_discount") or 0)), 2)
    profit = round(expected - cost, 2)
    roi = round(profit / cost, 3) if cost else 0
    discount = round(1 - price / ref, 3)

    need = int(f.get("min_samples") or 10)
    confidence = min(1.0, n / (2 * need)) * LEVEL_WEIGHT[level]
    roi_part = max(0.0, min(roi, 1.5)) / 1.5
    disc_part = max(0.0, min(discount, 0.7)) / 0.7
    fav_bonus = min(item.get("favourites") or 0, 10) * 0.5
    score = (60 * roi_part + 40 * disc_part) * (0.5 + 0.5 * confidence) + fav_bonus
    score = round(max(0.0, min(100.0, score)), 1)

    is_deal = int(profit >= float(f.get("min_profit") or 0) and discount >= float(f.get("min_discount") or 0))
    out.update(cost=cost, expected_sale=expected, profit=profit, roi=roi, discount=discount,
               score=score, is_deal=is_deal)
    return out


def _word_matchers(spec: str):
    """Comma-separated words. Plain word = substring ("разбит" matches "разбитый");
    word in quotes = whole word only ("pro" matches "iPhone 13 Pro", not "protection")."""
    out = []
    for raw in (spec or "").split(","):
        w = raw.strip().lower()
        if len(w) >= 2 and w[0] == w[-1] and w[0] in "\"'«»" or (w[:1] == "«" and w[-1:] == "»"):
            w = w[1:-1].strip()
            if w:
                rx = re.compile(r"(?<!\w)" + re.escape(w) + r"(?!\w)")
                out.append(rx.search)
        elif w:
            out.append(lambda t, w=w: w in t)
    return out


def passes_words(title: str, include: str, exclude: str) -> bool:
    t = (title or "").lower()
    inc = _word_matchers(include)
    if inc and not any(m(t) for m in inc):
        return False
    return not any(m(t) for m in _word_matchers(exclude))


# ---------- analytics for the UI ----------

def filter_analytics(filter_id: int, days: int = 14) -> dict:
    since = db.now() - days * 86400
    rows = db.query(
        "SELECT brand, status, price, first_seen, favourites, is_deal FROM items "
        "WHERE filter_id=? AND last_seen>=? AND price>0", (filter_id, since))
    prices = [r["price"] for r in rows]
    stats = describe(prices)

    # histogram on the cleaned range
    hist = []
    t = trimmed(prices)
    if t:
        lo, hi = t[0], t[-1]
        bins = 20
        width = (hi - lo) / bins or 1
        counts = [0] * bins
        for p in t:
            counts[min(bins - 1, int((p - lo) / width))] += 1
        hist = [{"from": round(lo + i * width, 2), "to": round(lo + (i + 1) * width, 2), "count": c}
                for i, c in enumerate(counts)]

    def group(key):
        g = defaultdict(list)
        for r in rows:
            g[r[key] or "—"].append(r["price"])
        out = []
        for k, ps in g.items():
            d = describe(ps)
            out.append({"key": k, "n": d["n"], "median": d["median"], "q1": d["q1"], "q3": d["q3"],
                        "deals": sum(1 for r in rows if (r[key] or "—") == k and r["is_deal"])})
        out.sort(key=lambda x: -x["n"])
        return out

    # new listings per hour (supply flow), last 48 h
    flow = defaultdict(int)
    now = db.now()
    for r in rows:
        h = int((now - r["first_seen"]) // 3600)
        if h < 48:
            flow[h] += 1
    flow_list = [{"hours_ago": h, "count": flow.get(h, 0)} for h in range(47, -1, -1)]

    scans = db.query("SELECT ts, fetched, new, deals, error, duration FROM scan_log WHERE filter_id=? "
                     "ORDER BY id DESC LIMIT 20", (filter_id,))
    return {"stats": stats, "histogram": hist, "brands": group("brand")[:25],
            "statuses": group("status"), "flow": flow_list, "scans": scans,
            "deals": sum(r["is_deal"] for r in rows)}


def item_comparables(item: dict, limit: int = 40) -> list[dict]:
    return db.query(
        "SELECT vinted_id, title, brand, status, size, price, url, photo, first_seen FROM items "
        "WHERE filter_id=? AND lower(brand)=lower(?) AND vinted_id<>? AND price>0 "
        "ORDER BY (status=?) DESC, first_seen DESC LIMIT ?",
        (item["filter_id"], item.get("brand") or "", item["vinted_id"], item.get("status") or "", limit))
