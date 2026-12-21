"""
Search adapters. Each one is an async generator that receives the Fetcher and the Query and
yields one page of normalized records at a time, so the caller can stop pulling as soon as it
has enough matches (no page is downloaded that is not needed).
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from .core import Fetcher, Query, make_record, norm, slug, to_int

# ---------------------------------------------------------------- Carroya (Grupo Aval)

CARROYA_API = "https://carroya-habilitadora-api.avaldigitallabs.com/find-filters"
CARROYA_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Origin": "https://www.carroya.com",
    "Referer": "https://www.carroya.com/",
}
CARROYA_CATS = {"carro": "automoviles-y-camionetas", "moto": "motos"}
CARROYA_MAX_PAGES = 10  # 20 listings per page


async def _carroya(f: Fetcher, seo: list[str], params: dict[str, str]) -> dict[str, Any] | None:
    resp = await f.fetch(
        "carroya", CARROYA_API, method="POST",
        json_body={"seoArray": seo, "params": params, "isReqForRedirect": False}, headers=CARROYA_HEADERS,
    )
    try:
        return resp.json() if resp else None
    except ValueError:
        return None


def _pick(options: list[str], terms: list[str]) -> str | None:
    """Longest option whose words all appear in the search terms ("great wall" over "great")."""
    best, best_len = None, 0
    tset = set(terms)
    for opt in options:
        words = norm(opt).split()
        if words and all(w in tset for w in words) and len(words) > best_len:
            best, best_len = opt, len(words)
    return best


async def carroya(f: Fetcher, q: Query) -> AsyncIterator[list[dict[str, Any]]]:
    cats = [CARROYA_CATS[q.vehicle_type]] if q.vehicle_type in CARROYA_CATS else list(CARROYA_CATS.values())
    seo: list[str] | None = None
    fallback: list[str] | None = None
    for cat in cats:
        base = await _carroya(f, [cat], {"page": "1"})
        if not base:
            continue
        brand = _pick([b["data"] for b in base["results"].get("filter-brand") or []], q.terms)
        if not brand:
            continue
        by_brand = await _carroya(f, [cat, slug(brand)], {"page": "1"})
        lines = [x["data"] for x in (by_brand or {}).get("results", {}).get("filter-line") or []]
        rest = [t for t in q.terms if t not in norm(brand).split()]
        line = _pick(lines, rest) if rest else None
        if line or not rest:
            seo = [cat, slug(brand)] + ([slug(line)] if line else [])
            break
        # Brand exists here but not the model: keep it in case the other category has no better match
        fallback = fallback or [cat, slug(brand)]
    seo = seo or fallback
    if not seo:
        return

    params: dict[str, str] = {}
    if q.min_price or q.max_price:
        params["price"] = f"{q.min_price or 0}-{q.max_price or 99_999_999_999}"
    vtype = "moto" if seo[0] == "motos" else "carro"
    for page in range(1, CARROYA_MAX_PAGES + 1):
        data = await _carroya(f, seo, {**params, "page": str(page)})
        if not data:
            return
        res = data.get("results") or {}
        items = [i for k in ("megaHighlights", "superHighlights", "latestReleases") for i in (res.get(k) or [])]
        out = []
        for it in items:
            vid = it.get("id")
            url = str(it.get("detail") or "").replace(".do", "")
            if not url.startswith("http"):
                url = f"https://www.carroya.com/detalle/{it.get('status') or 'usado'}/{slug(it.get('brand'))}/{slug(it.get('model'))}/{it.get('year')}/{slug(it.get('city'))}/{vid}"
            imgs = [it.get("curlimagen")] + [i.get("image") for i in it.get("images") or [] if isinstance(i, dict)]
            out.append(make_record(
                source="carroya", source_name="Carroya", url=url,
                title=it.get("ch1tituloanuncio") or it.get("title") or f"{it.get('brand')} {it.get('model')}",
                external_id=vid, brand=it.get("brand"), model=it.get("model"), version=it.get("clinea2"),
                year=it.get("year"), price=it.get("price"), mileage_km=it.get("kilometers"),
                condition="nuevo" if "nuev" in str(it.get("status") or "").lower() else None,
                vehicle_type=vtype, transmission=it.get("ctipocaja"), fuel_type=it.get("ccombustible"),
                engine=it.get("cylindrical"), color=it.get("color"),
                city=str(it.get("city") or "").title(), department=str(it.get("cdivision") or "").title(),
                seller=it.get("cnombreempresa") or it.get("cofrecidopor"),
                images=[i for i in imgs if i], published_at=it.get("cfechapublicacion"),
            ))
        yield out
        if not items or page >= int(data.get("pages") or 1):
            return


# ---------------------------------------------------------------- Vendetunave

VDTN_MAX_PAGES = 10  # 20 listings per page
VDTN_IMG = "https://d3bmp4azzreq60.cloudfront.net/fit-in/600x600/vendetunave/images/vehiculos/{}.{}"


async def vendetunave(f: Fetcher, q: Query) -> AsyncIterator[list[dict[str, Any]]]:
    extra = ""
    if q.min_price:
        extra += f"&precioMin={q.min_price}"
    if q.max_price:
        extra += f"&precioMax={q.max_price}"
    for page in range(1, VDTN_MAX_PAGES + 1):
        resp = await f.fetch("vendetunave", f"https://www.vendetunave.co/vehiculos?q={quote_plus(q.text)}{extra}&page={page}")
        if not resp:
            return
        nd = BeautifulSoup(resp.text, "lxml").find("script", id="__NEXT_DATA__")
        try:
            data = json.loads(nd.string)["props"]["pageProps"]["data"]
        except Exception:
            return
        vehicles = data.get("vehicles") or []
        out = []
        for v in vehicles:
            is_moto = v.get("tipo_moto") == 1 or "moto" in str(v.get("tipoLabel") or "").lower()
            tipo = "motos" if is_moto else "carrosycamionetas"
            url = f"https://www.vendetunave.co/vehiculos/{tipo}/{slug(v.get('marca'))}/{slug(v.get('modelo'))}/{slug(v.get('title'))}-{v.get('id')}"
            img = None
            if v.get("nameImage"):
                img = VDTN_IMG.format(v["nameImage"], "webp" if v.get("new_image") == 2 else (v.get("extension") or "webp"))
            out.append(make_record(
                source="vendetunave", source_name="Vendetunave", url=url, title=v.get("title"),
                external_id=v.get("id"), brand=v.get("marca"), model=v.get("modelo"), year=v.get("ano"),
                price=v.get("precio"), mileage_km=v.get("kilometraje"),
                condition="nuevo" if "nuev" in str(v.get("condicion") or "").lower() else None,
                vehicle_type="moto" if is_moto else "carro", transmission=v.get("transmision"),
                fuel_type=v.get("combustible"), engine=v.get("cilindraje"),
                city=str(v.get("labelCiudad") or "").title(), department=str(v.get("labelDep") or "").title(),
                seller="Vendedor verificado" if v.get("confiable") else None,
                images=[img] if img else [], published_at=v.get("fecha_publicacion"),
            ))
        yield out
        total = to_int(data.get("total_records")) or 0
        if len(vehicles) < 20 or page * 20 >= total:
            return


# ---------------------------------------------------------------- Autocosmos (cars only)

AUTOCOSMOS = "https://www.autocosmos.com.co"
AUTOCOSMOS_MAX_PAGES = 10  # 10 listings per page


def _autocosmos_cards(html: str) -> list[dict[str, Any]]:
    out = []
    for art in BeautifulSoup(html, "lxml").select("article.listing-card"):
        a = art.find("a", itemprop="url") or art.find("a", href=True)
        if not a or not a.get("href"):
            continue
        txt = lambda sel: (el.get("content") or el.get_text(" ", strip=True)) if (el := art.select_one(sel)) else None  # noqa: E731
        brand, model, version = txt(".listing-card__brand"), txt(".listing-card__model"), txt(".listing-card__version")
        img = art.find("img", itemprop="image") or art.find("img")
        img_url = next((img.get(k) for k in ("content", "src", "data-src") if img and str(img.get(k) or "").startswith("http")), None)
        out.append(make_record(
            source="autocosmos", source_name="Autocosmos", url=urljoin(AUTOCOSMOS, a["href"]),
            title=" ".join(p for p in (brand, model, version) if p) or a.get("title"),
            external_id=a["href"].rstrip("/").split("/")[-1], brand=brand, model=model, version=version,
            year=txt(".listing-card__year"), price=txt(".listing-card__price-value"),
            mileage_km=txt(".listing-card__km"), condition="usado", vehicle_type="carro",
            city=(txt(".listing-card__city") or "").strip(" |"), department=(txt(".listing-card__province") or "").strip(" |"),
            images=[img_url] if img_url else [],
        ))
    return out


async def autocosmos(f: Fetcher, q: Query) -> AsyncIterator[list[dict[str, Any]]]:
    if q.vehicle_type == "moto" or not q.terms:
        return
    t = q.terms
    # Autocosmos only has brand/model URLs: try "brand/model", a two-word brand, then the brand alone
    paths = []
    if len(t) > 1:
        paths.append(f"{t[0]}/{'-'.join(t[1:])}")
    if len(t) > 2:
        paths.append(f"{t[0]}-{t[1]}/{'-'.join(t[2:])}")
    paths.append(t[0])
    for path in paths:
        base = f"{AUTOCOSMOS}/auto/usado/{path}"
        resp = await f.fetch("autocosmos", base)
        cards = _autocosmos_cards(resp.text) if resp else []
        if not cards:
            continue
        yield cards
        for page in range(2, AUTOCOSMOS_MAX_PAGES + 1):
            resp = await f.fetch("autocosmos", f"{base}?pidx={page}")
            cards = _autocosmos_cards(resp.text) if resp else []
            if not cards:
                return
            yield cards
        return


SOURCES = {
    "carroya": carroya,
    "vendetunave": vendetunave,
    "autocosmos": autocosmos,
}
