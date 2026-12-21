"""
Inventory loaders, group 1: Usados Renting Colombia, Autoland, Casatoro Usados, Wcar.

All four expose JSON APIs, so no HTML is parsed:
- usados_renting: Salesforce Commerce (SCAPI) product search with a SLAS guest token, 200 per page,
  trimmed with `select` to ~150 KB per page.
- autoland: Oracle Commerce Cloud /ccstoreui/v1/products, 250 per page, trimmed with `fields`.
- casatoro: the Laravel backend behind usados.casatoro.com (/api/v1/search, fixed 16 per page).
- wcar: the Django backend behind wcar.co (/api/filter-cars/, fixed ~22 per page) + /api/sedes/.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlencode, urlparse

from ..core import Fetcher, make_record, norm, slug, to_int

MAX_PAGES = 60
SEM_SIZE = 6


async def _json(f: Fetcher, source: str, url: str, **kw: Any) -> Any:
    try:
        resp = await f.fetch(source, url, **kw)
        return resp.json() if resp is not None else None
    except Exception:
        return None


def _txt(val: Any) -> str:
    s = " ".join(str(val).split()) if val is not None else ""
    return "" if s in ("-", "--", "---", "null", "None") else s


def _strip_prefix(text: str, prefix: str) -> str:
    """Drop `prefix` words from the start of `text` (accent/case-insensitive)."""
    if not text or not prefix:
        return text
    words, pw = text.split(), norm(prefix).split()
    i = 0
    for w in words:
        if i < len(pw) and norm(w) == pw[i]:
            i += 1
            continue
        break
    return " ".join(words[i:]) if i == len(pw) else text


def _title(brand: str, model: str, version: str) -> str:
    """'Brand Model Version' without repeating words already at the start of the next part."""
    model = _strip_prefix(model, brand) or model
    version = _strip_prefix(_strip_prefix(version, brand), model)
    return " ".join(p for p in (brand, model, version) if p)


DEPARTMENTS = {
    "bogota": ("Bogotá D.C.", "Bogotá D.C."),
    "chia": ("Chía", "Cundinamarca"),
    "cajica": ("Cajicá", "Cundinamarca"),
    "soacha": ("Soacha", "Cundinamarca"),
    "funza": ("Funza", "Cundinamarca"),
    "mosquera": ("Mosquera", "Cundinamarca"),
    "cota": ("Cota", "Cundinamarca"),
    "zipaquira": ("Zipaquirá", "Cundinamarca"),
    "medellin": ("Medellín", "Antioquia"),
    "rionegro": ("Rionegro", "Antioquia"),
    "envigado": ("Envigado", "Antioquia"),
    "itagui": ("Itagüí", "Antioquia"),
    "barranquilla": ("Barranquilla", "Atlántico"),
    "cartagena": ("Cartagena", "Bolívar"),
    "santa marta": ("Santa Marta", "Magdalena"),
    "cali": ("Cali", "Valle del Cauca"),
    "bucaramanga": ("Bucaramanga", "Santander"),
    "pereira": ("Pereira", "Risaralda"),
    "manizales": ("Manizales", "Caldas"),
    "ibague": ("Ibagué", "Tolima"),
    "villavicencio": ("Villavicencio", "Meta"),
    "neiva": ("Neiva", "Huila"),
    "tunja": ("Tunja", "Boyacá"),
    "monteria": ("Montería", "Córdoba"),
    "pasto": ("Pasto", "Nariño"),
    "cucuta": ("Cúcuta", "Norte de Santander"),
}


def _city_dept(*texts: Any) -> tuple[str | None, str | None]:
    """First known city mentioned in the given texts (checked in order)."""
    for t in texts:
        n = f" {norm(t)} "
        for key, cd in DEPARTMENTS.items():
            if f" {key} " in n:
                return cd
    return None, None


# --------------------------------------------------------------------------------------------
# Usados Renting Colombia (Bancolombia / Renting Colombia) - Salesforce Commerce Cloud
# --------------------------------------------------------------------------------------------

UR_SLUG, UR_NAME = "usados_renting", "Usados Renting Colombia"
UR_SITE = "https://www.usadosrentingcolombia.com"
UR_API = "https://n213mqc9.api.commercecloud.salesforce.com"
UR_ORG, UR_CLIENT, UR_SITE_ID = "f_ecom_blqp_prd", "ed12a681-b742-4247-8881-93cd5d442f9b", "Renting"
UR_FIELDS = (
    "c_REN_line,c_REN_reference,c_REN_model,c_REN_kilometers,c_REN_fuelType,c_REN_transmission,"
    "c_REN_engine,c_REN_categoryRefinement,c_REN_color,c_REN_baseColor,c_REN_cityLocation,c_REN_city,"
    "c_REN_departamentLocation,c_REN_location,c_tabDescription"
)
UR_SELECT = (
    f"(total,hits.(productId,productName,price,image.(link),representedProduct.(id,{UR_FIELDS})))"
)


async def _ur_token(f: Fetcher) -> str | None:
    """SLAS guest login for the public PWA client (PKCE): authorize -> code -> access token."""
    verifier = secrets.token_urlsafe(72)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    redirect = f"{UR_SITE}/callback"
    auth = f"{UR_API}/shopper/auth/v1/organizations/{UR_ORG}/oauth2"
    q = urlencode({
        "redirect_uri": redirect, "response_type": "code", "client_id": UR_CLIENT,
        "hint": "guest", "code_challenge": challenge, "channel_id": UR_SITE_ID,
    })
    try:
        resp = await f.fetch(UR_SLUG, f"{auth}/authorize?{q}")  # 303 -> {redirect}?usid=..&code=..
        if resp is None:
            return None
        qs = parse_qs(urlparse(str(resp.url)).query)
        if "code" not in qs:
            return None
        tok = await _json(f, UR_SLUG, f"{auth}/token", method="POST", data={
            "grant_type": "authorization_code_pkce", "code": qs["code"][0], "usid": qs.get("usid", [""])[0],
            "code_verifier": verifier, "client_id": UR_CLIENT, "redirect_uri": redirect,
            "channel_id": UR_SITE_ID,
        })
        return (tok or {}).get("access_token")
    except Exception:
        return None


def _ur_record(hit: dict[str, Any]) -> dict[str, Any] | None:
    pid = _txt(hit.get("productId"))
    name = _txt(hit.get("productName"))
    if not pid or not name:
        return None
    rep = hit.get("representedProduct") or {}
    parts = [p.strip() for p in name.split(" - ") if p.strip()]
    brand = parts[0] if parts else ""
    model = _txt(rep.get("c_REN_line") or rep.get("c_REN_reference")) or (parts[1] if len(parts) > 1 else "")
    version = _txt(rep.get("c_tabDescription"))
    year = rep.get("c_REN_model") or (parts[2] if len(parts) > 2 else None)
    body = _txt(rep.get("c_REN_categoryRefinement"))
    city_raw = _txt(rep.get("c_REN_cityLocation"))
    city = city_raw.title().replace("D.C", "D.C.").replace("D.C..", "D.C.") if city_raw else None
    dept = _txt(rep.get("c_REN_departamentLocation")) or None
    engine = to_int(rep.get("c_REN_engine"))
    img = (hit.get("image") or {}).get("link")
    return make_record(
        source=UR_SLUG, source_name=UR_NAME, url=f"{UR_SITE}/product/{pid}",
        title=_title(brand, model, version) or name, external_id=pid,
        brand=brand, model=model, version=version, year=year, price=hit.get("price"),
        mileage_km=rep.get("c_REN_kilometers"), condition="usado",
        vehicle_type="moto" if "moto" in body.lower() else "carro",
        transmission=rep.get("c_REN_transmission"), fuel_type=rep.get("c_REN_fuelType"),
        engine=f"{engine} cc" if engine else None,
        color=rep.get("c_REN_color") or rep.get("c_REN_baseColor"),
        city=city, department=dept, seller=UR_NAME, images=[img] if img else [],
    )


async def load_usados_renting(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        token = await _ur_token(f)
        if not token:
            return out
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        base = f"{UR_API}/search/shopper-search/v1/organizations/{UR_ORG}/product-search"
        seen: set[str] = set()
        offset, limit = 0, 200
        for _ in range(MAX_PAGES):
            params = {
                "siteId": UR_SITE_ID, "locale": "es", "currency": "COP", "limit": limit, "offset": offset,
                "refine": ["cgid=root", "price=(1..)"], "expand": "custom_properties,images,prices,represented_products",
                "select": UR_SELECT,
            }
            data = await _json(f, UR_SLUG, f"{base}?{urlencode(params, doseq=True)}", headers=headers)
            hits = (data or {}).get("hits") or []
            if not hits:
                break
            for hit in hits:
                try:
                    rec = _ur_record(hit)
                    if rec and rec["id"] not in seen:
                        seen.add(rec["id"])
                        out.append(rec)
                except Exception:
                    continue
            offset += limit
            if offset >= (to_int((data or {}).get("total")) or 0):
                break
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------------------------
# Autoland - Oracle Commerce Cloud (new + used cars)
# --------------------------------------------------------------------------------------------

AL_SLUG, AL_NAME = "autoland", "Autoland"
AL_BASE = "https://www.autoland.com.co"
AL_FIELDS = ",".join(f"items.{k}" for k in (
    "id", "type", "active", "route", "brand", "displayName", "description", "x_family", "x_modelo",
    "x_version", "x_id_nombre_comercial", "x_agno", "listPrice", "salePrice", "x_precioDeLista",
    "x_kilometraje", "x_cilindrada", "x_combustible", "x_electrico", "x_hibrido", "x_transmision",
    "x_color", "x_Ubicacion_Fisica", "x_Local_Asignacion", "x_publica_web", "x_tipoDeVehiculo",
    "primaryFullImageURL",
    "fullImageURLs",
)) + ",totalResults"
AL_PLACES = (  # dealership names -> city, for cars whose address says "Pronto Disponible"
    ("prado", ("Barranquilla", "Atlántico")), ("via 40", ("Barranquilla", "Atlántico")),
    ("llanogrande", ("Rionegro", "Antioquia")), ("llano grande", ("Rionegro", "Antioquia")),
    ("poblado", ("Medellín", "Antioquia")), ("morato", ("Bogotá D.C.", "Bogotá D.C.")),
    ("lagartos", ("Bogotá D.C.", "Bogotá D.C.")), ("cl 103", ("Bogotá D.C.", "Bogotá D.C.")),
)


def _al_city(ubicacion: Any, local: Any) -> tuple[str | None, str | None]:
    city, dept = _city_dept(ubicacion)
    if city:
        return city, dept
    n = f" {norm(ubicacion)} {norm(local)} "
    for key, cd in AL_PLACES:
        if f" {key} " in n:
            return cd
    return _city_dept(local)


def _al_record(it: dict[str, Any]) -> dict[str, Any] | None:
    typ = str(it.get("type") or "").lower()
    if typ not in ("automovil", "automovil-usado") or it.get("active") is False:
        return None
    used = typ == "automovil-usado"
    if not used and it.get("x_publica_web") is False:  # unpublished new-car versions
        return None
    route = _txt(it.get("route"))
    if not route:
        return None
    brand = _txt(it.get("brand"))
    if used:
        model = _txt(it.get("x_modelo") or it.get("x_family"))
        version = _txt(it.get("x_version")) or _strip_prefix(_txt(it.get("displayName")), model)
    else:
        model = _strip_prefix(_txt(it.get("x_family")), brand) or _txt(it.get("x_family"))
        version = _txt(it.get("description") or it.get("x_id_nombre_comercial") or it.get("x_modelo")
                       or it.get("displayName"))
        version = _strip_prefix(_strip_prefix(version, brand), model)
        if not model:
            model, version = version, ""
    title = _title(brand, model, version)
    if not title:
        return None
    price = next((p for p in (to_int(it.get(k)) for k in ("salePrice", "listPrice", "x_precioDeLista")) if p), None)
    if price and price < 1_000_000:  # placeholder prices like 149 on some new trucks
        price = None
    fuel = _txt(it.get("x_combustible"))
    if it.get("x_electrico") is True:
        fuel = "Eléctrico"
    elif it.get("x_hibrido") is True and "hibrid" not in norm(fuel):
        fuel = "Híbrido"
    cc = to_int(it.get("x_cilindrada"))
    color = _txt(it.get("x_color"))
    city, dept = _al_city(it.get("x_Ubicacion_Fisica"), it.get("x_Local_Asignacion")) if used else (None, None)
    images = [
        u if u.startswith("http") else f"{AL_BASE}{u}"
        for u in [it.get("primaryFullImageURL"), *(it.get("fullImageURLs") or [])]
        if isinstance(u, str) and u.strip()
    ]
    return make_record(
        source=AL_SLUG, source_name=AL_NAME,
        url=route if route.startswith("http") else f"{AL_BASE}/{route.lstrip('/')}",
        title=title, external_id=it.get("id"), brand=brand, model=model, version=version,
        year=it.get("x_agno"), price=price,
        mileage_km=to_int(it.get("x_kilometraje")) if used else 0,
        condition="usado" if used else "nuevo",
        vehicle_type="moto" if "moto" in norm(it.get("x_tipoDeVehiculo")) else "carro",
        transmission=it.get("x_transmision"), fuel_type=fuel, engine=f"{cc} cc" if cc else None,
        color=None if color.isdigit() else color, city=city, department=dept, seller=AL_NAME,
        images=list(dict.fromkeys(images)),
    )


async def load_autoland(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    limit = 250  # OCC maximum
    try:
        for page in range(MAX_PAGES):
            data = await _json(f, AL_SLUG, f"{AL_BASE}/ccstoreui/v1/products?limit={limit}&offset={page * limit}"
                               f"&fields={AL_FIELDS}", headers={"Accept": "application/json"})
            items = (data or {}).get("items") or []
            if not items:
                break
            for it in items:
                try:
                    rec = _al_record(it)
                    if rec and rec["id"] not in seen:
                        seen.add(rec["id"])
                        out.append(rec)
                except Exception:
                    continue
            if len(items) < limit or (page + 1) * limit >= (to_int(data.get("totalResults")) or 0):
                break
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------------------------
# Casatoro Usados - Laravel backend used by usados.casatoro.com (Next.js)
# --------------------------------------------------------------------------------------------

CT_SLUG, CT_NAME = "casatoro", "Casatoro Usados"
CT_API = "https://listadeprecios.casatorousados.com/api/v1/search"
CT_HEADERS = {"Accept": "application/json", "Origin": "https://usados.casatoro.com",
              "Referer": "https://usados.casatoro.com/"}


def _ct_record(v: dict[str, Any]) -> dict[str, Any] | None:
    vslug = _txt(v.get("slug"))
    brand, model, version = _txt(v.get("manufacturer")), _txt(v.get("model")), _txt(v.get("version"))
    title = _title(brand, model, version)
    if not vslug or not title:
        return None
    try:
        feats = json.loads(v["features"]) if isinstance(v.get("features"), str) else (v.get("features") or {})
    except Exception:
        feats = {}
    if not isinstance(feats, dict):
        feats = {}
    body = norm(v.get("type") or v.get("vehicle_type"))
    location = _txt(v.get("location_name"))
    city, dept = _city_dept(v.get("city_cod_name"), location)
    if not city and _txt(v.get("city_cod_name")):
        parts = [p.strip() for p in _txt(v.get("city_cod_name")).split(" - ") if p.strip()]
        city = parts[0].title()
        dept = parts[1].title() if len(parts) > 1 else None
    seller = location if "casatoro" in norm(location) else (f"{CT_NAME} - {location}" if location else CT_NAME)
    images = [v.get("main_image")] + [
        im.get("image") for im in (v.get("images") or []) if isinstance(im, dict)
    ]
    cc = to_int(v.get("cc"))
    return make_record(
        source=CT_SLUG, source_name=CT_NAME, url=f"https://usados.casatoro.com/vehiculo/{vslug}",
        title=title, external_id=v.get("id") or vslug, brand=brand, model=model, version=version,
        year=v.get("year"), price=to_int(str(v.get("sale_price") or "").split(".")[0]),
        mileage_km=v.get("kilometrage"), condition="usado",
        vehicle_type="moto" if "moto" in body else "carro",
        transmission=feats.get("Transmisión") or feats.get("Transmision"),
        fuel_type=feats.get("Combustible"), engine=f"{cc} cc" if cc else None, color=feats.get("Color"),
        city=city, department=dept, seller=seller,
        images=list(dict.fromkeys(u for u in images if isinstance(u, str) and u)),
    )


async def load_casatoro(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(rows: list[Any]) -> None:
        for v in rows:
            try:
                rec = _ct_record(v) if isinstance(v, dict) else None
                if rec and rec["id"] not in seen:
                    seen.add(rec["id"])
                    out.append(rec)
            except Exception:
                continue

    try:
        first = (await _json(f, CT_SLUG, f"{CT_API}?page=1", headers=CT_HEADERS) or {}).get("data") or {}
        add(first.get("data") or [])
        last = min(to_int(first.get("last_page")) or 1, MAX_PAGES)
        sem = asyncio.Semaphore(SEM_SIZE)

        async def page(p: int) -> list[Any]:
            async with sem:
                d = await _json(f, CT_SLUG, f"{CT_API}?page={p}", headers=CT_HEADERS)
            return ((d or {}).get("data") or {}).get("data") or []

        for rows in await asyncio.gather(*(page(p) for p in range(2, last + 1)), return_exceptions=True):
            if isinstance(rows, list):
                add(rows)
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------------------------
# Wcar - Django REST backend used by wcar.co (cars and motos)
# --------------------------------------------------------------------------------------------

WC_SLUG, WC_NAME = "wcar", "Wcar"
WC_API = "https://wcar-backend-163733969300.us-east1.run.app/api"
WC_HEADERS = {"Accept": "application/json", "Content-Type": "application/json",
              "Origin": "https://wcar.co", "Referer": "https://wcar.co/"}


def _wc_record(it: dict[str, Any], sedes: dict[Any, str]) -> dict[str, Any] | None:
    iid = it.get("id")
    car = _txt(it.get("car"))
    if not iid or not car or it.get("active") is False:
        return None
    sub = lambda k, f: _txt((it.get(k) or {}).get(f)) if isinstance(it.get(k), dict) else ""  # noqa: E731
    brand, model, version = sub("brand_car", "brand"), sub("model_car", "model"), sub("version_car", "version")
    body = sub("type", "type") or _txt(it.get("body_type"))
    title = car if not brand or norm(brand) in norm(car) else f"{brand} {car}"
    if model and norm(model) not in norm(title):
        title = _title(brand, model, version or _strip_prefix(car, brand))
    is_moto = "moto" in norm(body) or "moto" in norm(car)

    price = to_int(str(it.get("price") or "").split(".")[0])
    for k in ("clearance_price", "discount_price"):
        p = to_int(str(it.get(k) or "").split(".")[0])
        if p and (not price or p < price):
            price = p
            break

    words = norm(f"{car} {version}").split()
    if {"mt", "mecanico", "mecanica", "manual"} & set(words):
        transmission = "Mecánica"
    elif {"at", "automatico", "automatica", "cvt", "dsg", "tiptronic"} & set(words):
        transmission = "Automática"
    else:
        transmission = {0: "Mecánica", 1: "Automática", 2: "Automática"}.get(it.get("transmission"))
    if is_moto and transmission == "Mecánica" and not {"mt", "mecanico", "mecanica", "manual"} & set(words):
        transmission = None  # the numeric code defaults to 0 for motos; don't invent a gearbox

    engine = None
    raw = str(it.get("engine") or "").replace(",", ".").strip()
    try:
        val = float(raw) if raw else 0.0
        if 0.05 <= val <= 10:
            engine = f"{val:.1f} L"
        elif val >= 50:
            engine = f"{int(round(val))} cc"
    except ValueError:
        engine = raw or None

    city, dept = _city_dept(sedes.get(it.get("sede"), ""))
    if not city and sedes.get(it.get("sede")):
        city = sedes[it.get("sede")]
    fuel = _txt(it.get("fuel_type"))
    images = [it.get("image_first")] + [
        s.get("url") for s in sorted(
            (s for s in (it.get("image_first_srcset") or []) if isinstance(s, dict) and s.get("url")),
            key=lambda s: to_int(s.get("w")) or 0, reverse=True,
        )
    ]
    return make_record(
        source=WC_SLUG, source_name=WC_NAME,
        url=f"https://wcar.co/compra-tu-carro/{slug(body) or 'carro'}/{slug(car)}/{iid}",
        title=title, external_id=iid, brand=brand, model=model, version=version, year=it.get("year"),
        price=price, mileage_km=it.get("mileage"), condition="usado",
        vehicle_type="moto" if is_moto else "carro", transmission=transmission,
        fuel_type=fuel.capitalize() if fuel else None, engine=engine,
        color=sub("color_car", "name"), city=city, department=dept, seller=WC_NAME,
        images=[u for u in dict.fromkeys(images) if isinstance(u, str)],
    )


async def load_wcar(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    sedes: dict[Any, str] = {}
    try:
        for s in await _json(f, WC_SLUG, f"{WC_API}/sedes/", headers={"Accept": "application/json"}) or []:
            if isinstance(s, dict) and s.get("id") is not None:
                sedes[s["id"]] = _txt(s.get("name"))
    except Exception:
        pass

    def add(rows: list[Any]) -> None:
        for it in rows:
            try:
                rec = _wc_record(it, sedes) if isinstance(it, dict) else None
                if rec and rec["id"] not in seen:
                    seen.add(rec["id"])
                    out.append(rec)
            except Exception:
                continue

    async def page(p: int) -> list[Any]:
        d = await _json(f, WC_SLUG, f"{WC_API}/filter-cars/?page={p}", method="POST", json_body={},
                        headers=WC_HEADERS)
        return (d or {}).get("results") or [] if isinstance(d, dict) else []

    try:
        first = await _json(f, WC_SLUG, f"{WC_API}/filter-cars/?page=1", method="POST", json_body={},
                            headers=WC_HEADERS)
        if not isinstance(first, dict):
            return out
        add(first.get("results") or [])
        last = min(to_int(first.get("num_pages")) or 1, MAX_PAGES)
        sem = asyncio.Semaphore(SEM_SIZE)

        async def limited(p: int) -> list[Any]:
            async with sem:
                return await page(p)

        for rows in await asyncio.gather(*(limited(p) for p in range(2, last + 1)), return_exceptions=True):
            if isinstance(rows, list):
                add(rows)
    except Exception:
        pass
    return out


LOADERS: dict[str, tuple[str, Callable[[Fetcher], Awaitable[list[dict]]]]] = {
    UR_SLUG: (UR_NAME, load_usados_renting),
    AL_SLUG: (AL_NAME, load_autoland),
    CT_SLUG: (CT_NAME, load_casatoro),
    WC_SLUG: (WC_NAME, load_wcar),
}
