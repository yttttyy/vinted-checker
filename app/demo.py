"""Fake Vinted client for trying the app without network (VC_DEMO=1)."""
import asyncio
import random
import time

BRANDS = {"Nike": 35, "Adidas": 30, "Carhartt": 45, "Ralph Lauren": 40, "Levi's": 28,
          "The North Face": 60, "Stone Island": 120, "Zara": 15, "Arc'teryx": 140, "Patagonia": 70}
ITEMS = ["Hoodie", "Sweatshirt", "Jacket", "T-shirt", "Jeans", "Fleece", "Cap", "Sneakers", "Parka", "Polo"]
STATUSES = [("Neuf avec étiquette", 1.25), ("Neuf sans étiquette", 1.1), ("Très bon état", 1.0),
            ("Bon état", 0.8), ("Satisfaisant", 0.55)]
SIZES = ["XS", "S", "M", "L", "XL", "XXL"]


class DemoClient:
    def __init__(self, domain="lt"):
        self.base = f"https://www.vinted.{domain}"
        self._next_id = int(time.time() * 10) % 10**9 * 10
        self._seeded = set()

    def _item(self, f):
        brand = random.choice(list(BRANDS))
        kind = random.choice(ITEMS)
        status, mult = random.choice(STATUSES)
        base = BRANDS[brand] * mult * random.lognormvariate(0, 0.25)
        if random.random() < 0.07:  # occasional underpriced listing
            base *= random.uniform(0.25, 0.5)
        price = max(2.0, round(base, 0) - 0.01 if random.random() < 0.5 else round(base, 0))
        if f.get("price_from"):
            price = max(price, float(f["price_from"]))
        if f.get("price_to"):
            price = min(price, float(f["price_to"]))
        self._next_id += random.randint(1, 50)
        vid = self._next_id
        return {
            "vinted_id": vid,
            "title": f"{brand} {kind} {(f.get('search_text') or '').strip()}".strip(),
            "brand": brand, "size": random.choice(SIZES), "status": status,
            "price": price, "total": round(price + 0.70 + 0.05 * price, 2), "currency": "EUR",
            "url": f"{self.base}/items/{vid}",
            "photo": "",
            "seller": f"user{random.randint(100, 9999)}", "seller_id": random.randint(1, 10**7),
            "favourites": random.choice([0, 0, 0, 1, 2, 3, 5, 9]), "views": random.randint(0, 200),
            "created_ts": time.time() - random.randint(0, 3600),
        }

    async def search(self, f, page=1, per_page=96):
        await asyncio.sleep(0.2)
        first = f.get("id") not in self._seeded or f.get("id") == "probe"
        self._seeded.add(f.get("id"))
        n = per_page if first or page > 1 else random.randint(3, 15)
        return [self._item(f) for _ in range(n)]

    async def similar_filter(self, url):
        from .vinted import item_ref, parse_catalog_url
        _, slug = item_ref(url)
        out = parse_catalog_url(self.base + "/catalog")
        out.update(search_text=slug, name_hint=slug, note=f"Демо: ищу похожие по названию «{slug}».")
        return out

    async def item_state(self, vinted_id):
        return random.choice(["active", "active", "reserved", "sold"])

    async def close(self):
        pass
