"""Find a house's Zillow id (zpid) the way Zillow's own search box does.

Zillow's search box sends the typed text to a public suggestion feed and opens
/homedetails/<zpid>_zpid/ for the address it picks. This module asks the same
feed, trying a few spellings of the address, and only accepts a suggestion
whose house number AND street name match ours, so a neighbor's page is never
opened.

Used by two routes:
  * /api/crm/zillow_zpid (crm_routes.py) -- runs on the cloud server.
  * /api/zillow_zpid_local (app.py, desktop only) -- runs on Mario's own PC.
    Zillow often refuses a data-center address (Render) but answers a home
    internet connection, so the PC tries first (build order #245).
The host is fixed here; it never fetches a URL the caller supplies.
"""
import re

SUGGEST_URL = "https://www.zillowstatic.com/autocomplete/v3/suggestions"

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.zillow.com",
    "Referer": "https://www.zillow.com/",
}

_STREET_TYPES = {
    "ST", "STREET", "AVE", "AVENUE", "AV", "RD", "ROAD", "DR", "DRIVE", "CT", "COURT",
    "LN", "LANE", "WAY", "WY", "BLVD", "BOULEVARD", "TER", "TERRACE", "PL", "PLACE",
    "CIR", "CIRCLE", "PATH", "TRL", "TRAIL", "PKWY", "PARKWAY", "HWY", "HIGHWAY",
    "CV", "COVE", "LOOP", "RUN", "PT", "POINT", "ROW", "SQ", "XING", "ISLE", "WALK",
}
_DIRECTIONS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW", "NORTH", "SOUTH", "EAST", "WEST"}
_CANON_TYPE = {
    "STREET": "ST", "AVENUE": "AVE", "AV": "AVE", "ROAD": "RD", "DRIVE": "DR", "COURT": "CT",
    "LANE": "LN", "WY": "WAY", "BOULEVARD": "BLVD", "TERRACE": "TER", "PLACE": "PL",
    "CIRCLE": "CIR", "TRAIL": "TRL", "PARKWAY": "PKWY", "HIGHWAY": "HWY", "COVE": "CV", "POINT": "PT",
}


def _tokens(text):
    return re.sub(r"[^A-Za-z0-9 ]", " ", str(text or "")).upper().split()


def _street_key(word):
    """'107TH' -> '107', 'SEASHORE' -> 'SEASHORE'."""
    m = re.fullmatch(r"(\d+)(ST|ND|RD|TH)?", word)
    return m.group(1) if m else word


def parse_address(text):
    """(house, street_word, street_line, zip) from free text like
    '100 SEASHORE DR ISLAMORADA FL 33036' or '25207 SW 107TH CT, HOMESTEAD'."""
    toks = _tokens(text)
    if not toks or not re.fullmatch(r"\d+[A-Z]?", toks[0]):
        return None, None, None, None
    house = re.match(r"\d+", toks[0]).group(0)
    street_word = None
    for t in toks[1:]:
        if t in _DIRECTIONS:
            continue
        street_word = _street_key(t)
        break
    end = None
    for i, t in enumerate(toks[1:], start=1):
        if t in _STREET_TYPES and i >= 2:
            end = i
            break
    street_line = " ".join(toks[:end + 1]) if end else None
    zip_code = None
    after = toks[(end + 1) if end else 2:]
    zips = [t for t in after if re.fullmatch(r"3\d{4}", t)]  # Florida zips start with 3
    if zips:
        zip_code = zips[-1]
    return house, street_word, street_line, zip_code


def _street_type(street_line):
    t = (street_line or "").split()
    return _CANON_TYPE.get(t[-1], t[-1]) if t else None


def query_variants(text):
    """The address as given first, then shorter spellings Zillow is more
    likely to match (an unexpected city name or a unit can make it miss)."""
    full = " ".join(_tokens(text))
    house, _word, street_line, zip_code = parse_address(text)
    out = [full]
    if street_line:
        if zip_code:
            out.append(f"{street_line} FL {zip_code}")
        out.append(f"{street_line} FL")
    # Drop a unit ("APT 408") from the full text too.
    no_unit = re.sub(r"\b(APT|UNIT|STE|SUITE|LOT)\s+\S+", " ", full)
    out.append(" ".join(no_unit.split()))
    seen, uniq = set(), []
    for q in out:
        if q and q not in seen:
            seen.add(q)
            uniq.append(q)
    return uniq


def pick_suggestion(data, address):
    """The address suggestion whose house number and street name match ours;
    among several, the one that also has our street type and zip."""
    house, street_word, line, zip_code = parse_address(address)
    stype = _street_type(line)
    best, best_score = None, -1
    for r in (data or {}).get("results") or []:
        meta = r.get("metaData") or {}
        zpid = meta.get("zpid")
        display = r.get("display") or ""
        if not zpid:
            continue
        score = 0
        if house:
            dtoks = _tokens(display)
            m = re.match(r"\d+", dtoks[0]) if dtoks else None
            if not m or m.group(0) != house:
                continue
            if street_word and street_word not in {_street_key(t) for t in dtoks[1:]}:
                continue
            canon = {_CANON_TYPE.get(t, t) for t in dtoks[1:]}
            if stype and stype in canon:
                score += 2
            if zip_code and zip_code in dtoks:
                score += 2
        if score > best_score:
            best, best_score = {"zpid": str(zpid), "display": display}, score
    return best


def lookup_zpid(address, timeout=5):
    """{"zpid", "display"} for the house, or {"zpid": None, "error": why}."""
    import requests
    address = str(address or "").strip()[:200]
    if not address:
        return {"zpid": None}
    errors = []
    answered = False
    for q in query_variants(address)[:4]:
        try:
            res = requests.get(SUGGEST_URL, params={"q": q, "resultCount": 8},
                               timeout=timeout, headers=_HEADERS)
        except Exception as e:  # network/proxy trouble
            errors.append(str(e)[:120])
            break
        if res.status_code != 200:
            errors.append(f"Zillow answered {res.status_code}")
            if res.status_code in (403, 429):
                break  # refusing this connection; other spellings won't help
            continue
        answered = True
        try:
            hit = pick_suggestion(res.json(), address)
        except ValueError:
            errors.append("Zillow sent something that wasn't a suggestion list")
            continue
        if hit:
            return hit
    if answered and not errors:
        return {"zpid": None, "error": "Zillow had no exact match for this address"}
    return {"zpid": None, "error": "; ".join(dict.fromkeys(errors)) or "no answer"}
