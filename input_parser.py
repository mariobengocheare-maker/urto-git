"""
Turns whatever CSV the user drops in into the canonical row format the
lookup engine expects: first_name, last_name, address, city, state, zip.

Column headers are matched by *meaning*, not by an exact hardcoded name —
resolve_headers() checks every column against a table of known aliases
(case/spacing/underscore-insensitive), so a county export can call it
"Zip Code" or "Postal Code" or "Zip", in any column order, and still be
recognized. Two logical name shapes are supported:

  1. Separate first/last name columns (already-clean CSVs) — the safe,
     unambiguous case, used as-is.
  2. A single combined owner-name column, e.g. a Miami-Dade property-tax-roll
     export's "Owner Name 1" — parsed under the county convention
     "LAST [SUFFIX] FIRST [MIDDLE] [& CO-OWNER...]". This ordering
     assumption only applies to that single-column case; we never guess at
     a generic ambiguous full-name column, since a wrong guess there is
     exactly the kind of silent wrong-person bug this app has to avoid.

The address itself can likewise come from one combined "Address" column or
be assembled from separate house number / street name / etc. columns.

Rows that clearly aren't an individual at a real street address are
flagged instead of being guessed at. Two different flavors of "not an
individual":

  - LLCs/corporations/other registered business entities (LLC, INC, CORP,
    etc.) are tagged `is_entity` with the raw entity name preserved —
    these get a shot at automatic resolution to a real person (the
    registered agent or an officer/manager, via `llc_lookup.py`'s Sunbiz
    search) before the lookup engine gives up on them. See lookup_engine.py.
  - Everything else that isn't a resolvable entity or a parseable person
    (trusts, estates, confidential/reference placeholders, blank/ambiguous
    names, PO boxes) gets an immediate skip_reason instead — these are
    surfaced in the output for manual review rather than burning a
    FOREWARN search (or a Sunbiz search) on input that was never going to
    resolve to a person.
"""

import re

# --- Address-matching helpers -------------------------------------------
# Moved here from lookup_engine.py (see build order #158) so a plain,
# non-Playwright-dependent caller (app.py's pre-upload CRM dedup check) can
# use the exact same proven address-subset-matching logic FOREWARN
# verification already relies on, without importing lookup_engine.py itself
# -- lookup_engine.py imports playwright.sync_api at module load, and
# app.py must never do that eagerly (see build order #120's cold-start
# fix). lookup_engine.py now imports these three names from here instead
# of defining them itself; behavior is byte-for-byte unchanged.

# Words normalized to a common form so "Street" vs "St" style differences
# don't cause false non-matches.
ABBREVIATIONS = {
    "STREET": "ST", "AVENUE": "AVE", "BOULEVARD": "BLVD", "DRIVE": "DR",
    "LANE": "LN", "ROAD": "RD", "COURT": "CT", "CIRCLE": "CIR",
    "PLACE": "PL", "TERRACE": "TER", "PARKWAY": "PKWY", "HIGHWAY": "HWY",
    "APARTMENT": "APT", "UNIT": "APT", "SUITE": "STE", "#": "APT",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
}


def normalize(text: str) -> str:
    text = text.upper()
    # "#" is stripped alongside "."/"," rather than left attached to the
    # following digits -- see build order #157: leaving it in place turned
    # an address written "...DR #408" into a literal "#408" token that could
    # never appear in FOREWARN's own page text (FOREWARN always writes
    # "APT 408"/"UNIT 408", never with a hash), so `text_contains_address()`
    # rejected an otherwise-perfect match. Stripping it here means the
    # digits end up as a plain, matchable token -- `address_tokens()` below
    # then drops that same token itself, exactly like it already does for
    # an "APT"/"STE"-prefixed unit number.
    text = re.sub(r"[.,#]", "", text)
    tokens = text.split()
    tokens = [ABBREVIATIONS.get(t, t) for t in tokens]
    # Ordinal suffixes are dropped from street numbers ("122ND" -> "122",
    # "303RD" -> "303"): county tax rolls often write "SW 122 PL" while
    # FOREWARN's address history writes "SW 122ND PL" (and the reverse), so a
    # perfectly correct address failed the match purely over "ND" (build order
    # #213, a real batch of NOT_FOUND rows). Applied to BOTH sides of every
    # comparison, so the two always agree whichever form each one uses.
    tokens = [re.sub(r"^(\d+)(?:ST|ND|RD|TH)$", r"\1", t) for t in tokens]
    return " ".join(tokens)


def address_tokens(address: str, zip_code: str) -> set:
    """Key tokens that must all appear in a candidate address for it to count
    as a match: house number, street-name words, and zip code. City/state are
    deliberately EXCLUDED -- FOREWARN (like most data providers) labels many
    unincorporated Miami-Dade addresses under "Miami" regardless of the
    county's own incorporated-municipality name (Palmetto Bay, Cutler Bay,
    etc.), so requiring the input row's raw city name to appear verbatim on
    FOREWARN's own page silently rejected real, correct matches (a real row
    proved this: FOREWARN showed "...MIAMI FL 33158" for an address whose
    county record said "PALMETTO BAY", and the old code required "PALMETTO"/
    "BAY" to appear literally in that page's text, which they never would).
    House number + street name + zip is already unique enough on its own to
    identify one specific real-world address. Unit/apt numbers are
    deliberately NOT required either, since the same person can be listed
    with or without a unit across records."""
    norm = normalize(f"{address} {zip_code}")
    tokens = set(norm.split())
    drop = set()
    tlist = norm.split()
    for i, t in enumerate(tlist):
        if t in ("APT", "STE") and i + 1 < len(tlist):
            drop.add(tlist[i + 1])
    # A unit number can also be written as "#408" instead of "APT 408"/
    # "STE 408" -- normalize() already strips the "#" itself (so it never
    # becomes an unmatchable literal "#408" token), but the bare digits it
    # leaves behind still need to be dropped from the required set the same
    # way an APT/STE-prefixed unit already is, per this function's own
    # stated "unit numbers are deliberately not required" design. Scanned
    # against the ORIGINAL (pre-normalize) text, since normalize() has
    # already removed the "#" marker that identifies which token was one by
    # the time `tlist` exists.
    for m in re.finditer(r"#\s*(\S+)", f"{address} {zip_code}".upper()):
        drop.add(normalize(m.group(1)))
    return tokens - drop


# Street-type words after which a bare trailing token is a unit, not part of
# the street ("200 WRENN ST 407", "87200 OVERSEAS HWY H 1"). County rolls
# write the unit bare like this; FOREWARN writes "APT 407"/"APT H1" or leaves
# it off entirely, so a bare unit must never be a required token (build order
# #240).
_STREET_TYPES = {
    "ST", "AVE", "BLVD", "DR", "LN", "RD", "CT", "CIR", "PL", "TER", "PKWY",
    "HWY", "WAY", "TRL", "PATH", "LOOP", "ROW", "PT", "CV", "XING", "SQ",
}


def match_address_tokens(address: str, zip_code: str) -> set:
    """address_tokens() plus one more loosening used only for matching a
    candidate's Address History (never for the row fingerprint, which must
    stay stable so "already searched" memory keeps working): up to two short
    bare tokens after the street type ("ST 407", "HWY H 1", "OLD HWY 248")
    are a unit and aren't required."""
    base = address_tokens(address, zip_code)
    words = normalize(address or "").split()
    last_type = max((i for i, w in enumerate(words) if w in _STREET_TYPES and i > 1), default=None)
    if last_type is None:
        return base
    tail = words[last_type + 1:]
    if 0 < len(tail) <= 2 and all(re.fullmatch(r"[A-Z]?\d{0,5}[A-Z]?", t) and len(t) <= 6 for t in tail):
        # Keep a tail token that's also part of the street itself ("US HWY 1"
        # only drops the 1, which is harmless, but never drop the house number).
        return base - (set(tail) - {words[0]})
    return base


# The Overseas Highway is also written "US HWY 1" / "US 1" / "HWY 1" in
# address records, and Plantation Key straddles the Islamorada (33036) and
# Tavernier (33070) post offices -- the county roll and FOREWARN often
# disagree on which one (build order #240, a real Keys batch).
_OVERSEAS_RE = re.compile(r"\b(?:US HWY 1|US 1|U S HWY 1|HWY 1|STATE RD 5|SR 5)\b")
_ZIP_EQUIVALENTS = {"33036": {"33070"}, "33070": {"33036"}}


def text_contains_address(blob: str, required_tokens: set) -> bool:
    norm_blob = normalize(blob)
    blob_tokens = set(norm_blob.split())
    if required_tokens.issubset(blob_tokens):
        return True
    missing = required_tokens - blob_tokens
    if "OVERSEAS" in missing and _OVERSEAS_RE.search(norm_blob):
        missing.discard("OVERSEAS")
    for z in list(missing):
        if _ZIP_EQUIVALENTS.get(z, set()) & blob_tokens:
            missing.discard(z)
    return not missing


def text_matches_mailing(blob: str, street: str, zip_code: str) -> bool:
    """True when a FOREWARN Address History page shows the owner's mailing
    address (from mailing_street_and_zip()). A PO box must appear as
    "BOX <number>" together with its zip."""
    if not street:
        return False
    m = re.match(r"^PO BOX (\w+)$", street)
    if m:
        if not zip_code:
            return False
        norm_blob = normalize(blob)
        if not re.search(r"\b(?:BOX|POB)\s+" + re.escape(normalize(m.group(1))) + r"\b", norm_blob):
            return False
        return text_contains_address(norm_blob, {zip_code})
    tokens = mailing_match_tokens(street, zip_code)
    return bool(tokens) and text_contains_address(blob, tokens)


def row_fingerprint(row: dict):
    """A stable identity for one input row -- who + which property -- used to
    remember which rows were already searched, so the same list loaded again
    picks up where it left off instead of spending FOREWARN searches on
    people already done. Name order doesn't matter (a row swapped in the
    review step is still the same row), a unit number doesn't matter, and
    city/state don't matter (the same reasons address_tokens() ignores them).
    Returns None when there isn't enough to identify the row (no address
    digits at all), so such a row is never remembered or skipped."""
    # (the words APT/STE/UNIT are dropped too -- a unit marker isn't identity)
    addr = sorted(t for t in address_tokens(row.get("address", "") or "", row.get("zip", "") or "")
                  if t not in ("APT", "STE", "UNIT"))
    if not addr or not any(ch.isdigit() for t in addr for ch in t):
        return None
    if row.get("is_entity"):
        who = "E|" + " ".join(sorted(normalize(row.get("entity_name", "") or "").split()))
    else:
        name = f"{row.get('first_name', '')} {row.get('last_name', '')}"
        who = "P|" + " ".join(sorted(normalize(name).split()))
    if who in ("E|", "P|"):
        return None
    return who + "|" + " ".join(addr)


OUTPUT_FIELDS = [
    "owner", "address", "city", "state", "zip",
    "phone", "status", "notes", "input_owner_name", "property",
]

SUFFIXES = {"JR", "SR", "II", "III", "IV", "V"}

ENTITY_TOKENS = {
    "LLC", "L.L.C", "INC", "CORP", "CORPORATION", "CO", "LP", "LLP", "LTD",
    "PLLC", "PLC", "PA", "PC", "CHARTERED",
    "TRUST", "TRS", "JTRS", "HOLDINGS", "PROPERTIES", "PROPERTY",
    "ASSOCIATES", "ASSOC", "PARTNERSHIP", "PARTNERS", "GROUP",
    "ENTERPRISES", "INVESTMENTS", "REALTY", "CONDOMINIUM",
    "CHURCH", "FOUNDATION", "BANK",
    # Plain trade-name words with no LLC/Inc suffix ("CLEANING EDGECOMB DUST
    # MOP") -- never a person, and searching one wastes a real FOREWARN search.
    "CLEANING", "SERVICES", "SERVICE", "CONSTRUCTION", "MAINTENANCE",
    "PLUMBING", "ROOFING", "MOTORS", "RESTAURANT", "DEVELOPMENT",
    "DEVELOPERS", "MANAGEMENT", "CAPITAL", "VENTURES", "FUND",
    "RENTALS", "RENTAL",
}

# Business words that never belong to a church/bank/condo association/trust:
# a name built from them is almost always a company whose LLC/Inc suffix got
# cut off (the state tax roll stops owner names at 30 characters, e.g. "KD
# REAL ESTATE AND CONSTRUCTIO..."), so it's looked up on Sunbiz like any
# other company instead of being skipped (build order #240). Sunbiz only
# accepts a result that contains the whole name, so nothing unrelated opens.
TRADE_NAME_TOKENS = ENTITY_TOKENS - {
    "TRUST", "TRS", "JTRS", "CONDOMINIUM", "CHURCH", "FOUNDATION", "BANK",
    "ASSOCIATES", "ASSOC",
}

# Subset of ENTITY_TOKENS that are actual registered-business-entity suffixes
# (as opposed to TRUST/CHURCH/BANK/etc., which aren't things Sunbiz's
# business-entity search can resolve to a registered agent/officer at all).
# Only rows matching one of these get a shot at automatic LLC resolution;
# see llc_lookup.py.
REGISTERED_ENTITY_TOKENS = {
    "LLC", "L.L.C", "INC", "CORP", "CORPORATION", "CO", "LP", "LLP", "LTD",
    "PLLC", "PLC", "PA", "PC",
    "HOLDINGS", "ENTERPRISES", "GROUP", "PARTNERS", "PARTNERSHIP",
}

ENTITY_PHRASES = ["EST OF", "ESTATE OF", "ONLY REFERENCE", "CONFIDENTIAL"]

# A revocable/living/family trust is very commonly named after its own
# settlor/trustee — "MAHONEY MARY ANN REVOCABLE TRUST" already contains the
# person's name under the exact same "LAST FIRST [MIDDLE]" county
# convention used elsewhere, just with trailing trust words (and often a
# creation date) tacked on. TRUST_TOKENS flags a row as worth attempting
# this on; TRUST_STOPWORDS are the trailing words stripped off first.
TRUST_TOKENS = {"TRUST", "TRS", "JTRS", "TR"}
TRUST_STOPWORDS = {
    "TRUST", "TRS", "JTRS", "REVOCABLE", "IRREVOCABLE", "LIVING", "FAMILY",
    "DECLARATION", "AGREEMENT", "AGR", "AGMT", "AMENDED", "RESTATED", "DTD",
    "REV", "LIV", "TR",
}
DATE_TOKEN_RE = re.compile(r"^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$|^\d{4}$")

# canonical field -> every header spelling we've seen for it, normalized
# (lowercase, underscores/extra whitespace collapsed to single spaces).
#
# The property's own "situs"/"site"/"property" address, city, state, and zip
# are listed BEFORE the generic aliases on purpose. A county tax-roll export
# for an LLC/entity-owned parcel commonly has BOTH a generic "Address" column
# (often the owner's/registered agent's own MAILING address — where their tax
# bill goes) and a separate situs/property-address column for the parcel
# itself. If both are present, matching the generic one first would silently
# search FOREWARN against — and report back — the *owner's* address instead
# of the actual property Mario is trying to find a phone number for. See the
# "wrong-property-for-an-LLC" bug this shape caused.
HEADER_ALIASES = {
    "first_name": ["first name", "fname", "given name", "first"],
    "last_name": ["last name", "lname", "surname", "last"],
    "owner_name": ["owner name 1", "owner name", "owner", "owner 1", "name",
                   "tax owner name 1", "tax owner name"],
    "address": ["situs address", "site address", "property address", "physical address",
                "address", "street address", "full address"],
    "house_number": ["house number", "street number", "housenum", "house no", "property house number"],
    "prefix_direction": ["prefix direction", "address pre direction", "pre direction", "predirection",
                         "property street pre direction", "property pre direction"],
    "street_name": ["street name", "property street name"],
    "street_type": ["street type", "street suffix", "property street type"],
    "post_direction": ["post direction", "address post direction", "postdirection",
                       "property post direction", "property street post direction"],
    "unit_type": ["unit type"],
    "unit_number": ["unit number", "unit", "apt", "apartment", "apt number", "unit apartment suite"],
    "city": ["situs city", "site city", "property city", "city"],
    "state": ["situs state", "site state", "property state", "state", "state abbreviation", "st"],
    "zip": ["situs zip", "site zip", "property zip", "property zip code", "zip code", "zip",
            "zipcode", "postal code", "zip5", "postal", "postal zip code"],
    # The OWNER's own mailing zip — a genuinely different concept from the
    # property zip above. A foreclosure defendant/owner very often no longer
    # lives at the property being looked up (see build order #139), so
    # FOREWARN's own name+zip search needs to be run under THIS zip to have
    # any real chance of finding them — while the property's own address/zip
    # (the "zip" field above) stays the target that a match is verified
    # against. Never let this alias collide with the "zip" list above (the
    # "mailing" exclusion in resolve_headers() doesn't apply here since this
    # one is deliberately meant to be a mailing-type address).
    "owner_zip": ["tax owner postal code", "owner postal code", "owner address postal code",
                  "owner zip code", "owner zip"],
    # A foreclosure suit's own list of named parties — the actual person
    # being foreclosed on is always named first, with co-defendants (HOAs,
    # junior lienholders, banks, "United States of America") joined after.
    # Used ONLY as a fallback owner name when the primary owner-name column
    # is blank (see build order #141 — some rows have their Tax-Owner block
    # redacted for confidentiality, but the case's own Defendant field still
    # names the real person).
    "defendant_name": ["defendant 1", "defendant"],
    "defendant_name_2": ["defendant 2"],
    # The rest of these describe the OWNER's own on-file mailing address
    # (as opposed to "address"/"city"/"state"/"zip" above, which are the
    # PROPERTY's own address) — used only to rebuild a property's address
    # when it's missing entirely AND the owner is confirmed to live there
    # (see _maybe_use_homesteaded_owner_address / build order #141).
    "owner_house_number": ["tax owner house number"],
    "owner_prefix_direction": ["tax owner pre dir"],
    "owner_street_name": ["tax owner street name"],
    "owner_street_type": ["tax owner street type"],
    "owner_suffix_direction": ["tax owner suffix dir"],
    "owner_unit_number": ["tax owner unit"],
    "owner_city": ["tax owner city"],
    "owner_state": ["tax owner state"],
    "homesteaded": ["homesteaded property", "homestead exemption"],
    # The owner's own mailing address as one line ("15020 S Saxon Cir,
    # Southwest Ranches FL 33331") or just its street. Never the property's
    # address -- used only as a second address a FOREWARN match can be
    # confirmed against (build order #249). Allowed to be a "mailing" column.
    "owner_mailing": ["owner mailing", "owner mailing address", "mailing address",
                      "owner address", "owner address 1", "owner street address",
                      "tax owner address 1", "tax owner address", "mail address"],
    # What the property is, when the file already says (build order #250):
    # shown in the results' "property" column instead of a live county lookup.
    "prop_type": ["property type", "property use", "land use", "land use description", "use code description",
                  "dor description", "property class", "use description", "property use description",
                  "building type", "property subtype"],
    "prop_beds": ["bedrooms", "beds", "bedroom count", "total bedrooms", "bedrooms total"],
    "prop_baths": ["bathrooms", "baths", "bathroom count", "total bathrooms", "baths total", "bathrooms total"],
    "prop_sqft": ["living area", "total living heated area", "living sq ft", "living square feet", "heated area",
                  "building sq ft", "building square feet", "square feet", "sq ft", "sqft", "total living area",
                  "building area", "living area sq ft", "gross building area"],
    "prop_year": ["year built", "actual year built", "yr built", "effective year built"],
    "prop_units": ["number of units", "units", "unit count", "total units", "residential units"],
}

# Canonical fields that are allowed to come from a "mailing" column.
_MAILING_FIELDS = {"owner_mailing"}

# Values a "Homesteaded Property" column uses for "yes" — Florida's homestead
# exemption legally requires the property to be the owner's own permanent
# residence, so when this is true, the owner's own on-file mailing address
# IS the property's address, not just a similar one.
_HOMESTEADED_TRUE_VALUES = {"t", "true", "y", "yes", "1"}


def _normalize_header(h: str) -> str:
    h = (h or "").strip().lower()
    h = h.replace("_", " ")
    # Strip punctuation some exports decorate headers with (parens, slashes,
    # hashes, dashes) so e.g. "Postal (Zip) Code" and "Unit/Apartment/Suite #"
    # normalize down to plain word sequences an alias can actually match.
    h = re.sub(r"[()#/\-]", " ", h)
    h = re.sub(r"\s+", " ", h).strip()
    return h


def resolve_headers(fieldnames) -> dict:
    """Maps each canonical field name to the actual header string present in
    this CSV (by normalized alias match), for whichever fields it has."""
    by_normalized = {}
    all_normalized = {}
    for f in fieldnames or []:
        if f:
            norm = _normalize_header(f)
            all_normalized.setdefault(norm, f)
            # A "Mailing Address/City/State/Zip" column is where the owner's
            # tax bill goes, not the property itself — never let it stand in
            # for the property's own address/city/state/zip, even if a
            # generic alias would otherwise match its normalized name.
            if "mailing" in norm:
                continue
            by_normalized.setdefault(norm, f)

    resolved = {}
    for canonical, aliases in HEADER_ALIASES.items():
        pool = all_normalized if canonical in _MAILING_FIELDS else by_normalized
        for alias in aliases:
            if alias in pool:
                resolved[canonical] = pool[alias]
                break
    return resolved


_PO_BOX_RE = re.compile(r"\bP\.?\s*O\.?\s*BOX\s+(\w+)", re.I)


def mailing_street_and_zip(mailing: str, fallback_zip: str = "") -> tuple:
    """(street, zip) from an owner mailing address. Drops a leading "C/O <name>"
    and everything after the first comma; the zip is the last 5-digit group
    (else fallback_zip)."""
    text = (mailing or "").strip()
    if not text:
        return "", ""
    zips = re.findall(r"(?<!\d)(\d{5})(?:-\d{4})?(?!\d)", text)
    zip_code = zips[-1] if zips else (fallback_zip or "")
    street = text.split(",")[0].strip()
    m = _PO_BOX_RE.search(street)
    if m:
        return f"PO BOX {m.group(1)}", zip_code
    if re.match(r"^C\s*/\s*O\b", street, re.I):
        d = re.search(r"\b\d", street)
        street = street[d.start():] if d else ""
    if street and zip_code and street.endswith(zip_code):
        street = street[: -len(zip_code)].strip()
    return street, zip_code


def mailing_match_tokens(street: str, zip_code: str) -> set:
    """Tokens a candidate's Address History must contain to match the owner's
    mailing address. A PO box needs only "BOX", its number and the zip, since
    FOREWARN writes it "PO BOX", "P O BOX" or "POB"."""
    m = re.match(r"^PO BOX (\w+)$", street or "")
    if m:
        return {"BOX", normalize(m.group(1)), zip_code} if zip_code else set()
    if not street or not re.search(r"\d", street) or not zip_code:
        return set()
    # A suite/PMB/unit on a mailing address is optional, and so is a lone
    # direction letter (records often write "15020 Saxon Cir" for "S Saxon").
    street = re.split(r"\s(?:PMB|STE|SUITE|UNIT|APT|#)\b", street, maxsplit=1, flags=re.I)[0]
    tokens = match_address_tokens(street, zip_code)
    return tokens - {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}


def _get(row: dict, header: str) -> str:
    if not header:
        return ""
    return (row.get(header) or "").strip()


# A CSV that's been round-tripped through Excel commonly renders a
# numeric-looking column (a house number, unit number, zip) as e.g.
# "1130.0" instead of "1130" — Excel infers the column as a number and
# appends a trailing ".0" to whole numbers on save. FOREWARN's real address
# text never has that ".0", so it silently breaks every single address
# match against a row with this artifact. Stripped wherever it can appear.
_FLOAT_ARTIFACT_RE = re.compile(r"(?<!\d)(\d+)\.0(?!\d)")


def _strip_float_artifacts(text: str) -> str:
    return _FLOAT_ARTIFACT_RE.sub(r"\1", text)


def _clean_zip(raw_zip: str) -> str:
    """Normalizes a zip field down to its plain 5-digit form. Handles the
    dashed ZIP+4 shape ("12345-6789") already handled by the caller's own
    split, plus a second real-world shape some exports use: a bare 9-digit
    string with NO separator ("123456789" = zip "12345" + plus-4 "6789")
    -- the standard US ZIP+4 convention always puts the real zip in the
    first 5 digits, so truncating is safe rather than a guess."""
    z = _strip_float_artifacts(raw_zip.split("-")[0].strip())
    if len(z) == 9 and z.isdigit():
        z = z[:5]
    return z


def _clean(text: str) -> str:
    text = text.upper()
    text = re.sub(r"[().,*]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _no_entity(first_name="", last_name="", skip_reason="", alt_last_names=None, parse_note=""):
    """Shared return shape so every parse_owner_name path — person, entity,
    or skip — carries the same keys."""
    return {
        "first_name": first_name, "last_name": last_name,
        "is_entity": False, "entity_name": "",
        "skip_reason": skip_reason,
        "alt_last_names": alt_last_names or [],
        "parse_note": parse_note,
    }


def _extra_surnames(tokens: list) -> list:
    """For a county-order name 'LAST FIRST [MIDDLE...]', any trailing word
    after the middle that could be a second surname ('GONZALEZ JESUS D
    RIVERA' -> Rivera, 'ALFONSO ARMANY LAZARO ROSQUETE' -> Rosquete). Only a
    fallback for when the main name returns nothing on FOREWARN. Stops at '&'
    (that's a co-owner), skips suffixes, initials and anything that is a
    common first name (a plain middle name like 'MICHAEL')."""
    from name_hints import is_common_first_name
    rest = []
    for t in tokens[2:]:
        if t == "&":
            break
        rest.append(t)
    out = []
    if rest:
        t = rest[-1]
        if len(t) >= 4 and t.isalpha() and t not in SUFFIXES and not is_common_first_name(t):
            out.append(t.title())
    return out


def _try_extract_trust_person(tokens: list, name_order: str = "last_first") -> dict:
    """Strips trailing trust-suffix words and a trailing creation date, then
    applies the known name convention (see parse_owner_name) to what's left.
    Returns None (never guesses) unless a real first name is left over —
    'AVILES FAMILY TRUST' has only a surname and stays unresolved rather
    than inventing a first name."""
    core = list(tokens)
    while core and (DATE_TOKEN_RE.match(core[-1]) or core[-1] in TRUST_STOPWORDS):
        core.pop()

    if len(core) < 2 or any(t in ENTITY_TOKENS for t in core) or "&" in core:
        return None

    # Not named after one person: two people ("MELENDEZ AND CLAVELO TRUST"),
    # a land trust named after the property ("SAFE HAVEN LAND TRUST"), or
    # an address/number ("7 SEXTON WAY TRUST"). Skip rather than search a
    # made-up name like "Haven Safe".
    if "AND" in core or core[-1] == "LAND" or any(re.search(r"\d", t) for t in core):
        return None

    # A trust named with bare initials ("CK BRESLAUER TRUST") has no real
    # first name to search -- the initials would be sent to FOREWARN as if
    # they were a surname/first name. Skip rather than waste a search.
    if len(core) == 2 and any(len(t) <= 2 and not re.search(r"[AEIOUY]", t) for t in core):
        return None

    if name_order == "first_last":
        if core[-1] in SUFFIXES and len(core) >= 3:
            first_name, last_name = core[0], core[-2]
        else:
            first_name, last_name = core[0], core[-1]
    else:
        if len(core) >= 3 and core[1] in SUFFIXES:
            last_name, first_name = core[0], core[2]
        else:
            last_name, first_name = core[0], core[1]
    return {"first_name": first_name.title(), "last_name": last_name.title()}


def parse_owner_name(owner_raw: str, name_order: str = "last_first") -> dict:
    """Parses a single combined owner-name field. `name_order` controls
    which convention it's assumed to follow:

    - "last_first" (default): the Miami-Dade tax-roll convention,
      'LAST [SUFFIX] FIRST [MIDDLE] [& CO-OWNER...]'.
    - "first_last": a normal-English-order name, 'FIRST [MIDDLE] LAST
      [SUFFIX]' — some third-party data aggregators (see
      _detect_name_order) present an already-cleaned owner name this way
      instead. Guessing the wrong one here silently reverses every name in
      the file, so which convention applies is detected once per file from
      its column shape, never per-row.

    Returns {first_name, last_name, is_entity, entity_name, skip_reason}.
    skip_reason is set instead of guessing when the field is blank, an
    unresolvable placeholder/trust/estate, or an ambiguous multi-owner
    listing. is_entity is set instead when the name looks like a registered
    business entity (LLC, Inc, Corp, ...) — those get a shot at automatic
    resolution to a real person in lookup_engine.py before anything gives
    up on them; entity_name carries the cleaned name to search."""
    if not owner_raw:
        return _no_entity(skip_reason="Blank owner name")

    cleaned = _clean(owner_raw)

    for phrase in ENTITY_PHRASES:
        if phrase in cleaned:
            return _no_entity(skip_reason=f"Placeholder/non-individual row ('{phrase.title()}')")

    tokens = cleaned.split()

    if any(t in REGISTERED_ENTITY_TOKENS for t in tokens):
        return {
            "first_name": "", "last_name": "",
            "is_entity": True, "entity_name": cleaned.title(),
            "skip_reason": "",
        }

    if TRUST_TOKENS & set(tokens):
        # A trust's name is always attempted as "LAST FIRST [MIDDLE]" —
        # deliberately NOT the file-level name_order. Even in a first-last
        # aggregator export (e.g. IMAPP), trust ownership names look to be
        # carried over verbatim from the raw county record rather than run
        # through whatever name-cleanup normalized the plain owner names:
        # confirmed on a real file where "SANCHEZ ELLIS A TRUST" cross-
        # referenced against that same row's recorded-mortgage borrower
        # ("LIVI ELLIS A SANCHEZ REVOCABLE") as Last=Sanchez, First=Ellis —
        # last-first — despite plain rows in the same file being first-last.
        extracted = _try_extract_trust_person(tokens, "last_first")
        if extracted:
            return _no_entity(first_name=extracted["first_name"], last_name=extracted["last_name"])
        return _no_entity(skip_reason="Trust name has a surname but no first name to search — needs manual lookup")

    if any(t in TRADE_NAME_TOKENS for t in tokens) and not (set(tokens) & {"CHURCH", "BANK", "CONDOMINIUM", "ASSOCIATION", "MINISTRIES"}):
        return {
            "first_name": "", "last_name": "",
            "is_entity": True, "entity_name": cleaned.title(),
            "skip_reason": "",
        }

    if any(t in ENTITY_TOKENS for t in tokens):
        return _no_entity(skip_reason="Looks like a business/church/bank/other non-individual, not an individual or a registered business entity — needs manual lookup")

    if len(tokens) < 2:
        return _no_entity(skip_reason="Could not determine first/last name from owner field")

    if tokens[0] == "LE" and len(tokens) >= 3:
        # Life-estate holder: "LE FIRST [MIDDLE] LAST [SUFFIX]" — this county
        # marker convention is unrelated to name_order, always first-last.
        name_tokens = tokens[1:]
        if name_tokens[-1] in SUFFIXES and len(name_tokens) >= 3:
            name_tokens = name_tokens[:-1]
        first_name, last_name = name_tokens[0], name_tokens[-1]
    elif name_order == "first_last":
        if "&" in tokens:
            return _no_entity(skip_reason="Ambiguous multi-owner name format — needs manual review")
        if tokens[-1] in SUFFIXES and len(tokens) >= 3:
            first_name, last_name = tokens[0], tokens[-2]
        else:
            first_name, last_name = tokens[0], tokens[-1]
    else:
        # County default: "LAST [SUFFIX] FIRST [MIDDLE] [& CO-OWNER...]"
        if (len(tokens) == 3 and len(tokens[1]) == 1 and tokens[1].isalpha()
                and len(tokens[2]) > 1 and tokens[2] not in SUFFIXES
                and "&" not in tokens):
            # "MARGARET W TOBIN" / "ANNA M GRASSIA": a lone middle initial
            # sitting in the SECOND slot, then a full word, is first-middle-
            # last order (in county order the initial would come last). Some
            # exports mix both orders in one column.
            return _no_entity(first_name=tokens[0].title(), last_name=tokens[2].title(),
                              parse_note=f"Read '{owner_raw.title()}' as first-middle-last (a lone initial in the middle). ")
        if len(tokens) >= 4 and tokens[0] == "DE" and tokens[1] in {"LA", "LOS", "LAS", "EL"}:
            last_name, first_name = f"{tokens[0]} {tokens[1]} {tokens[2]}", tokens[3]
        elif len(tokens) >= 4 and tokens[0] in SURNAME_PARTICLES and tokens[1] not in SUFFIXES:
            # "DE ARMAS RODOLFO": a surname particle belongs to the surname.
            last_name, first_name = f"{tokens[0]} {tokens[1]}", tokens[2]
        elif len(tokens) == 3 and tokens[0] in SURNAME_PARTICLES and tokens[1] not in SUFFIXES:
            last_name, first_name = f"{tokens[0]} {tokens[1]}", tokens[2]
        elif len(tokens) >= 3 and tokens[1] in SUFFIXES:
            last_name, first_name = tokens[0], tokens[2]
        elif tokens[1] == "&":
            # "ALDINE & HERRING JR HERBERT L": the first owner is a single
            # word with no surname, the second is a full county-order name.
            # Search the second owner (it's a complete name); the address
            # check afterwards still has to confirm it, so a wrong guess can't
            # turn into a wrong-person match.
            right = [t for t in tokens[2:]]
            if "&" in right or len(right) < 2:
                return _no_entity(skip_reason="Ambiguous multi-owner name format — needs manual review")
            if len(right) >= 3 and right[1] in SUFFIXES:
                r_last, r_first = right[0], right[2]
            else:
                r_last, r_first = right[0], right[1]
            return _no_entity(first_name=r_first.title(), last_name=r_last.title(),
                              parse_note=f"Two owners listed ('{tokens[0].title()}' with no surname, and "
                                         f"'{r_first.title()} {r_last.title()}') — searched the one with a full name. ")
        else:
            last_name, first_name = tokens[0], tokens[1]
        return _no_entity(first_name=first_name.title(), last_name=last_name.title(),
                          alt_last_names=_extra_surnames(tokens))

    return _no_entity(first_name=first_name.title(), last_name=last_name.title())


SURNAME_PARTICLES = {"DE", "DEL", "DA", "DOS", "DI", "VAN", "VON", "LA", "LOS", "LAS", "SAN", "DER"}


_NOT_A_PERSON_WORDS = {
    "OF", "COUNTY", "STATE", "STATES", "UNITED", "SECRETARY", "FLORIDA", "CITY", "DEPARTMENT",
    "AMERICA", "UNKNOWN", "TENANT", "TENANTS", "SPOUSE", "ESTATE", "HEIRS", "DEVELOPME", "HOUSING",
    "BANK", "MORTGAGE", "ASSOCIATION", "TRUST", "IN", "MADOK", "THE", "AND",
}


def _second_defendant_person(raw: str):
    """When the owner is a business, the case's second defendant is often a
    real person tied to it (e.g. 'TWENTY NINE SHORELAND LLC' + 'NOVESHEN ERIC
    LANCE'). Returns {first_name,last_name} only for something that clearly
    reads as a plain person's name (2-3 plain words, none of them a
    government/bank/placeholder word); otherwise None. Never guesses."""
    seg = (raw or "").split(";")[0].strip()
    if not seg:
        return None
    toks = seg.upper().replace(".", "").replace(",", " ").split()
    if not 2 <= len(toks) <= 4 or any(t in _NOT_A_PERSON_WORDS or not t.isalpha() for t in toks):
        return None
    p = parse_owner_name(seg, "last_first")
    if p.get("is_entity") or p.get("skip_reason") or not p.get("first_name") or not p.get("last_name"):
        return None
    return {"first_name": p["first_name"], "last_name": p["last_name"]}


def _defendant_pair_says_first_last(d1: str, d2: str) -> bool:
    """A foreclosure export lists two defendants. When the first is written
    first-last ("BRYAN SMITH") the second is often the same person's own record
    surname-first ("SMITH JOSEPH BRYAN"): its first word is the first
    defendant's LAST word, and the first defendant's first word shows up after
    it. When both start with the same word instead ("BRIGNAC KIMI D" /
    "BRIGNAC DANNY M"), the first is surname-first like the rest of the file.
    Only a clear match of the first pattern counts; anything else is False."""
    t1 = _clean(d1.split(";")[0]).split()
    t2 = _clean(d2.split(";")[0]).split()
    if len(t1) < 2 or len(t2) < 2:
        return False
    if any(t in REGISTERED_ENTITY_TOKENS or t in ENTITY_TOKENS or t in TRUST_TOKENS
           for t in t1 + t2):
        return False
    if t2[0] == t1[0]:
        return False
    return t2[0] == t1[-1] and t1[0] in t2[1:]


def has_name_columns(headers: dict) -> bool:
    return (("first_name" in headers and "last_name" in headers)
            or "owner_name" in headers or "defendant_name" in headers)


def has_address_columns(headers: dict) -> bool:
    return "address" in headers or "house_number" in headers or "street_name" in headers


# A raw county tax-roll export's combined owner-name column follows "LAST
# FIRST [MIDDLE]" order. Some third-party property-data aggregators (e.g.
# IMAPP) instead ship an already-cleaned "Owner Name 1" column in normal
# "FIRST [MIDDLE] LAST" reading order — the opposite convention. Detected
# once per file from a signature of columns that ONLY this kind of export
# carries (never per-row, and never by guessing at a single ambiguous name),
# since applying the wrong convention silently reverses every name in the
# file. Confirmed against a real IMAPP export by cross-checking several
# owner names against that same file's recorded-mortgage borrower field
# (reliably "LAST FIRST MIDDLE"): "BRUCE WEMPLE" / mortgage "WEMPLE BRUCE M",
# "JOSE BENGOCHEA" / mortgage "BENGOCHEA JOSE".
_FIRST_LAST_FORMAT_SIGNATURE = {
    "owner address house number", "estimated current value", "total living heated area",
}


def _detect_name_order(fieldnames) -> str:
    normalized = {_normalize_header(f) for f in (fieldnames or []) if f}
    if len(_FIRST_LAST_FORMAT_SIGNATURE & normalized) >= 2:
        return "first_last"
    return "last_first"


def _maybe_use_homesteaded_owner_address(out: dict, raw_row: dict, headers: dict) -> None:
    """Some rows on an aggregator export (see build order #141) have their
    OWN property-address/city/zip columns entirely blank, even though a
    real address exists on file — just under the "Tax - Owner" mailing
    columns instead. That's only safe to treat as the property's own
    address when the county's own "Homesteaded Property" flag confirms the
    owner actually lives there (Florida's homestead exemption legally
    requires it to be their permanent residence) AND that mailing address
    is genuinely in Florida — a homestead flag paired with an out-of-state
    mailing address is a real, observed data inconsistency in this kind of
    export and must never be trusted as the property's own address.
    Deliberately skipped for an entity-owned row (`out["is_entity"]`) —an
    LLC/Inc can't hold a homestead exemption at all, so a "t" flag there is
    itself a sign of bad/miscoded data, and Sunbiz resolution (a much more
    precise path) already exists for entity rows regardless."""
    if out["is_entity"]:
        return

    homesteaded = _get(raw_row, headers.get("homesteaded")).strip().lower()
    if homesteaded not in _HOMESTEADED_TRUE_VALUES:
        return

    owner_state = _get(raw_row, headers.get("owner_state")).strip().upper()
    if owner_state != "FL":
        return

    owner_house = _strip_float_artifacts(_get(raw_row, headers.get("owner_house_number")))
    owner_street = _get(raw_row, headers.get("owner_street_name"))
    owner_zip = _clean_zip(_get(raw_row, headers.get("owner_zip")))
    if not (owner_house and owner_street and owner_zip):
        return

    parts = [
        owner_house,
        _get(raw_row, headers.get("owner_prefix_direction")),
        owner_street,
        _get(raw_row, headers.get("owner_street_type")),
        _get(raw_row, headers.get("owner_suffix_direction")),
    ]
    address = " ".join(p for p in parts if p)
    unit = _strip_float_artifacts(_get(raw_row, headers.get("owner_unit_number")))
    if unit:
        address = f"{address} {unit}".strip()

    out["address"] = address
    out["city"] = _get(raw_row, headers.get("owner_city")) or out["city"]
    out["state"] = owner_state
    out["zip"] = owner_zip
    out["parse_note"] = (
        out.get("parse_note", "")
        + "Property address/zip were blank on file — used the homesteaded "
          "owner's own on-file mailing address instead, which is the same "
          "address since they occupy the property. "
    )


def _owner_mailing(raw_row: dict, headers: dict) -> str:
    """The owner's mailing address as one line, from an owner-mailing column
    or the "Tax - Owner" house number/street columns."""
    one = _get(raw_row, headers.get("owner_mailing"))
    if one:
        return _strip_float_artifacts(one)
    house = _strip_float_artifacts(_get(raw_row, headers.get("owner_house_number")))
    street = _get(raw_row, headers.get("owner_street_name"))
    if not (house and street):
        return ""
    parts = [house, _get(raw_row, headers.get("owner_prefix_direction")), street,
             _get(raw_row, headers.get("owner_street_type")),
             _get(raw_row, headers.get("owner_suffix_direction"))]
    line = " ".join(p for p in parts if p)
    city = _get(raw_row, headers.get("owner_city"))
    st = _get(raw_row, headers.get("owner_state"))
    z = _clean_zip(_get(raw_row, headers.get("owner_zip")))
    tail = " ".join(p for p in (city, st, z) if p)
    return f"{line}, {tail}" if tail else line


def _property_hint(raw_row: dict, headers: dict) -> str:
    """One-line "what the property is" from the file's own columns, or ""."""
    if not any(k in headers for k in ("prop_type", "prop_beds", "prop_sqft", "prop_year")):
        return ""
    vals = {k: _strip_float_artifacts(_get(raw_row, headers.get(k))) for k in
            ("prop_type", "prop_beds", "prop_baths", "prop_sqft", "prop_year", "prop_units")}
    if not vals["prop_type"]:
        return ""   # no property type in the file: the live county lookup says more
    import property_facts
    f = property_facts.facts_from_parts(vals["prop_type"], vals["prop_beds"], vals["prop_baths"],
                                        vals["prop_sqft"], vals["prop_year"], vals["prop_units"])
    return f.get("summary") or ""


def convert_row(raw_row: dict, headers: dict, name_order: str = "last_first") -> dict:
    out = {
        "owner_name_raw": "",
        "first_name": "",
        "last_name": "",
        "is_entity": False,
        "entity_name": "",
        "address": "",
        "city": _get(raw_row, headers.get("city")),
        "state": _get(raw_row, headers.get("state")),
        "zip": _clean_zip(_get(raw_row, headers.get("zip"))),
        "owner_zip": _clean_zip(_get(raw_row, headers.get("owner_zip"))),
        "owner_mailing": _owner_mailing(raw_row, headers),
        "property_hint": _property_hint(raw_row, headers),
        "skip_reason": "",
    }

    if "first_name" in headers and "last_name" in headers:
        first_name = _get(raw_row, headers["first_name"])
        last_name = _get(raw_row, headers["last_name"])
        out["owner_name_raw"] = f"{first_name} {last_name}".strip()
        out["first_name"] = first_name
        out["last_name"] = last_name
        if not first_name or not last_name:
            out["skip_reason"] = "Missing first or last name"
    else:
        owner_raw = _get(raw_row, headers.get("owner_name"))
        used_defendant_fallback = False
        no_owner_column = not headers.get("owner_name")
        if not owner_raw and headers.get("defendant_name"):
            # The tax roll's own owner-name block is sometimes blanked out
            # entirely for a confidential/protected owner (law enforcement,
            # a domestic-violence protection, etc. — the "Legal Description"
            # column typically reads "CONFIDENTIAL" on these rows), but the
            # foreclosure case itself still names the real person as its
            # first defendant. Confirmed against a real row: Tax-Owner-Name-1
            # blank, Defendant 1 = "COWARD ANNA;MALIBU BAY COMMUNITY
            # ASSOCIATION INC;...", and on every OTHER row in the same file
            # where Tax-Owner-Name-1 IS populated, it always exactly matches
            # Defendant 1's first semicolon segment — strong evidence the
            # real owner is always listed first, with HOAs/lienholders/banks/
            # government joined after.
            defendant_raw = _get(raw_row, headers["defendant_name"])
            first_segment = defendant_raw.split(";")[0].strip()
            if first_segment:
                owner_raw = first_segment
                used_defendant_fallback = True
        out["owner_name_raw"] = owner_raw
        order_for_row = name_order
        order_note = ""
        if used_defendant_fallback and headers.get("defendant_name_2"):
            if _defendant_pair_says_first_last(owner_raw, _get(raw_row, headers["defendant_name_2"])):
                order_for_row = "first_last"
                order_note = ("Read the name as first-last: the case's second defendant lists the same "
                              "person surname-first. ")
        parsed = parse_owner_name(owner_raw, order_for_row)
        if order_note and not parsed.get("is_entity") and not parsed.get("skip_reason"):
            out["parse_note"] = out.get("parse_note", "") + order_note
        out["first_name"] = parsed["first_name"]
        out["last_name"] = parsed["last_name"]
        out["is_entity"] = parsed["is_entity"]
        out["entity_name"] = parsed["entity_name"]
        out["skip_reason"] = parsed["skip_reason"]
        out["alt_last_names"] = parsed.get("alt_last_names", [])
        if used_defendant_fallback and parsed.get("is_entity") and headers.get("defendant_name_2"):
            alt = _second_defendant_person(_get(raw_row, headers["defendant_name_2"]))
            if alt:
                out["alt_person"] = alt
        if parsed.get("parse_note"):
            out["parse_note"] = out.get("parse_note", "") + parsed["parse_note"]
        if used_defendant_fallback and not out["skip_reason"] and no_owner_column:
            out["parse_note"] = (
                out.get("parse_note", "")
                + "This file has no owner-name column — used the foreclosure case's "
                  "first named defendant as the owner. "
            )
        elif used_defendant_fallback and not out["skip_reason"]:
            out["parse_note"] = (
                out.get("parse_note", "")
                + "Owner name was blank on the tax roll (often a confidentiality "
                  "flag) — used the foreclosure case's own named defendant instead. "
            )

    if out["skip_reason"]:
        return out

    if "address" in headers:
        out["address"] = _strip_float_artifacts(_get(raw_row, headers["address"]))
        if not out["address"] and not out["zip"]:
            _maybe_use_homesteaded_owner_address(out, raw_row, headers)
    else:
        house = _strip_float_artifacts(_get(raw_row, headers.get("house_number")))
        prefix = _get(raw_row, headers.get("prefix_direction"))
        street = _get(raw_row, headers.get("street_name"))
        street_type = _get(raw_row, headers.get("street_type"))
        post = _get(raw_row, headers.get("post_direction"))
        unit_type = _get(raw_row, headers.get("unit_type"))
        unit_num = _strip_float_artifacts(_get(raw_row, headers.get("unit_number")))

        if street.upper() == "PO BOX" or street_type.upper() == "PO BOX":
            out["skip_reason"] = "PO Box address — not a property FOREWARN can match"
            return out

        if not house and not street:
            out["skip_reason"] = "No street address given"
            return out

        address_parts = [house, prefix, street, street_type, post]
        address = " ".join(p for p in address_parts if p)
        if unit_type or unit_num:
            address = f"{address} {unit_type} {unit_num}".strip()
        out["address"] = address

    # A missing zip is NOT an immediate skip anymore (see build order #148,
    # Mario's explicit ask: "if no zip code is provided plug the property
    # into miami dade property appraiser until you get the zip code") —
    # convert_row() has no browser/page access to actually run that lookup
    # itself, so a still-blank zip is deliberately left as-is here and
    # handled downstream by lookup_engine.process_row(), which DOES have a
    # page and can attempt a Property Appraiser owner-name search before
    # ever giving up on the row. Don't reintroduce a hard skip here — that
    # would skip every one of these rows before the new lookup ever gets a
    # chance to run.

    return out


def load_rows(fieldnames, raw_rows) -> list:
    """Convert any supported input schema into the canonical row list,
    matching columns by meaning regardless of naming or order."""
    headers = resolve_headers(fieldnames)

    if not has_name_columns(headers):
        raise ValueError(
            "Couldn't find an owner name column. Expected either 'first_name' "
            "and 'last_name' columns, or a combined owner-name column "
            "(e.g. 'Owner Name 1', 'Owner', or 'Name')."
        )
    if not has_address_columns(headers):
        raise ValueError(
            "Couldn't find an address column. Expected either a combined "
            "'Address' column, or 'House Number'/'Street Name' columns."
        )
    if "zip" not in headers:
        raise ValueError(
            "Couldn't find a zip code column. Expected a column named "
            "'Zip', 'Zip Code', or 'Postal Code'."
        )

    name_order = _detect_name_order(fieldnames)
    return [convert_row(r, headers, name_order) for r in raw_rows]


def build_output_row(row: dict, result: dict) -> dict:
    """Build one output CSV row. 'owner' is the single resolved person that
    was actually searched (not the raw input field, which may list multiple
    co-owners) — falls back to the raw name only for skipped rows that were
    never parsed into a first/last name."""
    owner = f"{row.get('first_name', '')} {row.get('last_name', '')}".strip()
    owner = owner or row.get("owner_name_raw", "")
    return {
        "owner": owner,
        "address": row.get("address", ""),
        "city": row.get("city", ""),
        "state": row.get("state", ""),
        "zip": row.get("zip", ""),
        "phone": result.get("phone", ""),
        "status": result.get("status", ""),
        "notes": result.get("notes", ""),
        "input_owner_name": row.get("owner_name_raw", ""),
        "property": row.get("property_info") or row.get("property_hint", ""),
    }
