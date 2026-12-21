"""
Inventory loaders, group 2: Vardi Autos Usados, Autonal, Usados Multimarca, Autoexpo.

All four expose JSON APIs (Drupal views, WooCommerce Store API, WordPress REST), so no
detail pages are fetched: each loader reads the listing endpoints only.
"""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any, Awaitable, Callable

from ..core import Fetcher, make_record, norm, to_int

MAX_PAGES = 60

# Department for the cities these dealers operate in (keys are norm()'d city names).
DEPT_BY_CITY = {
    "bogota": "Bogotá D.C.",
    "chia": "Cundinamarca",
    "cajica": "Cundinamarca",
    "soacha": "Cundinamarca",
    "medellin": "Antioquia",
    "envigado": "Antioquia",
    "itagui": "Antioquia",
    "rionegro": "Antioquia",
    "cali": "Valle del Cauca",
    "barranquilla": "Atlántico",
    "cartagena": "Bolívar",
    "bucaramanga": "Santander",
    "valledupar": "Cesar",
    "pereira": "Risaralda",
    "manizales": "Caldas",
    "armenia": "Quindío",
    "santa marta": "Magdalena",
    "cucuta": "Norte de Santander",
    "tunja": "Boyacá",
    "duitama": "Boyacá",
    "sogamoso": "Boyacá",
    "ibague": "Tolima",
    "neiva": "Huila",
    "villavicencio": "Meta",
    "monteria": "Córdoba",
    "pasto": "Nariño",
    "popayan": "Cauca",
}


def _dept(city: str | None) -> str | None:
    return DEPT_BY_CITY.get(norm(city)) if city else None


def _text(val: Any) -> str:
    # "4×4" would normalize to "44"; keep it searchable as "4x4"
    return " ".join(html.unescape(str(val or "")).replace("×", "x").split())


def _with_brand(title: str, brand: str | None, year: int | None = None) -> str:
    """Make sure the title starts with the brand and contains the year (search matches on title)."""
    t = title
    if brand and norm(brand) not in norm(t):
        t = f"{brand} {t}"
    if year and str(year) not in t:
        t = f"{t} {year}"
    return t


async def _json(f: Fetcher, source: str, url: str) -> Any:
    try:
        resp = await f.fetch(source, url, headers={"Accept": "application/json"})
        if resp is None:
            return None
        return resp.json()
    except Exception:
        return None


def _wc_attrs(item: dict[str, Any]) -> dict[str, str]:
    """WooCommerce Store API attributes -> {taxonomy: value, norm(name): value}."""
    out: dict[str, str] = {}
    for attr in item.get("attributes") or []:
        terms = attr.get("terms") or []
        if not terms or not isinstance(terms[0], dict):
            continue
        val = _text(terms[0].get("name"))
        if not val:
            continue
        if attr.get("taxonomy"):
            out[attr["taxonomy"]] = val
        if attr.get("name"):
            out[norm(attr["name"])] = val
    return out


# --------------------------------------------------------------------------- Vardi Autos Usados

VARDI = "https://www.vardiautosusados.com.co"


async def _vardi_pages(f: Fetcher, query: str = "") -> list[dict[str, Any]]:
    """All pages of /api/v1/cars (fixed 14 per page; the endpoint ignores page-size params)."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(MAX_PAGES):
        data = await _json(f, "vardi_usados", f"{VARDI}/api/v1/cars?_format=json&page={page}{query}")
        if not isinstance(data, dict):
            break
        results = data.get("results") or []
        new = [r for r in results if isinstance(r, dict) and str(r.get("id")) not in seen]
        if not new:
            break
        for r in new:
            seen.add(str(r.get("id")))
        items.extend(new)
        total = to_int(data.get("total"))
        if total is not None and len(items) >= total:
            break
    return items


async def load_vardi_usados(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        summaries = await _vardi_pages(f)
        if not summaries:
            return out

        # The list has no city; the same endpoint filtered by branch (?city=<idsigru>) gives it.
        city_of: dict[str, str] = {}
        cities = await _json(f, "vardi_usados", f"{VARDI}/api/v1/cities?_format=json")
        if isinstance(cities, list):
            sem = asyncio.Semaphore(6)

            async def by_city(c: dict[str, Any]) -> None:
                sid, name = c.get("idsigru"), _text(c.get("name"))
                if not sid or not name:
                    return
                async with sem:
                    for it in await _vardi_pages(f, f"&city={sid}"):
                        city_of.setdefault(str(it.get("id")), name)

            await asyncio.gather(
                *(by_city(c) for c in cities if isinstance(c, dict)), return_exceptions=True
            )

        for it in summaries:
            try:
                api_path = _text(it.get("url"))
                if not api_path:
                    continue
                url = VARDI + re.sub(r"^/api/", "/", api_path)
                brand = _text(it.get("brand")) or None
                line = _text(it.get("line")) or None
                year = to_int(it.get("model"))
                if brand and line:
                    title = line if norm(line).startswith(norm(brand)) else f"{brand} {line}"
                else:
                    title = re.sub(r"\s+\d{4,6}$", "", _text(it.get("title"))).title()
                if not title:
                    continue
                title = _with_brand(title, brand, year)
                thumb = _text(it.get("thumbnail"))
                images = []
                if thumb:
                    full = re.sub(r"/styles/[^/]+/public/", "/", thumb).split("?")[0]
                    images.append(full if full.startswith("http") else VARDI + full)
                cc = to_int(it.get("cc"))
                city = city_of.get(str(it.get("id")))
                out.append(make_record(
                    source="vardi_usados", source_name="Vardi Autos Usados", url=url, title=title,
                    external_id=it.get("id"), brand=brand, model=line, year=year,
                    price=to_int(it.get("offer")) or to_int(it.get("price")),
                    mileage_km=it.get("kms"), condition="usado", vehicle_type="carro",
                    fuel_type=_text(it.get("fuel")) or None, engine=f"{cc} cc" if cc else None,
                    city=city, department=_dept(city), seller="Vardi Autos Usados", images=images,
                ))
            except Exception:
                continue
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- Autonal

AUTONAL = "https://www.autonal.com"


def _autonal_city(loc: str) -> str | None:
    words = set(norm(loc).split())
    for key, city in (
        ("bogota", "Bogotá"), ("128", "Bogotá"), ("felicidad", "Bogotá"), ("chia", "Chía"),
        ("sindamanoy", "Chía"), ("cajica", "Cajicá"), ("villavicencio", "Villavicencio"),
        ("tunja", "Tunja"), ("medellin", "Medellín"), ("cali", "Cali"), ("barranquilla", "Barranquilla"),
    ):
        if key in words:
            return city
    return None


async def load_autonal(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    fields = "id,name,permalink,prices,images,categories,attributes"
    for page in range(1, MAX_PAGES + 1):
        items = await _json(
            f, "autonal", f"{AUTONAL}/wp-json/wc/store/products?per_page=100&page={page}&_fields={fields}"
        )
        if not isinstance(items, list) or not items:
            break
        for it in items:
            try:
                url = it.get("permalink") or ""
                cats = [norm(c.get("name")) for c in it.get("categories") or [] if isinstance(c, dict)]
                a = _wc_attrs(it)
                brand = a.get("pa_marca") or a.get("marca")
                prices = it.get("prices") or {}
                price = (
                    to_int(prices.get("sale_price")) or to_int(prices.get("price"))
                    or to_int(a.get("precio de venta")) or to_int(a.get("valor"))
                )
                # "Hyundai 0KM" entries are brand-model teasers (price 0, broken "venta//x" URLs)
                if not url.startswith("http") or "//" in url.split("://", 1)[-1]:
                    continue
                if any("0km" in c.replace(" ", "") for c in cats) and not price:
                    continue
                name = _text(it.get("name")).replace("–", " ").replace("—", " ")
                title = " ".join(name.split())
                if not title or not (brand or price):
                    continue
                year = to_int(a.get("ano"))
                title = _with_brand(title, brand.title() if brand else None, year)
                line = a.get("pa_linea") or a.get("linea")
                version = a.get("pa_version") or a.get("version")
                model = line
                if line and version and norm(line).endswith(norm(version)) and norm(line) != norm(version):
                    model = line[: len(line) - len(version)].strip(" -") or line
                is_new = "nuevos" in cats or "/carros-nuevos/" in url or "/modelos-v2/" in url
                loc = f"{a.get('ubicacion', '')} {a.get('bodega', '')}"
                # unknown branch ("CENTRO DE ALISTAMIENTO", new-car stock) -> Bogotá, Autonal's base
                city = _autonal_city(loc) or "Bogotá"
                cc = to_int(a.get("cilindraje"))
                engine = f"{cc} cc" if cc else (a.get("motor") or None)
                images = [
                    img.get("src") for img in it.get("images") or [] if isinstance(img, dict) and img.get("src")
                ]
                out.append(make_record(
                    source="autonal", source_name="Autonal", url=url, title=title,
                    external_id=it.get("id"), brand=brand, model=model, version=version, year=year,
                    price=price, mileage_km=None if is_new else a.get("kilometraje"),
                    condition="nuevo" if is_new else "usado", vehicle_type="carro",
                    transmission=a.get("transmision"),
                    fuel_type=a.get("tipo de combustible") or a.get("combustible"),
                    engine=engine, color=a.get("color"), city=city, department=_dept(city),
                    seller="Autonal", images=images,
                ))
            except Exception:
                continue
        if len(items) < 100:
            break
    return out


# --------------------------------------------------------------------------- Usados Multimarca

MULTIMARCA = "https://usadosmultimarca.com"
_PLATE_TAIL = re.compile(r"\s+[A-Z]{3}\s?\d{2}[0-9A-Z]\s*$", re.I)


async def load_usados_multimarca(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        # Store API image arrays weigh ~90% of the payload; the WP REST product endpoint gives the
        # cover image (Yoast og:image) for a few KB, so images come from there.
        cover: dict[int, str] = {}
        for page in range(1, MAX_PAGES + 1):
            rows = await _json(
                f, "usados_multimarca",
                f"{MULTIMARCA}/wp-json/wp/v2/product?per_page=100&page={page}"
                "&_fields=id,yoast_head_json.og_image",
            )
            if not isinstance(rows, list) or not rows:
                break
            for r in rows:
                try:
                    og = ((r.get("yoast_head_json") or {}).get("og_image") or [{}])[0].get("url")
                    if og:
                        cover[int(r["id"])] = og
                except Exception:
                    continue
            if len(rows) < 100:
                break

        fields = "id,name,permalink,prices,categories,attributes"
        for page in range(1, MAX_PAGES + 1):
            items = await _json(
                f, "usados_multimarca",
                f"{MULTIMARCA}/wp-json/wc/store/products?per_page=100&page={page}&_fields={fields}",
            )
            if not isinstance(items, list) or not items:
                break
            for it in items:
                try:
                    url = it.get("permalink") or ""
                    name = _text(it.get("name"))
                    if not url.startswith("http") or not name:
                        continue
                    a = _wc_attrs(it)
                    brand = a.get("pa_marca")
                    year = to_int(a.get("pa_modelo"))
                    # the WooCommerce price is a 1.000.000 placeholder; the real one is an attribute
                    price = to_int(a.get("pa_precio-lista")) or to_int(a.get("pa_precio-anterior"))
                    if not price:
                        wc = to_int((it.get("prices") or {}).get("price"))
                        price = wc if wc and wc > 1_000_000 else None
                    title = _with_brand(_PLATE_TAIL.sub("", name).strip(), brand, year)
                    version = a.get("pa_version")
                    model = None
                    if version:
                        toks = version.split()
                        model = toks[0]
                        if len(toks) > 1 and len(toks[0]) <= 3 and re.fullmatch(r"\d{1,2}", toks[1]):
                            model = f"{toks[0]} {toks[1]}"  # "RAV 4"
                    city = a.get("pa_ciudad")
                    cc = to_int(a.get("pa_cilindrada"))
                    cats = [norm(c.get("name")) for c in it.get("categories") or [] if isinstance(c, dict)]
                    vtype = "moto" if any("moto" in c for c in cats) else "carro"
                    img = cover.get(int(it.get("id") or 0))
                    out.append(make_record(
                        source="usados_multimarca", source_name="Usados Multimarca", url=url, title=title,
                        external_id=it.get("id"), brand=brand, model=model, version=version, year=year,
                        price=price, mileage_km=a.get("pa_kilometraje"), condition="usado",
                        vehicle_type=vtype, transmission=a.get("pa_transmision"),
                        fuel_type=a.get("pa_tipo-de-combustible"), engine=f"{cc} cc" if cc else None,
                        color=a.get("pa_color"), city=city, department=_dept(city),
                        seller="Usados Multimarca", images=[img] if img else [],
                    ))
                except Exception:
                    continue
            if len(items) < 100:
                break
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- Autoexpo

AUTOEXPO = "https://autoexpo.com.co"
# Vehica theme taxonomies, exposed in class_list as "vehica_<id>-<term slug>"
_AX_CONDITION, _AX_BODY, _AX_BRAND, _AX_MODEL, _AX_VERSION = "6654", "6655", "6659", "6660", "20452"
_AX_TRANS, _AX_FUEL, _AX_COLOR = "6662", "6663", "6666"
_AX_FIELDS = (
    "id,link,title,date,class_list,vehica_6656,vehica_14696,vehica_6665,vehica_6664,vehica_6673,"
    "yoast_head_json.og_image"
)


def _ax_engine(raw: Any) -> str | None:
    s = str(raw or "").strip().replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return s or None
    if 0.6 <= v <= 10:
        return f"{v:.1f} L"
    if v >= 500:
        return f"{int(v)} cc"
    return None


async def load_autoexpo(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        items = await _json(
            f, "autoexpo", f"{AUTOEXPO}/wp-json/wp/v2/cars?per_page=100&page={page}&_fields={_AX_FIELDS}"
        )
        if not isinstance(items, list) or not items:
            break
        for it in items:
            try:
                url = it.get("link") or ""
                title = _text((it.get("title") or {}).get("rendered"))
                if not url.startswith("http") or not title:
                    continue
                cls: dict[str, str] = {}
                for c in it.get("class_list") or []:
                    m = re.match(r"vehica_(\d+)-(.+)$", str(c))
                    if m:
                        cls.setdefault(m.group(1), m.group(2))
                brand = cls.get(_AX_BRAND, "").replace("-", " ").title() or None
                model_slug = cls.get(_AX_MODEL, "")
                model = None
                if model_slug and not model_slug.isdigit() and model_slug not in ("new", "grand"):
                    model = model_slug.replace("-", " ").upper()
                else:  # numeric / ambiguous term slugs ("2614" for "Mazda 2"): take it from the title
                    rest = norm(title)
                    if brand and rest.startswith(norm(brand)):
                        rest = rest[len(norm(brand)):].split()
                        if rest:
                            model = " ".join(rest[:2] if rest[0] in ("new", "grand") and len(rest) > 1 else rest[:1]).upper()
                price = None
                p = it.get("vehica_6656")
                if isinstance(p, dict):
                    price = next((to_int(v) for v in p.values() if to_int(v)), None)
                year = to_int(it.get("vehica_14696"))
                body = cls.get(_AX_BODY, "")
                cond = cls.get(_AX_CONDITION, "usado")
                imgs = [u for u in it.get("vehica_6673") or [] if isinstance(u, str)]
                if not imgs:
                    og = ((it.get("yoast_head_json") or {}).get("og_image") or [{}])[0].get("url")
                    imgs = [og] if og else []
                out.append(make_record(
                    source="autoexpo", source_name="Autoexpo", url=url,
                    title=_with_brand(title, brand, year), external_id=it.get("id"),
                    brand=brand, model=model,
                    version=cls.get(_AX_VERSION, "").replace("-", " ").upper() or None, year=year,
                    price=price, mileage_km=it.get("vehica_6664"),
                    condition="nuevo" if "nuevo" in cond else "usado",
                    vehicle_type="moto" if "moto" in body else "carro",
                    transmission=cls.get(_AX_TRANS, "").capitalize() or None,
                    fuel_type=cls.get(_AX_FUEL, "").replace("hybrid", "híbrido").capitalize() or None,
                    engine=_ax_engine(it.get("vehica_6665")),
                    color=cls.get(_AX_COLOR, "").replace("-", " ").capitalize() or None,
                    city="Bogotá", department="Bogotá D.C.", seller="Autoexpo", images=imgs,
                    published_at=it.get("date"),
                ))
            except Exception:
                continue
        if len(items) < 100:
            break
    return out


LOADERS: dict[str, tuple[str, Callable[[Fetcher], Awaitable[list[dict[str, Any]]]]]] = {
    "vardi_usados": ("Vardi Autos Usados", load_vardi_usados),
    "autonal": ("Autonal", load_autonal),
    "usados_multimarca": ("Usados Multimarca", load_usados_multimarca),
    "autoexpo": ("Autoexpo", load_autoexpo),
}
