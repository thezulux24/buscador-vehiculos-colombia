"""Template / reference for inventory loaders. Not registered."""

from __future__ import annotations

from typing import Any

from ..core import Fetcher, make_record

BASE = "https://example.com"


async def load_example(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, 50):  # always cap pagination
        resp = await f.fetch("example", f"{BASE}/wp-json/wc/store/products?per_page=100&page={page}")
        if not resp:
            break
        items = resp.json()
        if not items:
            break
        for it in items:
            out.append(make_record(
                source="example", source_name="Example", url=it["permalink"], title=it["name"],
                external_id=it["id"], brand=None, model=None, year=None, price=None, mileage_km=None,
                vehicle_type="carro", condition="usado", city=None, department=None, images=[],
            ))
        if len(items) < 100:
            break
    return out


LOADERS = {"example": ("Example", load_example)}
