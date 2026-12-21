"""
Query parsing, relevance matching, the generic record shape, and a cost-ladder HTTP fetcher:
direct -> Apify datacenter proxy (included in the plan) -> residential proxy (paid per GB,
only for blocked sources and capped by a byte budget).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from curl_cffi.requests import AsyncSession

HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
}
BLOCK_URL_MARKERS = ("captcha", "account-verification", "web-risk", "challenge")
BLOCK_BODY_MARKERS = ("Checking your browser", "captcha-delivery", "cf-challenge", "Attention Required")
TIERS = ("direct", "datacenter", "residential")


def norm(val: Any) -> str:
    """Lowercase, accent-free, alphanumeric tokens separated by single spaces."""
    s = unicodedata.normalize("NFKD", str(val or "")).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def slug(val: Any) -> str:
    return norm(val).replace(" ", "-")


def to_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    digits = re.sub(r"[^\d]", "", str(val))
    return int(digits) if digits else None


@dataclass
class Query:
    text: str
    terms: list[str]
    min_year: int | None = None
    max_year: int | None = None
    vehicle_type: str = "auto"  # auto | carro | moto
    min_price: int | None = None
    max_price: int | None = None

    @classmethod
    def parse(
        cls,
        text: str,
        vehicle_type: str = "auto",
        min_year: int | None = None,
        max_year: int | None = None,
        min_price: int | None = None,
        max_price: int | None = None,
    ) -> "Query":
        t = norm(text)
        # "2015-2020" / "2015 a 2020" ranges and single years are filters, not search words
        m = re.search(r"\b(19[5-9]\d|20[0-3]\d)\s+(?:a\s+)?(19[5-9]\d|20[0-3]\d)\b", t)
        if m:
            min_year = min_year or int(m.group(1))
            max_year = max_year or int(m.group(2))
            t = t.replace(m.group(0), " ")
        years = re.findall(r"\b(19[5-9]\d|20[0-3]\d)\b", t)
        if len(years) == 1 and min_year is None and max_year is None:
            min_year = max_year = int(years[0])
        terms = [w for w in t.split() if not re.fullmatch(r"19[5-9]\d|20[0-3]\d", w)]
        return cls(
            text=" ".join(terms), terms=terms, min_year=min_year, max_year=max_year,
            vehicle_type=vehicle_type, min_price=min_price, max_price=max_price,
        )


def matches_terms(q: Query, *texts: Any) -> bool:
    """Every search word must appear as a whole word ("mazda 3" must not match "mazda 323"),
    or the words glued together must appear ("mazda3")."""
    hay = norm(" ".join(str(t) for t in texts if t))
    words = set(hay.split())
    if all(w in words for w in q.terms):
        return True
    return bool(q.terms) and "".join(q.terms) in hay.replace(" ", "")


def make_record(
    *,
    source: str,
    source_name: str,
    url: str,
    title: str,
    external_id: Any = None,
    brand: Any = None,
    model: Any = None,
    version: Any = None,
    year: Any = None,
    price: Any = None,
    mileage_km: Any = None,
    condition: str | None = None,
    vehicle_type: str | None = None,
    transmission: Any = None,
    fuel_type: Any = None,
    engine: Any = None,
    color: Any = None,
    city: Any = None,
    department: Any = None,
    seller: Any = None,
    images: list[str] | None = None,
    published_at: Any = None,
    price_is_approximate: bool = False,
) -> dict[str, Any]:
    clean = lambda v: " ".join(str(v).split()) if v not in (None, "") else None  # noqa: E731
    km = to_int(mileage_km)
    yr = to_int(year)
    imgs = [u for u in (images or []) if u and u.startswith("http")]
    ext = clean(external_id) or hashlib.md5(url.encode()).hexdigest()[:12]
    if condition is None and km is not None:
        condition = "nuevo" if km == 0 else "usado"
    return {
        "id": f"{source}_{ext}",
        "source": source,
        "source_name": source_name,
        "url": url,
        "title": clean(title),
        "brand": clean(brand),
        "model": clean(model),
        "version": clean(version),
        "year": yr if yr and 1950 <= yr <= 2030 else None,
        "price": to_int(price) or None,
        "currency": "COP",
        "price_is_approximate": price_is_approximate,
        "mileage_km": km,
        "condition": condition,
        "vehicle_type": vehicle_type,
        "transmission": clean(transmission),
        "fuel_type": clean(fuel_type),
        "engine": clean(engine),
        "color": clean(color),
        "city": clean(city),
        "department": clean(department),
        "seller": clean(seller),
        "image": imgs[0] if imgs else None,
        "images": imgs[:10],
        "published_at": clean(published_at),
        "scraped_at": datetime.now(timezone.utc).isoformat(),
    }


def is_blocked(status: int, url: str, body: str) -> bool:
    if status in (403, 429, 503):
        return True
    u = url.lower()
    if any(m in u for m in BLOCK_URL_MARKERS):
        return True
    return any(m in body[:5000] for m in BLOCK_BODY_MARKERS)


@dataclass
class Fetcher:
    """Tries each tier in cost order and remembers, per source, the cheapest tier that worked."""

    proxy_url: Callable[[str, str], Awaitable[str | None]]  # (tier, session_key) -> proxy url or None
    residential_budget_bytes: int = 0
    residential_bytes: int = 0
    stats: dict[str, dict[str, int]] = field(default_factory=dict)
    _tier_for: dict[str, int] = field(default_factory=dict)
    _rotation: dict[str, int] = field(default_factory=dict)
    _sessions: dict[tuple[str, str, str, int, bool], AsyncSession] = field(default_factory=dict)

    def rotate(self, source: str) -> None:
        """Next requests of this source use a new proxy IP (for soft blocks served as empty pages)."""
        self._rotation[source] = self._rotation.get(source, 0) + 1

    async def _session(self, tier: str, source: str, impersonate: str, verify: bool) -> AsyncSession | None:
        rot = self._rotation.get(source, 0)
        key = (tier, source, impersonate, rot, verify)
        if key not in self._sessions:
            proxy = None
            if tier != "direct":
                proxy = await self.proxy_url(tier, f"{source}_{rot}")
                if not proxy:
                    return None
            self._sessions[key] = AsyncSession(
                impersonate=impersonate, headers=HEADERS, timeout=30, proxy=proxy, max_clients=6, verify=verify
            )
        return self._sessions[key]

    async def fetch(
        self,
        source: str,
        url: str,
        *,
        method: str = "GET",
        json_body: Any = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
        impersonate: str = "chrome",
        verify: bool = True,
    ):
        """Return the first unblocked response, or None if every allowed tier is blocked or failing."""
        st = self.stats.setdefault(source, {"requests": 0, "blocked": 0, "bytes": 0, "residential_bytes": 0})
        start = self._tier_for.get(source, 0)
        for i in range(start, len(TIERS)):
            tier = TIERS[i]
            if tier == "residential" and self.residential_bytes >= self.residential_budget_bytes:
                break
            session = await self._session(tier, source, impersonate, verify)
            if session is None:
                continue
            try:
                if method == "POST":
                    resp = await session.post(url, json=json_body, data=data, headers=headers)
                else:
                    resp = await session.get(url, headers=headers)
            except Exception:
                continue
            size = len(resp.content or b"")
            st["requests"] += 1
            st["bytes"] += size
            if tier == "residential":
                self.residential_bytes += size
                st["residential_bytes"] += size
            if is_blocked(resp.status_code, str(resp.url), resp.text if size < 2_000_000 else ""):
                st["blocked"] += 1
                continue
            if resp.status_code >= 400:
                return None
            self._tier_for[source] = i
            st["tier"] = tier
            return resp
        return None

    async def close(self) -> None:
        for s in self._sessions.values():
            try:
                await s.close()
            except Exception:
                pass
