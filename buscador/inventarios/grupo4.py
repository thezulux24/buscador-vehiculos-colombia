"""
Inventory loaders, group 4: Motai, Digimotos, Tumotoenlaweb, Tu360Movilidad (Bancolombia).

- motai: Next.js App Router page /catalogo embeds the whole catalog (every listing, client-side
  pagination) in its RSC payload; one request.
- digimotos / tumotoenlaweb: WooCommerce Store API, 100 per page, non-vehicle categories excluded
  server-side (category_operator=not_in) and trimmed with `_fields`. Digimotos' WordPress.com edge
  challenges the Chrome TLS fingerprint on proxy IPs, so it is fetched impersonating Safari.
- tu360movilidad: VTEX store (account movilidadco). The storefront GraphQL (vtex.search-graphql
  productSearch, 100 per page) with field selection. Its "Renting Colombia *" sellers are the same
  inventory as usados_renting (usadosrentingcolombia.com), so those sellers are left out through
  the SellerName facet; private owners ("Dueño del carro") and dealers are kept. The catalog's
  specification fields also carry private sellers' personal data (name, ID number, phone, email):
  only vehicle fields are read from them.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from typing import Any, Awaitable, Callable

from ..core import Fetcher, make_record, norm, slug, to_int

MAX_PAGES = 60

DEPT_BY_CITY = {
    "bogota": "Bogotá D.C.",
    "soacha": "Cundinamarca",
    "medellin": "Antioquia",
    "cali": "Valle del Cauca",
    "barranquilla": "Atlántico",
    "bucaramanga": "Santander",
    "pereira": "Risaralda",
}

# Brand words recognised anywhere in a motorcycle title (norm()'d -> display name).
MOTO_BRANDS = {
    "yamaha": "Yamaha", "honda": "Honda", "suzuki": "Suzuki", "akt": "AKT", "hero": "Hero",
    "tvs": "TVS", "bajaj": "Bajaj", "victory": "Victory", "kymco": "Kymco", "benelli": "Benelli",
    "starker": "Starker", "super soco": "Super Soco", "zontes": "Zontes", "kawasaki": "Kawasaki",
    "ktm": "KTM", "royal enfield": "Royal Enfield", "ceronte": "Ceronte", "piaggio": "Piaggio",
    "vespa": "Vespa", "bmw": "BMW", "ducati": "Ducati", "triumph": "Triumph", "harley davidson": "Harley-Davidson",
    "cfmoto": "CFMoto", "voge": "Voge", "keeway": "Keeway", "sym": "SYM", "um": "UM", "husqvarna": "Husqvarna",
}
# Model families sold without the brand in the title (Colombian market).
MOTO_MODEL_BRAND = {
    "raider": "TVS", "apache": "TVS", "ntorq": "TVS", "stryker": "TVS", "ronin": "TVS", "dazz": "TVS",
    "neo": "TVS", "hunk": "Hero", "xpulse": "Hero", "splendor": "Hero", "xoom": "Hero", "ignitor": "Hero",
    "eco": "Hero", "pulsar": "Bajaj", "boxer": "Bajaj", "dominar": "Bajaj", "discover": "Bajaj",
    "torito": "Bajaj", "maxima": "Bajaj", "mrx": "Victory", "bomber": "Victory", "nitro": "Victory",
    "combat": "Victory", "switch": "Victory", "advance": "Victory", "bet": "Victory", "one": "Victory",
    "new life": "Victory", "agility": "Kymco", "nmax": "Yamaha", "fz": "Yamaha", "xtz": "Yamaha",
    "bws": "Yamaha", "gixxer": "Suzuki", "duke": "KTM",
}
COLORS = (
    "negro", "negra", "blanco", "blanca", "rojo", "roja", "azul", "gris", "verde", "amarillo", "naranja",
    "plata", "plateado", "dorado", "champana", "mate", "nardo", "morado", "rosado", "rosada", "grisnegro",
)
NON_VEHICLE = (
    "casco", "guante", "chaqueta", "maletero", "baul", "impermeable", "intercomunicador", "candado",
    "aceite", "llanta", "repuesto", "accesorio", "botas", "rodillera", "pechera", "pantalon", "alarma",
)


def _text(val: Any) -> str:
    return " ".join(html.unescape(str(val or "")).split())


def _strip_html(val: Any) -> str:
    return _text(re.sub(r"<[^>]+>", " ", str(val or "")))


def _dept(city: str | None) -> str | None:
    return DEPT_BY_CITY.get(norm(city)) if city else None


def _with_brand(title: str, brand: str | None, year: int | None = None) -> str:
    """Make sure the title contains the brand and the year (search matches on title)."""
    t = _text(title)
    if brand and norm(brand) not in norm(t):
        t = f"{brand} {t}"
    if year and str(year) not in t:
        t = f"{t} {year}"
    return t


def _wc_price(prices: Any) -> int | None:
    if not isinstance(prices, dict):
        return None
    val = to_int(prices.get("price") or prices.get("regular_price") or prices.get("sale_price"))
    if not val:
        return None
    minor = to_int(prices.get("currency_minor_unit")) or 0
    return val // (10 ** minor) if minor > 0 else val


def _wc_images(item: dict[str, Any]) -> list[str]:
    return [im.get("src") for im in item.get("images") or [] if isinstance(im, dict) and im.get("src")]


def _brand_in_text(text: str) -> str | None:
    words = f" {norm(text)} "
    for key, name in MOTO_BRANDS.items():
        if f" {key} " in words:
            return name
    return None


def _brand_from_model(text: str) -> str | None:
    words = f" {norm(text)} "
    for key, name in MOTO_MODEL_BRAND.items():
        if f" {key} " in words:
            return name
    return None


def _model_from_title(title: str, drop: list[str]) -> str | None:
    """Title minus brand words, colors, years, condition words and parentheses."""
    t = re.sub(r"\([^)]*\)", " ", title)
    drop_n = {norm(d) for d in drop if d}
    out = []
    for w in t.split():
        n = norm(w)
        if not n or n in drop_n or n in COLORS or n in ("usada", "usado", "nueva", "nuevo", "moto", "motocarro"):
            continue
        if re.fullmatch(r"(19|20)\d\d", n):
            continue
        out.append(w)
    return " ".join(out) or None


def _mileage(text: str) -> int | None:
    m = re.search(r"(\d{1,3}(?:\.\d{3})+|\d{1,6})\s*(?:km|kil[oó]metros)\b", text, re.IGNORECASE)
    return to_int(m.group(1)) if m else None


async def _json(f: Fetcher, source: str, url: str, **kw: Any) -> Any:
    try:
        headers = {"Accept": "application/json"}
        if kw.get("json_body") is not None:
            headers["Content-Type"] = "application/json"
        resp = await f.fetch(source, url, headers=headers, **kw)
        if resp is None:
            return None
        return resp.json()
    except Exception:
        return None


async def _wc_all(f: Fetcher, source: str, base: str, query: str, impersonate: str = "chrome") -> list[dict]:
    items: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for page in range(1, MAX_PAGES + 1):
        data = await _json(
            f, source, f"{base}/wp-json/wc/store/products?per_page=100&page={page}{query}", impersonate=impersonate
        )
        if not isinstance(data, list) or not data:
            break
        new = [it for it in data if isinstance(it, dict) and it.get("id") not in seen]
        if not new:
            break
        for it in new:
            seen.add(it.get("id"))
        items.extend(new)
        if len(data) < 100:
            break
    return items


# --------------------------------------------------------------------------- Motai

MOTAI = "https://motai.app"
MOTAI_SLUG, MOTAI_NAME = "motai", "Motai"


def _rsc_products(page: str) -> list[dict[str, Any]]:
    """All "products":[...] arrays of the Next.js RSC flight data."""
    full = ""
    for chunk in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', page, re.DOTALL):
        try:
            full += json.loads(f'"{chunk}"')
        except Exception:
            continue
    out: dict[str, dict[str, Any]] = {}
    dec = json.JSONDecoder()
    pos = 0
    while True:
        idx = full.find('"products":[', pos)
        if idx < 0:
            break
        try:
            arr, pos = dec.raw_decode(full, idx + len('"products":'))
        except Exception:
            pos = idx + 1
            continue
        for p in arr if isinstance(arr, list) else []:
            if isinstance(p, dict) and p.get("productId"):
                out.setdefault(str(p["productId"]), p)
    return list(out.values())


async def load_motai(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        resp = await f.fetch(MOTAI_SLUG, f"{MOTAI}/catalogo")
        if resp is None:
            return out
        for p in _rsc_products(resp.text):
            try:
                kind = norm(p.get("motorcycleType"))
                # rent-only listings have no sale price; patinetas / bicimotos are unplated e-bikes
                if p.get("transactionType") == "rent" or kind in ("patineta", "bici moto"):
                    continue
                pid = str(p["productId"])
                brand, model, year = _text(p.get("brand")), _text(p.get("model")), to_int(p.get("year"))
                if not brand or not model:
                    continue
                used = "usad" in norm(p.get("condition"))
                km = to_int(p.get("mileage"))
                fuel_raw = norm(p.get("fuelType"))
                electric = "electr" in fuel_raw or p.get("category") == "electric"
                fuel = "Eléctrico" if electric else ("Gasolina" if "gasolina" in fuel_raw else None)
                cc = to_int(p.get("cylinderCapacity"))
                city = _text(p.get("city")) or None
                sede = _text(p.get("sede"))
                thumb = p.get("thumbnail")
                out.append(make_record(
                    source=MOTAI_SLUG, source_name=MOTAI_NAME,
                    url=f"{MOTAI}/producto/{slug(f'{brand} {model} {year or ''} {pid}')}",
                    title=_with_brand(f"{brand} {model}", brand, year), external_id=pid,
                    brand=brand, model=model, year=year,
                    price=to_int(p.get("salePrice")) or to_int(p.get("salePriceDiscount")),
                    mileage_km=(km if km else None) if used else 0,
                    condition="usado" if used else "nuevo", vehicle_type="moto",
                    transmission=_text(p.get("transmission")) or None, fuel_type=fuel,
                    engine=f"{cc} cc" if cc and not electric else None,
                    city=city, department=_dept(city),
                    seller=f"Motai - Sede {sede}" if sede else MOTAI_NAME,
                    images=[thumb] if isinstance(thumb, str) else [],
                ))
            except Exception:
                continue
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- Digimotos

DIGI = "https://digimotos.co"
DIGI_SLUG, DIGI_NAME = "digimotos", "Digimotos"
DIGI_CAT_PRIORITY = ("Victory", "Kymco", "TVS", "HERO", "Bajaj")
DIGI_GENERIC_BRANDS = {"usada", "motocarro", "bicicletas electricas", "auteco electric", "auteco"}


def _digi_brand(title: str, cats: list[str], brands: list[str]) -> str | None:
    b = _brand_in_text(title) or _brand_from_model(title)
    if b:
        return b
    cat_n = {norm(c) for c in cats}
    for c in DIGI_CAT_PRIORITY:
        if norm(c) in cat_n:
            return MOTO_BRANDS.get(norm(c), c)
    for b in brands:
        if norm(b) not in DIGI_GENERIC_BRANDS:
            return MOTO_BRANDS.get(norm(b), b)
    return "Auteco" if "auteco" in cat_n else None


async def load_digimotos(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        # category 85 = BICICLETAS ELÉCTRICAS
        items = await _wc_all(
            f, DIGI_SLUG, DIGI,
            "&category=85&category_operator=not_in"
            "&_fields=id,name,permalink,prices,categories,images,brands,short_description",
            impersonate="safari",
        )
        for it in items:
            try:
                title, url = _text(it.get("name")), it.get("permalink")
                if not title or not url:
                    continue
                cats = [_text(c.get("name")) for c in it.get("categories") or [] if isinstance(c, dict)]
                brands = [_text(b.get("name")) for b in it.get("brands") or [] if isinstance(b, dict)]
                cats_n = norm(" ".join(cats + brands))
                t_n, u_n = norm(title), norm(url)
                if any(w in t_n.split() or w in cats_n for w in NON_VEHICLE) or "bicicleta" in cats_n \
                        or "kids" in t_n.split():
                    continue
                desc = _strip_html(it.get("short_description"))
                used = "usad" in t_n or "usad" in u_n or "usadas" in cats_n
                brand = _digi_brand(title, cats, brands)
                year = None
                m = re.search(r"\b(20[0-3]\d)\b", f"{title} {url}")
                if m:
                    year = int(m.group(1))
                else:
                    m = re.search(r"\bmodelo\s+(20[0-3]\d)\b", desc, re.IGNORECASE)
                    year = int(m.group(1)) if m else None
                km = None
                if used:
                    m = re.search(r"-(\d{2,6})-km\b", url)
                    km = int(m.group(1)) if m else _mileage(desc)
                # categories only: the "Auteco Electric" brand tag is also put on gasoline motocarros
                electric = "electric" in norm(" ".join(cats)) or norm(brand) in ("starker", "super soco")
                cc = None
                if not electric:
                    m = re.search(r"\b(\d{2,4}(?:[.,]\d+)?)\s*c\.?c\b", f"{title} {desc}", re.IGNORECASE)
                    if m:
                        cc = round(float(m.group(1).replace(",", ".")))
                    else:
                        m = re.search(r"(?<!\d)(1[0-9]{2}|2[0-9]{2}|3[01][0-9]|4[01][0-9])(?!\d)", title)
                        cc = int(m.group(1)) if m else None
                if "semi automatica" in cats_n or "semi automatica" in t_n:
                    trans = "Semiautomática"
                elif "automatica" in cats_n or "automatica" in t_n or "scooter" in cats_n:
                    trans = "Automática"
                else:
                    trans = None if electric else "Mecánica"
                mc = re.search(
                    r"\bcolor\s+((?!y\b|de\b)[a-záéíóúñ]+(?:\s+(?!y\b|con\b|de\b)[a-záéíóúñ]+)?)", desc, re.IGNORECASE
                )
                model = _model_from_title(title, (brand or "").split() + ["Auteco"])
                out.append(make_record(
                    source=DIGI_SLUG, source_name=DIGI_NAME, url=url,
                    title=_with_brand(title, brand, year), external_id=it.get("id"),
                    brand=brand, model=model, year=year, price=_wc_price(it.get("prices")),
                    mileage_km=km if used else 0, condition="usado" if used else "nuevo",
                    vehicle_type="moto", transmission=trans,
                    fuel_type="Eléctrico" if electric else "Gasolina",
                    engine=f"{cc} cc" if cc else None,
                    color=mc.group(1).title() if mc else None,
                    city="Bogotá", department="Bogotá D.C.", seller=DIGI_NAME, images=_wc_images(it),
                ))
            except Exception:
                continue
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- Tumotoenlaweb

TUMOTO = "https://www.tumotoenlaweb.com"
TUMOTO_SLUG, TUMOTO_NAME = "tumotoenlaweb", "Tumotoenlaweb"


def _wc_attr(item: dict[str, Any], name_part: str) -> str | None:
    for a in item.get("attributes") or []:
        if not isinstance(a, dict) or name_part not in norm(a.get("name") or a.get("taxonomy")):
            continue
        terms = a.get("terms") or []
        if terms and isinstance(terms[0], dict):
            return _text(terms[0].get("name")) or None
    return None


TUMOTO_LABELS = r"(?:LUGAR|CILINDRAJE|SOAT|A[ñÑ]O|KILOMETRAJE|COLOR|PRECIO|UBICAD|\d)"


def _desc_field(text: str, label: str) -> str | None:
    """Value of a "Label: value" line in the flattened description (next label ends it)."""
    m = re.search(rf"{label}\s*:\s*(.+?)\s+(?={TUMOTO_LABELS})", text, re.IGNORECASE)
    return _text(m.group(1)) if m else None


async def load_tumotoenlaweb(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        # category 55 = ACCESORIOS MOTEROS (helmets, clothing, luggage, intercoms)
        items = await _wc_all(
            f, TUMOTO_SLUG, TUMOTO,
            "&category=55&category_operator=not_in"
            "&_fields=id,name,permalink,prices,categories,attributes,images,description",
        )
        for it in items:
            try:
                title, url = _text(it.get("name")), it.get("permalink")
                if not title or not url:
                    continue
                cats_n = norm(" ".join(_text(c.get("name")) for c in it.get("categories") or [] if isinstance(c, dict)))
                t_n = norm(title)
                linea = norm(_wc_attr(it, "linea"))
                if any(w in t_n.split() for w in NON_VEHICLE) or "bicimoto" in t_n or "bicimoto" in linea \
                        or "accesorios" in cats_n:
                    continue
                desc = _strip_html(it.get("description"))
                used = "usadas" in cats_n or "usad" in t_n
                # "AUTECO TVS APACHE ..." / "AUTECO VICTORY BET ..." -> the make is the second word
                brand = _brand_in_text(title) if not t_n.startswith("auteco ") else _brand_in_text(t_n[7:])
                brand = brand or _brand_from_model(title) or _wc_attr(it, "marca")
                m = re.search(r"\b(20[0-3]\d)\b", title)
                year = int(m.group(1)) if m else to_int(_wc_attr(it, "modelo"))
                km = None
                if used:
                    mk = re.search(r"Kilometraje\s*:\s*(\d[\d.,]*)", desc, re.IGNORECASE)
                    km = to_int(mk.group(1)) if mk else None
                cc_raw = _wc_attr(it, "cilindraje") or ""
                electric = "w" in cc_raw.lower() or "electrica" in cats_n
                cc = None if electric else to_int(cc_raw)
                if not cc and not electric:
                    mc = re.search(r"\bCILINDRAJE\s*:\s*(\d{2,4})", desc, re.IGNORECASE)
                    cc = int(mc.group(1)) if mc else None
                # the title is written per listing; the description's color line is sometimes stale
                color = " ".join(w.title() for w in title.split() if norm(w) in COLORS) or None
                if not color:
                    color = _desc_field(desc, "Color")
                    color = color.title() if color and len(color) <= 40 else None
                model = _model_from_title(title, (brand or "").split() + ["Auteco"])
                trans = "Automática" if any(
                    k in f" {t_n} " for k in (" nmax ", " bws", " bwsx ", " agility ", " dio ", " navi ", " xmax ",
                                               " twist ", " ntorq ", " scooter ", " automatica ")
                ) else None
                out.append(make_record(
                    source=TUMOTO_SLUG, source_name=TUMOTO_NAME, url=url,
                    title=_with_brand(title, brand, year), external_id=it.get("id"),
                    brand=brand, model=model, year=year, price=_wc_price(it.get("prices")),
                    mileage_km=km if used else 0, condition="usado" if used else "nuevo",
                    vehicle_type="moto", transmission=trans,
                    fuel_type="Eléctrico" if electric else "Gasolina",
                    engine=f"{cc} cc" if cc else None, color=color,
                    city="Bogotá", department="Bogotá D.C.", seller=TUMOTO_NAME, images=_wc_images(it),
                ))
            except Exception:
                continue
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- Tu360Movilidad (Bancolombia)

T360 = "https://movilidadtu360.bancolombia.com"
T360_SLUG, T360_NAME = "tu360movilidad", "Tu360Movilidad (Bancolombia)"
T360_GQL = f"{T360}/_v/segment/graphql/v1?workspace=master&maxAge=short&appsEtag=remove&domain=store&locale=es-CO"
T360_FACETS_Q = """query($q:String,$sf:[SelectedFacetInput]){
 facets(behavior:"Static",hideUnavailableItems:true,query:$q,selectedFacets:$sf)
 @context(provider:"vtex.search-graphql"){ facets { values { key value } } } }"""
T360_SEARCH_Q = """query($sf:[SelectedFacetInput],$from:Int,$to:Int){
 productSearch(query:"",selectedFacets:$sf,from:$from,to:$to,hideUnavailableItems:true)
 @context(provider:"vtex.search-graphql"){ recordsFiltered
  products { productId productName brand linkText categories
   properties { name values }
   items { images { imageUrl } sellers { commertialOffer { Price AvailableQuantity } } } } } }"""
T360_PAGE = 100


async def _t360_gql(f: Fetcher, query: str, variables: dict[str, Any]) -> dict[str, Any] | None:
    data = await _json(f, T360_SLUG, T360_GQL, method="POST", json_body={"query": query, "variables": variables})
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        return None
    return data["data"]


async def _t360_sellers(f: Fetcher) -> list[str] | None:
    """SellerName facet values of cars and motos, minus Renting Colombia (covered by usados_renting)."""
    cats = ("carros-y-automoviles", "motos")
    res = await asyncio.gather(*(
        _t360_gql(f, T360_FACETS_Q, {"q": c, "sf": [{"key": "category-1", "value": c}]}) for c in cats
    ))
    sellers: set[str] = set()
    for d in res:
        if not d:
            return None
        for facet in (d.get("facets") or {}).get("facets") or []:
            for v in facet.get("values") or []:
                if v.get("key") == "sellername-" and v.get("value"):
                    sellers.add(v["value"])
    return sorted(s for s in sellers if not s.startswith("renting-colombia")) or None


def _t360_record(p: dict[str, Any]) -> dict[str, Any] | None:
    props = {x.get("name"): x.get("values") or [] for x in p.get("properties") or [] if isinstance(x, dict)}
    one = lambda k: _text(props[k][0]) if props.get(k) and len(props[k]) == 1 else None  # noqa: E731
    seller = one("SellerName.")
    cats = " ".join(p.get("categories") or [])
    if (seller or "").lower().startswith("renting colombia") or "/Bicicletas/" in cats:
        return None
    link = p.get("linkText")
    if not link:
        return None
    moto = "/Motos/" in cats
    brand = _text(p.get("brand")) or None
    model = one("Referencia.")
    if model and brand and norm(model).startswith(norm(brand) + " "):
        model = model[len(brand):].strip()
    versions = [v for v in (props.get("Versión.") or props.get("Versión.MB") or []) if norm(v) not in ("otro", "")]
    version = _text(versions[0]) if len(versions) == 1 else None
    year = to_int((props.get("Modelo.") or [None])[0])
    used = norm(one("Estado.")) == "usado"
    prices, images = [], []
    for item in p.get("items") or []:
        for im in item.get("images") or []:
            if im.get("imageUrl") and im["imageUrl"] not in images:
                images.append(im["imageUrl"])
        for s in item.get("sellers") or []:
            offer = s.get("commertialOffer") or {}
            if (offer.get("AvailableQuantity") or 0) > 0 and to_int(offer.get("Price")):
                prices.append(to_int(offer.get("Price")))
    engine = None
    m = re.match(r"\s*(\d{2,5})\s*cc", one("Motor.") or "")
    if m:
        engine = f"{m.group(1)} cc"
    elif one("Cilindraje."):
        try:
            engine = f"{round(float(one('Cilindraje.').replace(',', '.')))} cc"
        except ValueError:
            pass
    colors = [_text(c) for c in props.get("Color.") or [] if c]
    name = " ".join(x for x in (brand, model, version) if x) or _text(p.get("productName"))
    return make_record(
        source=T360_SLUG, source_name=T360_NAME, url=f"{T360}/{link}/p",
        title=_with_brand(name, brand, year), external_id=p.get("productId"),
        brand=brand, model=model, version=version, year=year,
        price=min(prices) if prices else None, price_is_approximate=len(set(prices)) > 1,
        mileage_km=to_int(one("Kilometraje.")) if used else 0, condition="usado" if used else "nuevo",
        vehicle_type="moto" if moto else "carro",
        transmission=one("Transmisión."), fuel_type=one("Tipo de combustible."), engine=engine,
        color=", ".join(colors[:3]) or None, city=one("Ciudad."), department=one("Departamento."),
        seller=seller, images=images,
    )


async def load_tu360movilidad(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        sellers = await _t360_sellers(f)
        # Facets unavailable -> fetch everything and drop Renting Colombia client-side.
        sf = [{"key": "sellername-", "value": s} for s in sellers] if sellers else []

        async def page(i: int) -> dict[str, Any] | None:
            d = await _t360_gql(f, T360_SEARCH_Q, {"sf": sf, "from": i * T360_PAGE, "to": i * T360_PAGE + T360_PAGE - 1})
            return (d or {}).get("productSearch")

        first = await page(0)
        if not first:
            return out
        total = to_int(first.get("recordsFiltered")) or 0
        n_pages = min(MAX_PAGES, -(-total // T360_PAGE))
        sem = asyncio.Semaphore(6)

        async def guarded(i: int) -> dict[str, Any] | None:
            async with sem:
                return await page(i)

        rest = await asyncio.gather(*(guarded(i) for i in range(1, n_pages)), return_exceptions=True)
        seen: set[str] = set()
        for res in [first, *rest]:
            if not isinstance(res, dict):
                continue
            for p in res.get("products") or []:
                try:
                    pid = str(p.get("productId"))
                    if pid in seen:
                        continue
                    seen.add(pid)
                    rec = _t360_record(p)
                    if rec:
                        out.append(rec)
                except Exception:
                    continue
    except Exception:
        pass
    return out


LOADERS: dict[str, tuple[str, Callable[[Fetcher], Awaitable[list[dict[str, Any]]]]]] = {
    MOTAI_SLUG: (MOTAI_NAME, load_motai),
    DIGI_SLUG: (DIGI_NAME, load_digimotos),
    TUMOTO_SLUG: (TUMOTO_NAME, load_tumotoenlaweb),
    T360_SLUG: (T360_NAME, load_tu360movilidad),
}
