"""
Inventory sources: dealers and fleet sellers without a search box. Each loader downloads the
source's whole current inventory (no filters) and returns normalized records; the Actor caches
it in a shared key-value store and filters locally, so most searches download nothing.

Contract for every module in this package:
    LOADERS: dict[str, tuple[str, Callable[[Fetcher], Awaitable[list[dict]]]]]
        slug -> (display name, async loader)
"""
