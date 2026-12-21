"""
Apify Actor: on-demand vehicle search in Colombia. Takes a free-text vehicle ("mazda 3 2018",
"toyota hilux 2015-2020", "yamaha nmax") and returns up to maxItems listings from marketplaces
(searched live) and dealer / fleet-seller inventories (cached and filtered locally).

Cost controls, cheapest first:
  1. Result cache: repeating a search within cacheHours makes no requests.
  2. Shared inventory cache: each dealer inventory is downloaded at most once per inventoryCacheHours
     for all searches.
  3. Marketplace pagination stops as soon as enough matching listings are collected.
  4. Proxy ladder per source: direct -> Apify datacenter (included in the plan) -> residential,
     and residential only for blocked sources, capped by maxResidentialMB.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

from apify import Actor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from buscador.core import Fetcher, Query, matches_terms, norm  # noqa: E402
from buscador.registry import IMPORT_ERRORS, SEARCH_NAMES, inventory_loaders, inventory_source, search_source  # noqa: E402

RESULT_CACHE = "vehicle-search-cache"
INVENTORY_CACHE = "vehicle-inventory-cache"
MAX_ROUNDS = 6


def build_filter(q: Query, inp: dict[str, Any]):
    cond = inp.get("condition") or "all"
    cities = [norm(c) for c in inp.get("cities") or [] if norm(c)]
    max_km = inp.get("maxMileageKm")

    def ok(r: dict[str, Any]) -> bool:
        if not matches_terms(q, r.get("title"), r.get("brand"), r.get("model"), r.get("version")):
            return False
        if q.vehicle_type in ("carro", "moto") and r.get("vehicle_type") not in (None, q.vehicle_type):
            return False
        if cond != "all" and r.get("condition") not in (None, cond):
            return False
        year, price, km = r.get("year"), r.get("price"), r.get("mileage_km")
        if q.min_year and (year is None or year < q.min_year):
            return False
        if q.max_year and (year is None or year > q.max_year):
            return False
        if q.min_price and (price is None or price < q.min_price):
            return False
        if q.max_price and (price is None or price > q.max_price):
            return False
        if max_km is not None and km is not None and km > max_km:
            return False
        if cities and not any(c in norm(f"{r.get('city')} {r.get('department')}") for c in cities):
            return False
        return True

    return ok


def dedupe_key(r: dict[str, Any]) -> tuple | str:
    # The same car is often published on several portals: same year, price and mileage
    if r.get("year") and r.get("price") and r.get("mileage_km"):
        brand = (norm(r.get("brand") or r.get("title")).split() or [""])[0]
        return (brand, r["year"], r["price"], r["mileage_km"])
    return r["url"]


SORTS = {
    "price_asc": (lambda r: (r.get("price") is None, r.get("price") or 0), False),
    "price_desc": (lambda r: r.get("price") or 0, True),
    "year_desc": (lambda r: r.get("year") or 0, True),
    "mileage_asc": (lambda r: (r.get("mileage_km") is None, r.get("mileage_km") or 0), False),
}


async def main() -> None:
    async with Actor:
        inp: dict[str, Any] = await Actor.get_input() or {}
        text = str(inp.get("query") or "").strip()
        if not text:
            await Actor.fail(status_message="Escribe el vehículo a buscar en 'query' (ej: \"mazda 3 2018\").")
            return

        q = Query.parse(
            text, inp.get("vehicleType") or "auto", inp.get("minYear"), inp.get("maxYear"),
            inp.get("minPrice"), inp.get("maxPrice"),
        )
        max_items = max(1, int(inp.get("maxItems") or 50))
        loaders = inventory_loaders()
        for mod, err in IMPORT_ERRORS.items():
            Actor.log.warning(f"Módulo de fuentes {mod} omitido: {err}")
        known = list(SEARCH_NAMES) + list(loaders)
        sources = [s for s in (inp.get("sources") or known) if s in known]
        Actor.log.info(f"Búsqueda: {q.terms} años={q.min_year}-{q.max_year} tipo={q.vehicle_type} fuentes={len(sources)} máx={max_items}")

        # 1. Result cache
        cache_hours = float(inp.get("cacheHours", 6))
        cache_key = "q_" + hashlib.sha1(json.dumps(
            {k: inp.get(k) for k in sorted(inp) if k != "proxyConfiguration"}, sort_keys=True, default=str
        ).encode()).hexdigest()[:24]
        result_cache = await Actor.open_key_value_store(name=RESULT_CACHE) if cache_hours > 0 else None
        if result_cache:
            hit = await result_cache.get_value(cache_key)
            if hit and time.time() - hit.get("ts", 0) < cache_hours * 3600:
                await Actor.push_data(hit["items"])
                await Actor.set_value("SUMMARY", {**hit.get("summary", {}), "from_cache": True})
                await Actor.set_status_message(f"{len(hit['items'])} vehículos (desde caché, sin consultar portales)", is_terminal=True)
                return

        # 2. Shared inventory cache
        inv_hours = float(inp.get("inventoryCacheHours", 12))
        inv_store = await Actor.open_key_value_store(name=INVENTORY_CACHE)
        inv_status: dict[str, str] = {}

        async def get_cached(slug: str) -> list | None:
            hit = await inv_store.get_value(slug) if inv_hours > 0 else None
            if hit and time.time() - hit.get("ts", 0) < inv_hours * 3600:
                inv_status[slug] = "cache"
                return hit["records"]
            inv_status[slug] = "descargado"
            return None

        async def save(slug: str, records: list) -> None:
            await inv_store.set_value(slug, {"ts": time.time(), "records": records})

        # 3. Proxy ladder
        allow_res = bool(inp.get("residentialFallback", True))
        res_budget = int(float(inp.get("maxResidentialMB", 3)) * 1024 * 1024) if allow_res else 0
        configs: dict[str, Any] = {}

        async def proxy_url(tier: str, session_key: str) -> str | None:
            try:
                if tier not in configs:
                    configs[tier] = await Actor.create_proxy_configuration(
                        groups=["RESIDENTIAL"] if tier == "residential" else None,
                        country_code="CO" if tier == "residential" else None,
                    )
                cfg = configs[tier]
                return await cfg.new_url(session_id=session_key) if cfg else None
            except Exception as e:
                Actor.log.warning(f"Proxy {tier} no disponible: {e}")
                configs[tier] = None
                return None

        fetcher = Fetcher(proxy_url=proxy_url, residential_budget_bytes=res_budget)
        match = build_filter(q, inp)
        gens = {
            s: (inventory_source(s, loaders[s][1], get_cached, save) if s in loaders else search_source(s))(fetcher, q)
            for s in sources
        }
        found: dict[str, list[dict[str, Any]]] = {s: [] for s in sources}
        done: set[str] = set()
        seen: set[Any] = set()
        errors: dict[str, str] = {}
        timeout = int(inp.get("sourceTimeoutSecs") or 120)

        async def pull(s: str, quota: int) -> None:
            while s not in done and len(found[s]) < quota:
                try:
                    page = await asyncio.wait_for(anext(gens[s]), timeout=timeout)
                except StopAsyncIteration:
                    done.add(s)
                    return
                except Exception as e:
                    errors[s] = "timeout" if isinstance(e, asyncio.TimeoutError) else f"{type(e).__name__}: {e}"[:300]
                    Actor.log.warning(f"{s}: {errors[s]}")
                    done.add(s)
                    return
                for r in page:
                    k = dedupe_key(r)
                    if match(r) and k not in seen:
                        seen.add(k)
                        found[s].append(r)

        # 4. Fair quota per source, then rounds that let sources with more results fill the gap
        await Actor.set_status_message(f"Buscando \"{text}\" en {len(sources)} fuentes...")
        await asyncio.gather(*(pull(s, math.ceil(max_items * 1.2 / len(sources))) for s in sources))
        for _ in range(MAX_ROUNDS):
            missing = max_items - sum(len(v) for v in found.values())
            open_sources = [s for s in sources if s not in done]
            if missing <= 0 or not open_sources:
                break
            extra = math.ceil(missing / len(open_sources))
            await asyncio.gather(*(pull(s, len(found[s]) + extra) for s in open_sources))
        await fetcher.close()

        # 5. Mix sources round-robin (no single source dominates), then optional sort
        results: list[dict[str, Any]] = []
        for i in range(max(map(len, found.values()), default=0)):
            results.extend(found[s][i] for s in sources if i < len(found[s]))
        sort = SORTS.get(inp.get("sortBy") or "")
        if sort:
            results.sort(key=sort[0], reverse=sort[1])
        results = results[:max_items]
        await Actor.push_data(results)

        by_source = {s: n for s in sources if (n := sum(1 for r in results if r["source"] == s))}
        summary = {
            "query": text,
            "parsed": {"terms": q.terms, "min_year": q.min_year, "max_year": q.max_year},
            "total": len(results),
            "by_source": by_source,
            "inventories": inv_status,
            "http": fetcher.stats,
            "residential_mb": round(fetcher.residential_bytes / 1024 / 1024, 3),
            "errors": errors,
        }
        await Actor.set_value("SUMMARY", summary)
        if result_cache:
            await result_cache.set_value(cache_key, {"ts": time.time(), "items": results, "summary": summary})

        per = ", ".join(f"{s} {n}" for s, n in by_source.items())
        msg = f"{len(results)} vehículos ({per}); proxy residencial {summary['residential_mb']} MB"
        Actor.log.info(msg)
        await Actor.set_status_message(msg, is_terminal=True)
