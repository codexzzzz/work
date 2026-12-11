import bisect
import logging
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class FloorEngine:
    def __init__(self):
        self._orderbooks: Dict[Tuple[str, str], List[Tuple[float, str]]] = {}
        self._active_listings: Dict[Tuple[str, str], Tuple[str, float]] = {}

    def on_listing(self, market: str, slug: str, gift_ref: str, price_ton: float):
        if price_ton <= 0:
            return
        self.on_delisting(market, gift_ref)

        key = (market, slug)
        book = self._orderbooks.setdefault(key, [])
        bisect.insort(book, (price_ton, gift_ref))
        if len(book) > 50:
            del book[50:]
        self._active_listings[(market, gift_ref)] = (slug, price_ton)

    def on_delisting(self, market: str, gift_ref: str):
        existing = self._active_listings.pop((market, gift_ref), None)
        if not existing:
            return
        slug, old_price = existing
        book = self._orderbooks.get((market, slug))
        if book:
            try:
                book.remove((old_price, gift_ref))
            except ValueError:
                pass

    def get_floor(self, market: str, slug: str) -> Optional[float]:
        book = self._orderbooks.get((market, slug))
        if not book:
            return None
        return book[0][0]

    def get_all_floors_for_slug(self, slug: str) -> Dict[str, Optional[float]]:
        markets = ["portals", "getgems", "mrkt", "native"]
        return {m: self.get_floor(m, slug) for m in markets}


floor_engine = FloorEngine()
