"""
Inventory loaders, group 3: Carmax Colombia, Automax, Los Coches (used), Autoniza Seminuevos.

Automarcali (usadosautomarcali.com.co) sends only the leaf TLS certificate (no RapidSSL
intermediate), so verified requests fail with curl error 60. Its public, read-only listings are
fetched with verify=False for that source only.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from datetime import date
from typing import Any
from urllib.parse import urlencode

from ..core import Fetcher, make_record, norm, to_int

MAX_PAGES = 60

MULTI_WORD_BRANDS = (
    "mercedes benz", "land rover", "alfa romeo", "great wall", "aston martin", "rolls royce",
    "dongfeng forthing", "range rover",
)

CITY_DEPT = {
    "bogota": ("Bogotá", "Bogotá D.C."),
    "chia": ("Chía", "Cundinamarca"),
    "medellin": ("Medellín", "Antioquia"),
    "envigado": ("Envigado", "Antioquia"),
    "sabaneta": ("Sabaneta", "Antioquia"),
    "itagui": ("Itagüí", "Antioquia"),
    "rionegro": ("Rionegro", "Antioquia"),
    "llanogrande": ("Rionegro", "Antioquia"),
    "cali": ("Cali", "Valle del Cauca"),
    "pereira": ("Pereira", "Risaralda"),
    "dosquebradas": ("Dosquebradas", "Risaralda"),
    "manizales": ("Manizales", "Caldas"),
    "armenia": ("Armenia", "Quindío"),
    "ibague": ("Ibagué", "Tolima"),
    "neiva": ("Neiva", "Huila"),
    "villavicencio": ("Villavicencio", "Meta"),
    "bucaramanga": ("Bucaramanga", "Santander"),
    "barranquilla": ("Barranquilla", "Atlántico"),
    "cartagena": ("Cartagena", "Bolívar"),
    "tunja": ("Tunja", "Boyacá"),
    "pasto": ("Pasto", "Nariño"),
}


# ----------------------------------------------------------------------------- helpers

def _text(raw: Any) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(str(raw or "")))
    return " ".join(html.unescape(s).split())


def _price(raw: Any) -> int | None:
    p = to_int(raw)
    return p if p and p >= 1_000_000 else None  # "$97" placeholders, monthly fees, etc.


def _city_dept(raw: Any, default: tuple[str | None, str | None] = (None, None)) -> tuple[str | None, str | None]:
    n = norm(raw)
    for key, val in CITY_DEPT.items():
        if key in n.split() or (key in n and len(key) > 5):
            return val
    if n:
        return _text(raw).title(), None
    return default


def _split_brand(title: str) -> tuple[str | None, str | None]:
    """First word(s) of a "BRAND MODEL VERSION" title -> (brand, model)."""
    words = _text(title).split()
    if not words:
        return None, None
    n2 = norm(" ".join(words[:2]))
    if n2 in MULTI_WORD_BRANDS and len(words) > 2:
        return " ".join(words[:2]), words[2]
    if "-" in words[0] and norm(words[0]) in MULTI_WORD_BRANDS:  # Mercedes-Benz
        return words[0], words[1] if len(words) > 1 else None
    return words[0], words[1] if len(words) > 1 else None


def _with_brand(title: str, brand: str | None) -> str:
    """Make sure the title starts with the brand so "mazda 3" style searches match it."""
    if brand and norm(brand) not in norm(title):
        return f"{brand} {title}"
    return title


def _with_year(title: str, year: int | None) -> str:
    if year and str(year) not in title:
        return f"{title} {year}"
    return title


def _json(resp) -> Any:
    try:
        return resp.json()
    except Exception:
        try:
            return json.loads(resp.content.decode("utf-8-sig", "ignore"))
        except Exception:
            return None


def _max_page(page_html: str, pattern: str) -> int:
    nums = [int(n) for n in re.findall(pattern, page_html)]
    return min(max(nums), MAX_PAGES) if nums else 1


# ----------------------------------------------------------------------------- Carmax Colombia

CARMAX = "carmax_colombia"
CARMAX_NAME = "Carmax Colombia"
CARMAX_LIST = "https://www.carmaxcolombia.com.co/cars/"


def _carmax_param(block: str, key: str) -> str | None:
    m = re.search(
        rf'sc_cars_item_param_{key}".*?<span class="sc_cars_item_param_text">([^<]*)</span>', block, re.S
    )
    return _text(m.group(1)) or None if m else None


def _carmax_cards(page_html: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    parts = re.split(r'<div data-post-id="(\d+)" class="sc_cars_item\b', page_html)
    for i in range(1, len(parts) - 1, 2):
        try:
            ext_id, block = parts[i], parts[i + 1].split('<div class="sc_item_pagination')[0]
            m = re.search(r'<h5 class="sc_cars_item_title[^>]*>\s*<a href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not m:
                continue
            url, title = m.group(1).strip(), _text(m.group(2))
            if not url.startswith("http") or not title:
                continue
            m_price = re.search(r'<span class="cars_price_data[^"]*">([^<]+)</span>', block)
            m_year = re.search(r'<span class="sc_cars_item_produced">\s*(\d{4})\s*</span>', block)
            year = int(m_year.group(1)) if m_year else None
            km = to_int(_carmax_param(block, "mileage"))
            brand, model = _split_brand(title)
            engine = _carmax_param(block, "engine")
            m_cc = re.search(r"\b(\d{3,4})\s*CC\b", title, re.I)
            if not engine and m_cc:
                engine = f"{m_cc.group(1)} cc"
            imgs = re.findall(r"https://www\.carmaxcolombia\.com\.co/wp-content/uploads/[^\s\"'<>,]+", block)
            full = [u for u in imgs if not re.search(r"-\d+x\d+\.\w+$", u)]
            images = list(dict.fromkeys(full + [u for u in imgs if "-840x" in u]))
            out.append(make_record(
                source=CARMAX, source_name=CARMAX_NAME, url=url, title=_with_year(title, year),
                external_id=ext_id, brand=brand, model=model, year=year,
                price=_price(m_price.group(1) if m_price else None), mileage_km=km,
                condition="nuevo" if km == 0 else "usado", vehicle_type="carro",
                transmission=_carmax_param(block, "transmission"), fuel_type=_carmax_param(block, "fuel"),
                engine=engine, city="Bogotá", department="Bogotá D.C.", seller=CARMAX_NAME, images=images,
            ))
        except Exception:
            continue
    return out


async def load_carmax(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        resp = await f.fetch(CARMAX, CARMAX_LIST)
        if not resp:
            return out
        out.extend(_carmax_cards(resp.text))
        last = _max_page(resp.text, r"/cars/page/(\d+)/")

        async def page(n: int) -> list[dict[str, Any]]:
            try:
                r = await f.fetch(CARMAX, f"{CARMAX_LIST}page/{n}/")
                return _carmax_cards(r.text) if r else []
            except Exception:
                return []

        for recs in await asyncio.gather(*(page(n) for n in range(2, last + 1))):
            out.extend(recs)
    except Exception:
        pass
    return list({r["url"]: r for r in out}.values())


# ----------------------------------------------------------------------------- Automax

AUTOMAX = "automax"
AUTOMAX_NAME = "Automax"
AUTOMAX_AJAX = "https://automax.com.co/wp-content/themes/astra-child/custom-functions/ajax/ajax_get_vehiculos.php"
AUTOMAX_HEADERS = {
    "Referer": "https://automax.com.co/nuestros-carros-usados/",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}


def _automax_record(v: dict[str, Any]) -> dict[str, Any] | None:
    title = _text(v.get("usad_nombre") or v.get("nombre"))
    if not title:
        return None
    usad_id = v.get("usad_id")
    url = str(v.get("usad_wordpressurl") or "").strip()
    if url.startswith("/"):
        url = "https://automax.com.co" + url
    if not url.startswith("http"):
        if not usad_id:
            return None
        url = f"https://automax.com.co/carros-usados/{re.sub(r'[^A-Za-z0-9]+', '-', title).strip('-')}-{usad_id}/"
    brand = _text(v.get("marc_nombre")) or _split_brand(title)[0]
    model = _text(v.get("line_nombre")) or None
    year = to_int(v.get("usad_ano"))
    title = _with_year(_with_brand(title, brand), year)
    km = to_int(v.get("usad_km"))
    m_disp = re.search(r"\b(\d\.\d)\b", title)
    city, dept = _city_dept(v.get("ciud_nombre"), ("Medellín", "Antioquia"))
    img = str(v.get("usad_imagen") or "")
    return make_record(
        source=AUTOMAX, source_name=AUTOMAX_NAME, url=url, title=title,
        external_id=usad_id or v.get("usad_placa"), brand=brand, model=model, year=year,
        price=_price(v.get("usad_precio")), mileage_km=km, condition="nuevo" if km == 0 else "usado",
        vehicle_type="carro", transmission=v.get("tran_nombre"), fuel_type=v.get("tico_nombre"),
        engine=m_disp.group(1) if m_disp else None, city=city, department=dept, seller=AUTOMAX_NAME,
        images=[img] if img.startswith("http") else [],
    )


async def load_automax(f: Fetcher) -> list[dict[str, Any]]:
    async def page(n: int) -> dict[str, Any] | None:
        try:
            qs = urlencode({"consulta": "[]", "pagina": n, "ordenar_resultados": "ASC", "termino": ""})
            r = await f.fetch(AUTOMAX, f"{AUTOMAX_AJAX}?{qs}", headers=AUTOMAX_HEADERS)
            data = _json(r) if r else None
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def vehicles(data: dict[str, Any] | None) -> list[dict[str, Any]]:
        veh = (data or {}).get("vehiculos")
        if isinstance(veh, dict):
            veh = list(veh.values())
        return [v for v in veh or [] if isinstance(v, dict)]

    raw: list[dict[str, Any]] = []
    first = await page(1)
    batch = vehicles(first)
    raw.extend(batch)
    per_page = len(batch) or 12
    total = to_int((first or {}).get("total_vehiculos")) or 0
    if batch:
        last = min(MAX_PAGES, -(-total // per_page)) if total else MAX_PAGES
        if total:
            for data in await asyncio.gather(*(page(n) for n in range(2, last + 1))):
                raw.extend(vehicles(data))
        else:  # unknown total: walk until an empty page
            for n in range(2, last + 1):
                b = vehicles(await page(n))
                if not b:
                    break
                raw.extend(b)

    out: list[dict[str, Any]] = []
    for v in raw:
        try:
            rec = _automax_record(v)
            if rec:
                out.append(rec)
        except Exception:
            continue
    return list({r["url"]: r for r in out}.values())


# ----------------------------------------------------------------------------- Los Coches (used)

LOSCOCHES = "loscoches"
LOSCOCHES_NAME = "Los Coches"
LOSCOCHES_API = "https://www.loscoches.com/wp-json/wp/v2/car-dealer"
PLATE_RE = re.compile(r"\b[A-Z]{3}\s?\d{2}[0-9A-Z]\b")


def _loscoches_record(item: dict[str, Any]) -> dict[str, Any] | None:
    acf = item.get("ACF") if isinstance(item.get("ACF"), dict) else item.get("acf")
    acf = acf if isinstance(acf, dict) else {}
    url = str(item.get("link") or "").strip()
    raw_title = _text((item.get("title") or {}).get("rendered"))
    if not url.startswith("http") or not raw_title:
        return None
    plate = PLATE_RE.search(raw_title.upper())
    title = " ".join((raw_title[: plate.start()] + raw_title[plate.end():]).split()) if plate else raw_title
    title = title or raw_title
    brand = _text(acf.get("brand")) or _split_brand(title)[0]
    # ACF "model" is sometimes "XC60 2.0 PLUS T8 ..." or "Tera MT ComfortLINE": keep its first word.
    model = (_text(acf.get("model")).split() or [None])[0]
    year = to_int(acf.get("year"))
    title = _with_year(_with_brand(title, brand), year)
    if model and norm(model) not in norm(title).split() and norm(model).replace(" ", "") not in norm(title).replace(" ", ""):
        title = f"{model} {title}"
    km = to_int(acf.get("km"))
    cond = norm(acf.get("conditions"))
    condition = "nuevo" if cond == "nuevo" or km == 0 else "usado"
    cities = acf.get("city")
    cities = cities if isinstance(cities, list) else [cities]
    city, dept = None, None
    for c in reversed([c for c in cities if c]):
        city, dept = _city_dept(c)
        if dept:
            break
    images = [acf.get("featured_media")] + list(acf.get("otras_fotografias") or [])
    images = [u for u in images if isinstance(u, str) and u.startswith("http")]
    vtype = "moto" if "moto" in norm(f"{acf.get('tipo')} {acf.get('type')} {acf.get('category')}") else "carro"
    return make_record(
        source=LOSCOCHES, source_name=LOSCOCHES_NAME, url=url, title=title,
        external_id=item.get("id"), brand=brand, model=model, year=year, price=_price(acf.get("price")),
        mileage_km=km, condition=condition, vehicle_type=vtype, transmission=acf.get("gearbox"),
        fuel_type=acf.get("fuel_type"), engine=acf.get("color_exterior_copy3") or acf.get("cilindraje"),
        color=acf.get("exterior_color"), city=city, department=dept, seller=LOSCOCHES_NAME,
        images=list(dict.fromkeys(images)), published_at=item.get("date"),
    )


async def load_loscoches(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    per_page = 100
    for n in range(1, MAX_PAGES + 1):
        try:
            qs = urlencode({"per_page": per_page, "page": n, "_fields": "id,date,link,title,ACF,acf"})
            r = await f.fetch(LOSCOCHES, f"{LOSCOCHES_API}?{qs}")
            items = _json(r) if r else None
            if not isinstance(items, list) or not items:
                break
            for it in items:
                try:
                    rec = _loscoches_record(it) if isinstance(it, dict) else None
                    if rec:
                        out.append(rec)
                except Exception:
                    continue
            total_pages = to_int(r.headers.get("x-wp-totalpages")) or 0
            if len(items) < per_page or (total_pages and n >= total_pages):
                break
        except Exception:
            break
    return list({r["url"]: r for r in out}.values())


# ----------------------------------------------------------------------------- Autoniza Seminuevos

AUTONIZA = "autoniza"
AUTONIZA_NAME = "Autoniza Seminuevos"
AUTONIZA_BASE = "https://seminuevos.autoniza.com"
TWO_WORD_MODELS = {"grand", "clase", "serie", "range", "new", "rav", "cx", "mx", "t"}


def _autoniza_meta(block: str, label: str) -> str | None:
    m = re.search(
        rf'<div class="name">\s*{label}\s*</div>\s*</div>\s*<div class="value[^"]*">\s*([^<]*?)\s*</div>',
        block, re.I | re.S,
    )
    return _text(m.group(1)) or None if m else None


def _autoniza_cards(page_html: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in re.split(r'<div class="listing-list-loop\b', page_html)[1:]:
        try:
            m = re.search(r'<div class="title[^>]*>\s*<a href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not m:
                continue
            url, short = m.group(1).strip(), _text(m.group(2))
            if not url.startswith("http") or not short:
                continue
            # The card title is "Brand Version Year" (no model); the image alt has "PLATE Brand Model ...".
            m_year = re.search(r"\b((?:19|20)\d{2})\.?$", short)
            year = int(m_year.group(1)) if m_year else None
            brand, _ = _split_brand(short)
            m_alt = re.search(r'alt="([^"]+)"', block)
            alt = _text(m_alt.group(1)) if m_alt else ""
            plate = re.match(r"^([A-Z]{3}\d{2}[0-9A-Z])\s+(.+)$", alt, re.I)
            full = plate.group(2) if plate else alt
            full = re.sub(r"\s*\|\s*", " ", full)
            full = re.sub(r"\bmodelo:?\s*(?=(?:19|20)\d{2}\b)", "", full, flags=re.I).strip() or short
            title = _with_year(_with_brand(full, brand), year)
            rest = title.split()
            nb = len((brand or "").replace("-", " ").split())
            if brand and norm(" ".join(rest[:nb])) == norm(brand):
                rest = rest[nb:]
            model = None
            if rest:
                model = " ".join(rest[:2]) if norm(rest[0]) in TWO_WORD_MODELS and len(rest) > 1 else rest[0]
            m_price = re.search(r'<div class="normal-price">.*?<span class="heading-font">\s*([^<]+?)\s*</span>', block, re.S)
            if not m_price:
                m_price = re.search(r'<span class="heading-font">\s*(\$[\d\.,\s]+)\s*</span>', block)
            km = to_int(_autoniza_meta(block, "Kilometraje"))
            imgs = re.findall(r'data-src="(https://seminuevos\.autoniza\.com/wp-content/uploads/[^"]+)"', block)
            images = list(dict.fromkeys(re.sub(r"-\d+x\d+(?=\.\w+$)", "", u) for u in imgs))
            out.append(make_record(
                source=AUTONIZA, source_name=AUTONIZA_NAME, url=url, title=title,
                external_id=url.rstrip("/").rsplit("/", 1)[-1], brand=brand, model=model, year=year,
                price=_price(m_price.group(1) if m_price else None), mileage_km=km,
                condition="nuevo" if km == 0 else "usado", vehicle_type="carro",
                transmission=_autoniza_meta(block, "Transmisi[oó]n"),
                fuel_type=_autoniza_meta(block, "Combustible"), engine=_autoniza_meta(block, "Motor"),
                city="Bogotá", department="Bogotá D.C.", seller=AUTONIZA_NAME, images=images,
            ))
        except Exception:
            continue
    return out


async def load_autoniza(f: Fetcher) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        # The Motors theme honours posts_per_page: the whole inventory comes in one request.
        r = await f.fetch(AUTONIZA, f"{AUTONIZA_BASE}/listings/?posts_per_page=500")
        if r:
            out.extend(_autoniza_cards(r.text))
        if not out:  # fallback: classic pagination
            for n in range(1, MAX_PAGES + 1):
                url = f"{AUTONIZA_BASE}/listings/" if n == 1 else f"{AUTONIZA_BASE}/listings/page/{n}/"
                r = await f.fetch(AUTONIZA, url)
                recs = _autoniza_cards(r.text) if r else []
                if not recs:
                    break
                out.extend(recs)
    except Exception:
        pass
    return list({r["url"]: r for r in out}.values())


# ----------------------------------------------------------------------------- Automarcali (not registered)

AUTOMARCALI = "automarcali"
AUTOMARCALI_NAME = "Automarcali Usados"
AUTOMARCALI_BASE = "https://www.usadosautomarcali.com.co"
KNOWN_BRANDS = {
    "audi", "bmw", "byd", "chevrolet", "citroen", "fiat", "ford", "honda", "hyundai", "jeep", "kia", "mazda",
    "mercedes", "mg", "mitsubishi", "nissan", "peugeot", "renault", "seat", "subaru", "suzuki", "toyota",
    "volkswagen", "volvo", "jac", "dfsk", "chery", "ssangyong", "dodge", "ram", "mini", "cupra", "jetour",
}


def _automarcali_title(raw: str) -> str:
    t = _text(raw).split("|")[0]
    t = re.sub(r"\[[^\]]*\]|\(\d\)", " ", t)  # "ONIX [2]", "ESCAPE(4)" generation markers
    return " ".join(t.split())


def _automarcali_year(content: str) -> int | None:
    """Year from the REST description prose ("El Chevrolet Onix RS modelo 2023 es ...")."""
    head = _text(content)[:400]
    m = re.search(r"\b(?:modelo|año)\s*:?\s*((?:19|20)\d{2})\b", head, re.I)
    if m:
        return int(m.group(1))
    limit = date.today().year + 1
    years = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", head) if 1980 <= int(y) <= limit]
    return max(years) if years else None  # max(): "Peugeot 2008 GT Line 2021" -> 2021


def _automarcali_cards(page_html: str) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for m in re.finditer(r'<article class="([^"]*\blisting-item\b[^"]*)"(.*?)</article>', page_html, re.S):
        try:
            classes, block = m.group(1), m.group(0)
            m_t = re.search(r'<h2 class="listing-title"><a href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not m_t:
                continue
            cls = {k: v for k, v in re.findall(r"\blisting_(\w+?)-([\w-]+)", classes)}
            m_id = re.search(r"\bpost-(\d+)\b", classes)
            m_imgs = re.search(r'data-images="([^"]+)"', block)
            try:
                images = json.loads(html.unescape(m_imgs.group(1))) if m_imgs else []
            except Exception:
                images = []

            def meta(key: str) -> str | None:
                mm = re.search(rf'class="listing-meta[^"]*\b{key}\b[^"]*">.*?<span class="value-suffix">(.*?)</span>', block, re.S)
                return _text(mm.group(1)) or None if mm else None

            m_p = re.search(r'<span class="price-text">([^<]+)</span>', block)
            cards.append({
                "id": m_id.group(1) if m_id else None, "url": m_t.group(1).strip(), "raw_title": m_t.group(2),
                "price": m_p.group(1) if m_p else None, "km": meta("mileage"), "fuel": meta("fuel_type"),
                "transmission": meta("transmission"), "classes": cls,
                "images": [re.sub(r"-\d+x\d+(?=\.\w+$)", "", u) for u in images if isinstance(u, str)],
            })
        except Exception:
            continue
    return cards


async def load_automarcali(f: Fetcher) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    years: dict[str, int | None] = {}
    try:
        qs = urlencode({"per_page": 100, "_fields": "id,link,content"})
        r = await f.fetch(AUTOMARCALI, f"{AUTOMARCALI_BASE}/wp-json/wp/v2/listing?{qs}", verify=False)
        for it in (_json(r) if r else None) or []:
            if isinstance(it, dict):
                years[str(it.get("id"))] = _automarcali_year((it.get("content") or {}).get("rendered"))
    except Exception:
        pass
    for n in range(1, MAX_PAGES + 1):
        try:
            url = f"{AUTOMARCALI_BASE}/?post_type=listing" if n == 1 else f"{AUTOMARCALI_BASE}/page/{n}/?post_type=listing"
            r = await f.fetch(AUTOMARCALI, url, verify=False)
            batch = _automarcali_cards(r.text) if r else []
            new = [c for c in batch if c["url"] not in {x["url"] for x in cards}]
            if not new:
                break
            cards.extend(new)
        except Exception:
            break

    out: list[dict[str, Any]] = []
    for c in cards:
        try:
            title = _automarcali_title(c["raw_title"])
            if not title or not c["url"].startswith("http"):
                continue
            cls = c["classes"]
            brand = cls.get("make", "").replace("-", " ").title() or _split_brand(title)[0]
            first = norm(title).split()[:2]
            if norm(brand) not in norm(title) and any(w in KNOWN_BRANDS for w in first):
                brand = next(w for w in first if w in KNOWN_BRANDS).title()  # site tagged "Audi" on a HYUNDAI
            title = _with_brand(title, brand)
            nb = len(brand.split())
            words = title.split()
            model = words[nb] if len(words) > nb else None
            year = years.get(str(c["id"]))
            km = to_int(c["km"])
            m_cc = re.search(r"\b(\d{3,4})\s*CC\b|\b(\d\.\d)\s*(?:CC|T|TD|TSI|L)?\b", title, re.I)
            engine = (f"{m_cc.group(1)} cc" if m_cc.group(1) else m_cc.group(2)) if m_cc else None
            out.append(make_record(
                source=AUTOMARCALI, source_name=AUTOMARCALI_NAME, url=c["url"], title=_with_year(title, year),
                external_id=c["id"], brand=brand, model=model, year=year, price=_price(c["price"]),
                mileage_km=km, condition="nuevo" if km == 0 else "usado",
                vehicle_type="moto" if "moto" in cls.get("category", "") else "carro",
                transmission=c["transmission"], fuel_type=c["fuel"], engine=engine,
                color=cls.get("color", "").replace("-", " ").title() or None,
                city="Cali", department="Valle del Cauca", seller=AUTOMARCALI_NAME, images=c["images"],
            ))
        except Exception:
            continue
    return out


LOADERS = {
    CARMAX: (CARMAX_NAME, load_carmax),
    AUTOMAX: (AUTOMAX_NAME, load_automax),
    LOSCOCHES: (LOSCOCHES_NAME, load_loscoches),
    AUTONIZA: (AUTONIZA_NAME, load_autoniza),
    AUTOMARCALI: (AUTOMARCALI_NAME, load_automarcali),
}
