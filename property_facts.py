"""What kind of property is at an address (build order #250).

Mario wanted a short line for every property, like "Single family · 4 bed /
3 bath · 1,900 sq ft · built 1985" or, for commercial, "Retail building ·
3,000 sq ft · built 1990" -- on Contact List members, in the Contact List CSV
download and in Skip Trace results.

Two sources, both free, no account, plain HTTP (no browser):

* Miami-Dade: the county Property Appraiser's own public JSON service, the
  one its Property Search page calls (apps.miamidadepa.gov, no Cloudflare
  check). GetAddress finds the folio for an address, GetPropertySearchByFolio
  returns the full record (use code, beds, baths, living area, year built).
* Monroe (the Keys): Monroe's Property Appraiser site sits behind Cloudflare,
  so the Keys come from `monroe_parcels.csv.gz`, a slim extract of the Florida
  Department of Revenue's 2026 tax roll for Monroe (NAL54F202602). It has the
  use code, living area, year built and unit count, but NO bedroom/bathroom
  counts -- the state roll doesn't carry them. Rebuilt by hand once a year if
  it's ever wanted fresher (columns: addr, zip, dor, yr, sqft, bldgs, units,
  land, alt, city).

Never raises for a property that simply isn't found (returns a dict with
`found: False` and a reason); raises `PropertyLookupError` only when the
county service itself can't be reached, so callers can retry later instead of
recording "not found".
"""

import csv
import gzip
import io
import re
import threading
from pathlib import Path

import requests

PA_SERVICE_URL = "https://apps.miamidadepa.gov/PApublicServiceProxy/PaServicesProxy.ashx"
MONROE_FILE = Path(__file__).parent / "monroe_parcels.csv.gz"

_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*"}


class PropertyLookupError(RuntimeError):
    """The county service couldn't be reached / answered with an error."""


# ---------------------------------------------------------------------------
# Florida DOR land-use codes -> plain words
# ---------------------------------------------------------------------------

USE_LABELS = {
    0: "Vacant residential land", 1: "Single family", 2: "Mobile home",
    3: "Multi-family (10+ units)", 4: "Condo", 5: "Co-op", 6: "Retirement home",
    7: "Residential", 8: "Multi-family (2-9 units)", 9: "Residential common area",
    10: "Vacant commercial land", 11: "Retail building", 12: "Store/office mixed use",
    13: "Department store", 14: "Supermarket", 15: "Regional shopping center",
    16: "Shopping center", 17: "Office building", 18: "Office building (multi-story)",
    19: "Professional/medical office", 20: "Airport / marina", 21: "Restaurant",
    22: "Drive-in restaurant", 23: "Bank", 24: "Insurance office", 25: "Service/repair shop",
    26: "Service station", 27: "Auto sales/repair", 28: "Parking lot / mobile home park",
    29: "Wholesale outlet", 30: "Florist / greenhouse", 31: "Drive-in theater",
    32: "Theater / auditorium", 33: "Bar / nightclub", 34: "Bowling / skating / arena",
    35: "Tourist attraction", 36: "Camp", 37: "Race track", 38: "Golf course",
    39: "Hotel / motel",
    40: "Vacant industrial land", 41: "Light manufacturing", 42: "Heavy industrial",
    43: "Lumber yard", 44: "Packing plant", 45: "Cannery / bottler", 46: "Food processing",
    47: "Mineral processing", 48: "Warehouse", 49: "Open storage",
    50: "Improved agricultural", 51: "Cropland", 52: "Cropland", 53: "Cropland",
    54: "Timberland", 55: "Timberland", 56: "Timberland", 57: "Timberland",
    58: "Timberland", 59: "Timberland", 60: "Grazing land", 61: "Grazing land",
    62: "Grazing land", 63: "Grazing land", 64: "Grazing land", 65: "Grazing land",
    66: "Orchard / groves", 67: "Poultry / fish farm", 68: "Dairy / feed lot",
    69: "Nursery / ornamentals",
    70: "Vacant institutional land", 71: "Church", 72: "Private school",
    73: "Private hospital", 74: "Home for the aged", 75: "Non-profit / charity",
    76: "Mortuary / cemetery", 77: "Club / lodge / union hall", 78: "Rest home",
    79: "Cultural organization",
    80: "Vacant government land", 81: "Military", 82: "Government park / forest",
    83: "Public school", 84: "College", 85: "Public hospital", 86: "County property",
    87: "State property", 88: "Federal property", 89: "City property",
    90: "Leasehold interest", 91: "Utility", 92: "Mining", 93: "Subsurface rights",
    94: "Right-of-way", 95: "Submerged land", 96: "Waste land", 97: "Recreation / park land",
    98: "Centrally assessed", 99: "Acreage (not agricultural)",
}

LAND_CODES = {0, 10, 40, 70, 80, 95, 96, 99}
RESIDENTIAL_CODES = {1, 2, 3, 4, 5, 6, 7, 8}


def use_code_number(code) -> int | None:
    """'0101' (Miami-Dade, 4 digits: use + subtype) -> 1; '001' (state roll) -> 1."""
    s = re.sub(r"\D", "", str(code or ""))
    if not s:
        return None
    if len(s) >= 4:
        return int(s[:2])
    return int(s) % 100


def kind_for(code_num) -> str:
    if code_num is None:
        return "unknown"
    if code_num in LAND_CODES:
        return "land"
    if code_num in RESIDENTIAL_CODES or code_num == 9:
        return "residential"
    if 10 <= code_num <= 39:
        return "commercial"
    if 40 <= code_num <= 49:
        return "industrial"
    if 50 <= code_num <= 69:
        return "agricultural"
    if 70 <= code_num <= 79:
        return "institutional"
    if 80 <= code_num <= 89:
        return "government"
    return "other"


def _num(v):
    try:
        n = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if n != n or n <= 0:  # NaN, 0, -1 ("unknown")
        return None
    return int(n) if n == int(n) else n


def _fmt_int(n) -> str:
    return f"{int(round(n)):,}"


def _baths_text(full, half) -> str:
    full = int(full or 0)
    half = int(half or 0)
    if not full and not half:
        return ""
    if half:
        return f"{full}.5" if half == 1 else f"{full} full + {half} half"
    return str(full)


def describe(f: dict) -> str:
    """One readable line from a facts dict."""
    if not f or not f.get("found"):
        return ""
    label = f.get("use_label") or "Property"
    if f.get("condo") and "condo" not in label.lower() and f.get("kind") != "residential":
        label = f"{label} (condo unit)"
    parts = [label]
    kind = f.get("kind")
    if kind == "residential":
        beds = f.get("beds")
        baths = _baths_text(f.get("baths"), f.get("half_baths"))
        if beds or baths:
            parts.append(f"{beds or 0} bed / {baths or 0} bath")
    if f.get("units") and f["units"] > 1:
        parts.append(f"{_fmt_int(f['units'])} units")
    if f.get("sqft"):
        parts.append(f"{_fmt_int(f['sqft'])} sq ft")
    if f.get("year_built"):
        parts.append(f"built {f['year_built']}")
    if kind == "land" or (not f.get("sqft") and f.get("lot_sqft")):
        lot = f.get("lot_sqft")
        if lot:
            parts.append(f"{lot / 43560:.2f} acres" if lot >= 21780 else f"{_fmt_int(lot)} sq ft lot")
    if f.get("buildings") and f["buildings"] > 1:
        parts.append(f"{f['buildings']} buildings")
    return " · ".join(parts)


def facts_from_parts(use_text="", beds=None, baths=None, sqft=None, year_built=None, units=None) -> dict:
    """Builds facts from loose values (e.g. columns already in a Skip Trace CSV)."""
    f = {"found": True, "source": "file", "use_label": (use_text or "").strip().title() or "Property",
         "kind": "unknown", "beds": _num(beds), "sqft": _num(sqft), "units": _num(units)}
    b = _num(baths)
    if b:
        f["baths"] = int(b)
        f["half_baths"] = 1 if b - int(b) >= 0.5 else 0
    yr = _num(year_built)
    if yr and 1800 < yr < 2100:
        f["year_built"] = int(yr)
    lt = (use_text or "").lower()
    if f["beds"] or f.get("baths") or any(w in lt for w in ("single", "family", "condo", "residential", "townhouse", "duplex", "home")):
        f["kind"] = "residential"
    elif any(w in lt for w in ("vacant", "land", "lot")):
        f["kind"] = "land"
    elif lt:
        f["kind"] = "commercial"
    f["summary"] = describe(f)
    return f


# ---------------------------------------------------------------------------
# Address helpers
# ---------------------------------------------------------------------------

KEYS_ZIPS = {"33001", "33036", "33037", "33040", "33041", "33042", "33043", "33044",
             "33045", "33050", "33051", "33052", "33070"}
KEYS_TOWNS = ("KEY WEST", "KEY LARGO", "MARATHON", "ISLAMORADA", "TAVERNIER", "BIG PINE",
              "SUMMERLAND", "CUDJOE", "RAMROD", "LITTLE TORCH", "SUGARLOAF", "STOCK ISLAND",
              "PLANTATION KEY", "DUCK KEY", "LAYTON", "LONG KEY", "OCEAN REEF", "NO NAME KEY",
              "CONCH KEY", "GRASSY KEY", "KEY COLONY", "BAY POINT", "ROCKLAND KEY", "BIG COPPITT")

_UNIT_RE = re.compile(r"(?:\s+|,\s*)(?:#\s*|(?:APT|APARTMENT|UNIT|STE|SUITE|NO)\.?\s*#?\s*)([A-Z0-9-]+)\s*$", re.I)


def split_address(address: str, zip_code: str = "") -> dict:
    """'1000 Brickell Ave #1A, Miami, FL 33131' -> street/unit/zip/city."""
    raw = (address or "").replace("\n", ", ").strip()
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    street = parts[0] if parts else ""
    rest = " ".join(parts[1:])
    zip5 = re.sub(r"\D", "", zip_code or "")[:5]
    if not zip5:
        m = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", raw)
        if m and (rest or not re.match(r"^\s*\d{5}\b", raw)):
            zip5 = m.group(1)
    street = re.sub(r"\(.*?\)", " ", street)
    street = re.sub(r"\b(\d+)\.0\b", r"\1", street)
    unit = ""
    m = _UNIT_RE.search(street)
    if m:
        unit = m.group(1)
        street = street[:m.start()].strip()
    street = re.sub(r"\s+", " ", re.sub(r"[^\w\s/-]", " ", street)).strip()
    city = ""
    if len(parts) > 1:
        city = re.sub(r"\b(FL|FLORIDA)\b.*$", "", parts[1], flags=re.I).strip()
    return {"street": street, "unit": unit, "zip": zip5, "city": city}


def is_keys(address: str, zip_code: str = "") -> bool:
    a = split_address(address, zip_code)
    if a["zip"]:
        return a["zip"] in KEYS_ZIPS
    up = (address or "").upper()
    city_part = " ".join(p for p in up.split(",")[1:])
    return "OVERSEAS H" in up or any(t in city_part for t in KEYS_TOWNS)


def _norm_unit(u: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (u or "").upper()).lstrip("0")


def _house_no(street: str) -> str:
    m = re.match(r"\s*(\d+)", street or "")
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# Miami-Dade (live)
# ---------------------------------------------------------------------------

def _pa_get(params: dict, timeout: float) -> dict:
    q = {"clientAppName": "PropertySearch", **params}
    try:
        r = requests.get(PA_SERVICE_URL, params=q, headers=_HEADERS, timeout=timeout)
    except requests.RequestException as exc:
        raise PropertyLookupError(f"Couldn't reach the Miami-Dade Property Appraiser ({exc.__class__.__name__})") from exc
    if r.status_code != 200:
        raise PropertyLookupError(f"The Miami-Dade Property Appraiser answered {r.status_code}")
    try:
        return r.json()
    except ValueError as exc:
        raise PropertyLookupError("The Miami-Dade Property Appraiser sent back something unexpected") from exc


def _pick_candidate(cands: list, house: str, unit: str):
    """Returns (candidate, note). Only a same-house-number result is used."""
    same = [c for c in cands if _house_no(c.get("SiteAddress") or "") == house] if house else list(cands)
    if not same:
        return None, "no result with that house number"
    active = [c for c in same if not str(c.get("Status") or "").upper().startswith("RO")]
    if unit:
        nu = _norm_unit(unit)
        hit = [c for c in active if _norm_unit(c.get("SiteUnit")) == nu]
        if hit:
            return hit[0], ""
        return None, f"no unit {unit} at that address"
    plain = [c for c in active if not (c.get("SiteUnit") or "").strip()]
    if len(plain) == 1:
        return plain[0], ""
    if len(active) == 1:
        return active[0], ""
    if len(active) > 1:
        return None, "building"
    return (same[0], "") if same else (None, "not found")


def _md_facts(rec: dict) -> dict:
    p = rec.get("PropertyInfo") or {}
    code = p.get("DORCode") or ""
    num = use_code_number(code)
    desc = (p.get("DORDescription") or "").strip()
    kind = kind_for(num)
    label = USE_LABELS.get(num) if num is not None else None
    if not label:
        label = desc.split(":")[0].strip().title() or "Property"
    sub = desc.split(":", 1)[1].strip() if ":" in desc else ""
    if num is not None and num >= 80 and sub and "CONDO" not in sub.upper():
        label = f"{label} — {sub.title()}"
    yr = None
    ys = str(p.get("YearBuilt") or "")
    if ys.isdigit() and int(ys) > 1800:
        yr = int(ys)
    blds = (rec.get("Building") or {}).get("BuildingInfos") or []
    if blds:
        roll = max((b.get("RollYear") or 0) for b in blds)
        cur = [b for b in blds if (b.get("RollYear") or 0) == roll]
        if not yr:
            years = [b.get("Actual") for b in cur if (b.get("Actual") or 0) > 1800]
            yr = min(years) if years else None
        nbld = len({b.get("BuildingNo") for b in cur})
    else:
        nbld = 0
    heated = _num(p.get("BuildingHeatedArea"))
    actual = _num(p.get("BuildingActualArea")) or _num(p.get("BuildingGrossArea"))
    sqft = heated if kind == "residential" else (actual or heated)
    sqft = sqft or heated or actual
    site = (rec.get("SiteAddress") or [{}])
    site = site[0] if site else {}
    f = {
        "found": True, "source": "Miami-Dade Property Appraiser",
        "folio": p.get("FolioNumber") or "", "use_code": code, "use_description": desc,
        "use_label": label, "kind": kind, "condo": "CONDOMINIUM" in desc.upper(),
        "beds": _num(p.get("BedroomCount")), "baths": _num(p.get("BathroomCount")),
        "half_baths": _num(p.get("HalfBathroomCount")), "sqft": sqft,
        "lot_sqft": _num(p.get("LotSize")), "year_built": yr,
        "units": _num(p.get("UnitCount")), "floors": _num(p.get("FloorCount")),
        "buildings": nbld if nbld > 1 else None,
        "municipality": (p.get("Municipality") or "").title(),
        "site_address": (site.get("Address") or "").replace("-0000", ""),
    }
    f["summary"] = describe(f)
    return f


def lookup_miami_dade(address: str, zip_code: str = "", timeout: float = 12) -> dict:
    a = split_address(address, zip_code)
    if not a["street"] or not _house_no(a["street"]):
        return {"found": False, "reason": "No street address to look up."}
    data = _pa_get({"Operation": "GetAddress", "myAddress": a["street"], "myUnit": a["unit"],
                    "from": 1, "to": 40}, timeout)
    cands = data.get("MinimumPropertyInfos") or []
    if not cands and a["unit"]:
        data = _pa_get({"Operation": "GetAddress", "myAddress": a["street"], "myUnit": "",
                        "from": 1, "to": 40}, timeout)
        cands = data.get("MinimumPropertyInfos") or []
    if not cands:
        return {"found": False, "reason": "The Miami-Dade Property Appraiser has no property at that address."}
    cand, why = _pick_candidate(cands, _house_no(a["street"]), a["unit"])
    if cand is None and why == "building":
        sub = next((c.get("SubdivisionDescription") for c in cands if c.get("SubdivisionDescription")), "")
        total = data.get("Total") or len(cands)
        f = {"found": True, "source": "Miami-Dade Property Appraiser", "kind": "building",
             "use_label": "Condo / multi-unit building", "units": total if total > 1 else None,
             "building_name": (sub or "").title(), "folio": "",
             "site_address": cands[0].get("SiteAddress") or ""}
        f["summary"] = " · ".join(x for x in [
            f"Condo / multi-unit building{(' (' + f['building_name'] + ')') if f['building_name'] else ''}",
            f"{total:,} units on file" if total > 1 else "",
            "add the unit number for that unit's details"] if x)
        return f
    if cand is None:
        return {"found": False, "reason": f"The Miami-Dade Property Appraiser: {why}."}
    folio = re.sub(r"\D", "", cand.get("Strap") or "")
    if not folio:
        return {"found": False, "reason": "No folio number for that address."}
    rec = _pa_get({"Operation": "GetPropertySearchByFolio", "folioNumber": folio}, timeout)
    if not rec.get("PropertyInfo"):
        return {"found": False, "reason": "The county record for that folio was empty."}
    f = _md_facts(rec)
    if (cand.get("SiteUnit") or "").strip():
        f["unit"] = cand["SiteUnit"].strip()
    return f


# ---------------------------------------------------------------------------
# Monroe (bundled state tax roll)
# ---------------------------------------------------------------------------

_monroe_index = None
_monroe_lock = threading.Lock()
_STREET_WORDS = {"STREET": "ST", "AVENUE": "AVE", "ROAD": "RD", "DRIVE": "DR", "LANE": "LN",
                 "COURT": "CT", "CIRCLE": "CIR", "PLACE": "PL", "TERRACE": "TER", "BOULEVARD": "BLVD",
                 "HIGHWAY": "HWY", "TRAIL": "TRL", "PARKWAY": "PKWY", "NORTH": "N", "SOUTH": "S",
                 "EAST": "E", "WEST": "W", "ISLAND": "IS", "KEY": "KEY"}


def _street_key(street: str) -> tuple:
    s = re.sub(r"[^A-Z0-9 ]", " ", (street or "").upper())
    toks = [_STREET_WORDS.get(t, t) for t in s.split()]
    toks = [re.sub(r"^(\d+)(ST|ND|RD|TH)$", r"\1", t) for t in toks]
    if not toks or not toks[0].isdigit():
        return ("", ())
    return (toks[0], tuple(toks[1:]))


def _load_monroe():
    global _monroe_index
    with _monroe_lock:
        if _monroe_index is not None:
            return _monroe_index
        idx = {}
        if MONROE_FILE.exists():
            with gzip.open(MONROE_FILE, "rt", encoding="utf-8", newline="") as fh:
                for r in csv.DictReader(fh):
                    house, words = _street_key(r["addr"])
                    if house:
                        idx.setdefault(house, []).append((words, r))
        _monroe_index = idx
        return idx


_STREET_TYPES = {"HWY", "AVE", "RD", "DR", "LN", "CT", "CIR", "PL", "TER", "ST", "BLVD", "TRL", "PKWY", "WAY",
                 "KEY", "IS", "N", "S", "E", "W", "NE", "NW", "SE", "SW", "OLD", "US"}


def _zip_same(a, b):
    if not a or not b:
        return True
    if a == b:
        return True
    return {a, b} <= {"33036", "33070"}


def _monroe_matches(a: dict):
    """(house, words, [(unit, row), ...]) for a split_address() result, from
    the bundled Keys file -- same house number, every street-name word, and
    a matching zip when one was given."""
    house, words = _street_key(a["street"])
    if not house:
        return house, words, []
    idx = _load_monroe()
    want = [w for w in words if w not in ("APT", "UNIT", "STE")]
    wset = set(want)
    name_words = [w for w in want if not w.isdigit() and len(w) > 2 and w not in _STREET_TYPES]
    matches = []
    for cand_words, r in idx.get(house, []):
        if not _zip_same(a["zip"], r["zip"]):
            continue
        cw = set(cand_words)
        if name_words and not all(w in cw for w in name_words):
            continue
        if not name_words and not (wset & cw):
            continue
        cand_unit = "".join(w for w in cand_words if w not in wset and w not in ("UNIT", "APT", "STE"))
        matches.append((cand_unit, r))
    return house, words, matches


def locate_monroe(address: str, zip_code: str = ""):
    """(lat, lng, city, zip) of a Keys address, from the parcel map points
    bundled in monroe_parcels.csv.gz (Florida DOR 2026 parcel map), or None
    when the address isn't in the file or matches places in different towns
    that the address doesn't tell apart (build order #262). No network."""
    a = split_address(address, zip_code)
    house, _words, matches = _monroe_matches(a)
    matches = [(u, r) for u, r in matches if (r.get("lat") or "").strip() and (r.get("lng") or "").strip()]
    if not house or not matches:
        return None
    if a["unit"]:
        nu = _norm_unit(a["unit"])
        same_unit = [(u, r) for u, r in matches if _norm_unit(u) == nu]
        matches = same_unit or matches          # a unit not on file: the building is still right
    else:
        plain = [(u, r) for u, r in matches if not u]
        matches = plain or matches              # "17 Pumpkin Key" is not "17 Pumpkin Cay Rd A"
    if len(matches) > 1 and a["city"]:
        want = re.sub(r"[^A-Z ]", "", a["city"].upper()).strip()
        in_town = [(u, r) for u, r in matches if want and (want in r["city"].upper() or r["city"].upper() in want)]
        matches = in_town or matches
    pts = [(float(r["lat"]), float(r["lng"])) for _, r in matches]
    # several rows (condo units, or one lot listed twice) are fine when they are
    # the same place; rows in different towns the address can't tell apart are not.
    if max(abs(p[0] - pts[0][0]) + abs(p[1] - pts[0][1]) for p in pts) > 0.004:
        return None
    plain = [r for u, r in matches if not u]
    r = plain[0] if plain else matches[0][1]
    return float(r["lat"]), float(r["lng"]), (r.get("city") or "").title(), (r.get("zip") or "")[:5]


def lookup_monroe(address: str, zip_code: str = "") -> dict:
    a = split_address(address, zip_code)
    if not _street_key(a["street"])[0]:
        return {"found": False, "reason": "No street address to look up."}
    if not _load_monroe():
        return {"found": False, "reason": "The Keys property file isn't installed."}
    house, words, matches = _monroe_matches(a)
    if not matches:
        return {"found": False, "reason": "That address isn't on the Monroe County tax roll file."}
    best = None
    if a["unit"]:
        nu = _norm_unit(a["unit"])
        hit = [r for u, r in matches if _norm_unit(u) == nu]
        if not hit:
            return {"found": False, "reason": f"No unit {a['unit']} at that address on the Monroe County tax roll."}
        best = hit[0]
    else:
        plain = [r for u, r in matches if not u]
        if len(plain) == 1:
            best = plain[0]
        elif len(matches) == 1:
            best = matches[0][1]
        else:
            n = len(matches)
            f = {"found": True, "source": "Monroe County tax roll (2026)", "kind": "building",
                 "use_label": "Condo / multi-unit building", "units": n, "folio": "",
                 "site_address": f"{house} {' '.join(words)}"}
            f["summary"] = f"Condo / multi-unit building · {n:,} units on file · add the unit number for that unit's details"
            return f
    num = use_code_number(best["dor"])
    f = {"found": True, "source": "Monroe County tax roll (2026)",
         "folio": best["alt"], "use_code": best["dor"], "use_label": USE_LABELS.get(num, "Property"),
         "kind": kind_for(num), "sqft": _num(best["sqft"]), "lot_sqft": _num(best["land"]),
         "year_built": int(best["yr"]) if best["yr"].isdigit() and int(best["yr"]) > 1800 else None,
         "units": _num(best["units"]), "buildings": _num(best["bldgs"]) if (_num(best["bldgs"]) or 0) > 1 else None,
         "site_address": f"{best['addr']}, {best['city'].title()}, FL {best['zip']}",
         "no_bed_bath": True}
    f["summary"] = describe(f)
    return f


# ---------------------------------------------------------------------------

def lookup(address: str, zip_code: str = "", county: str = "", timeout: float = 12) -> dict:
    """Facts for one address. `county` 'monroe' / 'miami_dade' (else guessed
    from the zip/town). Raises PropertyLookupError only when Miami-Dade's
    service can't be reached."""
    if not (address or "").strip():
        return {"found": False, "reason": "No address on file."}
    keys = county == "monroe" or is_keys(address, zip_code)
    if keys:
        f = lookup_monroe(address, zip_code)
        if f.get("found") or county == "monroe":
            return f
    f = lookup_miami_dade(address, zip_code, timeout=timeout)
    if not f.get("found") and not keys:
        f["reason"] = (f.get("reason") or "") + " (Only Miami-Dade and the Keys are covered.)"
    return f
