"""All sources the Actor can query: marketplaces with a search box, plus dealer inventories."""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any, AsyncIterator, Awaitable, Callable

from . import inventarios
from .core import Fetcher, Query
from .sources import SOURCES as SEARCH_SOURCES

SEARCH_NAMES = {"carroya": "Carroya", "vendetunave": "Vendetunave", "autocosmos": "Autocosmos"}

Loader = Callable[[Fetcher], Awaitable[list[dict[str, Any]]]]


IMPORT_ERRORS: dict[str, str] = {}


def inventory_loaders() -> dict[str, tuple[str, Loader]]:
    loaders: dict[str, tuple[str, Loader]] = {}
    for mod in pkgutil.iter_modules(inventarios.__path__):
        if mod.name.startswith("_"):
            continue
        try:
            loaders.update(getattr(importlib.import_module(f"{inventarios.__name__}.{mod.name}"), "LOADERS", {}))
        except Exception as e:  # one broken source module must not take the whole search down
            IMPORT_ERRORS[mod.name] = f"{type(e).__name__}: {e}"[:300]
    return loaders


def all_sources() -> dict[str, str]:
    """slug -> display name, marketplaces first."""
    return {**SEARCH_NAMES, **{slug: name for slug, (name, _) in inventory_loaders().items()}}


def inventory_source(
    slug: str, loader: Loader, get_cached: Callable[[str], Awaitable[list | None]], save: Callable[[str, list], Awaitable[None]]
) -> Callable[[Fetcher, Query], AsyncIterator[list[dict[str, Any]]]]:
    """Adapt an inventory loader to the page-by-page source interface, going through the shared cache."""

    async def gen(f: Fetcher, q: Query) -> AsyncIterator[list[dict[str, Any]]]:
        records = await get_cached(slug)
        if records is None:
            records = await loader(f)
            if records:
                await save(slug, records)
        if q.vehicle_type in ("carro", "moto"):
            records = [r for r in records if r.get("vehicle_type") in (None, q.vehicle_type)]
        yield records

    return gen


def search_source(slug: str) -> Callable[[Fetcher, Query], AsyncIterator[list[dict[str, Any]]]]:
    return SEARCH_SOURCES[slug]
