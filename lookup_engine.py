"""
Core FOREWARN search/matching logic, shared by the CLI (forewarn_lookup.py)
and the web app (app.py).
"""

import random
import re
import time

from playwright.sync_api import TimeoutError as PWTimeoutError

import crm
from llc_lookup import resolve_entity_owner, find_person_zip_via_sunbiz_officer_search
from property_appraiser import find_property_by_owner_name
# Address-subset-matching helpers live in input_parser.py (see build order
# #158) so app.py's pre-upload CRM dedup check can reuse them without ever
# importing this module (which pulls in playwright.sync_api at load time --
# app.py must never do that eagerly, see build order #120). Behavior here
# is unchanged; only the definitions' home moved.
from input_parser import (normalize, address_tokens, match_address_tokens, text_contains_address,
                          mailing_street_and_zip, text_matches_mailing)

FOREWARN_SEARCH_URL = "https://app.forewarn.com/search"

PHONE_RE = re.compile(r"\b\d{3}-\d{3}-\d{4}\b")
# Accessible name of the SEARCH button. Case-insensitive because MUI
# buttons often show as "Search" in the DOM and get uppercased purely via
# CSS text-transform. Used with get_by_role("button", ...) rather than
# get_by_text() because the button also contains a nested <span>Search</span>,
# which text-based matching resolves as a second, ambiguous match.
SEARCH_BUTTON_RE = re.compile(r"^\s*search\s*$", re.IGNORECASE)
RESULTS_COUNT_RE = re.compile(r"Found\s+(\d+)\s+results?", re.IGNORECASE)
AGE_TAG_RE = re.compile(r"Age\s*\(\s*(?:\d+|N/?A|Unknown)\s*\)", re.IGNORECASE)


def get_result_cards(page):
    return page.get_by_text(AGE_TAG_RE)


def wait_for_results_or_none(page, timeout_ms=15000) -> int:
    try:
        page.wait_for_selector(f"text=/{RESULTS_COUNT_RE.pattern}/i", timeout=timeout_ms)
    except PWTimeoutError:
        return 0
    body_text = page.inner_text("body")
    m = RESULTS_COUNT_RE.search(body_text)
    return int(m.group(1)) if m else 0


def human_pause(low=0.3, high=0.9):
    time.sleep(random.uniform(low, high))


def human_fill(locator, text: str):
    """Types like a person: variable per-character delay, with an
    occasional longer pause, instead of instantly filling the field."""
    locator.click()
    human_pause(0.15, 0.4)
    locator.fill("")
    for ch in text:
        locator.press_sequentially(ch)
        time.sleep(random.uniform(0.07, 0.24))
        if random.random() < 0.12:
            time.sleep(random.uniform(0.25, 0.7))


def run_search(page, first_name, last_name, zip_code):
    page.goto(FOREWARN_SEARCH_URL, wait_until="domcontentloaded")
    human_pause(1.0, 2.2)  # settle in on the fresh page before doing anything
    page.get_by_text("SEARCH BY NAME", exact=False).click()
    human_pause(0.6, 1.4)
    human_fill(page.get_by_label("First Name", exact=True), first_name)
    human_pause(0.25, 0.7)
    human_fill(page.get_by_label("Last Name", exact=True), last_name)
    human_pause(0.25, 0.7)
    human_fill(page.get_by_label("Zip Code", exact=True), zip_code)
    human_pause(0.6, 1.5)
    # FOREWARN added a global top-nav "Search" button (data-testid="nav-search")
    # that now collides with the actual search FORM's own submit button --
    # both match a bare page-wide get_by_role("button", name="Search"), which
    # Playwright correctly refuses to click ambiguously (a real strict-mode
    # error, not a bug in our selector logic). Scope to the form itself,
    # which is where the real submit button lives -- the nav button isn't
    # inside any form. .first is extra defense in case a future FOREWARN
    # change adds a second form too, matching the same defensive pattern
    # already used for Sunbiz's own search button in llc_lookup.py.
    page.locator("form").get_by_role("button", name=SEARCH_BUTTON_RE).first.click()


def extract_first_phone(page) -> str:
    page.get_by_text("Phone Records", exact=False).click()
    try:
        page.wait_for_selector(f"text=/{PHONE_RE.pattern}/", timeout=10000)
    except PWTimeoutError:
        return ""
    body_text = page.inner_text("body")
    match = PHONE_RE.search(body_text)
    return match.group(0) if match else ""


# Upper bound on the extra name x zip searches one LLC row can spend (each is a
# real FOREWARN search against the weekly quota).
MAX_CROSS_COMBO_SEARCHES = 12


def alt_cand_ref(alt_person, candidates):
    """The candidate dict that came from the case's second defendant, if any."""
    if not alt_person or not candidates:
        return None
    for c in candidates:
        if c.get("resolved_via") == "the case's second defendant":
            return c
    return None


def entity_context(row: dict) -> dict:
    """What's known about the property and its owner, used to pick the right
    filing when Sunbiz lists several businesses with the same name (build
    order #246)."""
    return {"address": row.get("address", ""), "city": row.get("city", ""),
            "zip": row.get("zip", ""), "owner_zip": row.get("owner_zip", "")}


def process_row(page, row: dict, debug: bool = False) -> dict:
    # A note input_parser.py may have already attached at parse time (e.g.
    # the owner name was recovered from the case's own Defendant field, or
    # the property address was rebuilt from a homesteaded owner's own
    # mailing address — see build order #141) — surfaced up front so Mario
    # sees exactly what stood in for missing data, same transparency
    # principle as the entity-resolution/zip-substitution notes below.
    entity_note = row.get("parse_note", "")
    candidates = None
    if row.get("is_entity"):
        entity_name = row.get("entity_name", "")
        # app.py's /api/resolve_entities may have already resolved this row
        # via Sunbiz, up front, before FOREWARN login ever happens — the new
        # batch "resolve every LLC first, show me the list for approval"
        # step (see build order #163, Mario: "does it run it behind the
        # scenes real quick for all the llcs at once and then give me the
        # list for approval before we start skip tracing?"). When that's
        # already been done, reuse it rather than loading the same Sunbiz
        # page a second time during the real run — both keys are always set
        # together by app.py (one may be None), so presence, not truthiness,
        # is what marks "already resolved."
        if "_resolved_skip_reason" in row:
            skip_reason = row.get("_resolved_skip_reason")
            candidates = row.get("_resolved_candidates")
        else:
            resolved = resolve_entity_owner(page, entity_name, debug=debug, context=entity_context(row))
            skip_reason = resolved["skip_reason"]
            # resolve_entity_owner may hand back more than one candidate
            # person (e.g. a PA/PLLC's own embedded name, plus an
            # officer/manager fallback) — try the top pick first, and only
            # spend a second real FOREWARN search on a fallback candidate if
            # the first comes back NOT_FOUND, rather than committing to a
            # single guess.
            candidates = resolved.get("candidates") or [
                {"first_name": resolved["first_name"], "last_name": resolved["last_name"],
                 "resolved_via": resolved["resolved_via"]}
            ]
        # The case's second defendant, when it's a plain person tied to this
        # business (build order #224) -- tried last, after every Sunbiz
        # person, and the only option when Sunbiz can't resolve the business
        # at all. Verified against the property's own address (no match_address).
        alt_person = row.get("alt_person")
        if alt_person:
            alt_cand = {"first_name": alt_person["first_name"], "last_name": alt_person["last_name"],
                        "resolved_via": "the case's second defendant"}
            if skip_reason or not candidates:
                entity_note += (f"Sunbiz couldn't resolve '{entity_name}' ({skip_reason or 'no people found'}) "
                                 f"— using the case's other named defendant instead. ")
                skip_reason = None
                candidates = [alt_cand]
            else:
                # Ahead of any lawyer on the LLC (build order #248).
                plain = [c for c in candidates if not c.get("lawyer")]
                lawyers = [c for c in candidates if c.get("lawyer")]
                candidates = plain + [alt_cand] + lawyers
        if skip_reason:
            return {"phone": "", "status": "SKIPPED", "notes": skip_reason}
        primary = candidates[0]
        # Mutate the row itself: build_output_row() reads first/last name
        # back out of it afterward, so the resolved person becomes the
        # "owner" that was actually searched — same as for an individual.
        row["first_name"] = primary["first_name"]
        row["last_name"] = primary["last_name"]
        search_zip = primary.get("zip") or None
        # A registered agent/officer was reached as an LLC's legal contact,
        # not as someone who necessarily ever lived at (or has any real
        # connection to) the property their LLC owns — requiring the
        # PROPERTY's address to show up in their personal FOREWARN Address
        # History is the wrong check and silently rejects real matches (see
        # build order #142). Verify against THEIR OWN on-file address
        # instead, when Sunbiz gave us one.
        match_address = primary.get("address") or None
        if primary is alt_cand_ref(alt_person, candidates):
            entity_note += f"Searching {primary['first_name']} {primary['last_name']} (the case's other named defendant). "
        else:
            entity_note += (f"Resolved via Sunbiz ({primary['resolved_via']}): "
                             f"'{entity_name}' -> {primary['first_name']} {primary['last_name']}. ")
            if primary.get("entity_note"):
                entity_note += primary["entity_note"] + ". "
            if primary.get("lawyer_note"):
                entity_note += primary["lawyer_note"] + ". "
    else:
        # A row can carry the OWNER's own mailing zip straight from the
        # input file (e.g. a "Tax - Owner - Postal Code" column on a
        # foreclosure/tax-roll export) even when they're an individual, not
        # an entity — a defendant in a foreclosure very often no longer
        # lives at the property being foreclosed on, same underlying reason
        # a Sunbiz-resolved registered agent usually doesn't either (see
        # build order #138). `_run_forewarn_search()` explains the
        # substitution in its own notes whenever it's actually used. Match
        # verification for a direct individual owner still correctly stays
        # anchored to the property's own address — unlike an entity's
        # registered agent, a direct owner presumably has some real
        # historical connection to the property they themselves own.
        search_zip = row.get("owner_zip") or None
        match_address = None

    # input_parser.py deliberately no longer skips a row just for missing a
    # zip (see build order #148) — it has no page/browser access to do
    # anything about it. This is the one place that DOES, so a still-blank
    # zip gets one real shot at a Miami-Dade Property Appraiser owner-name
    # search before the row is given up on. `match_address` doubles as the
    # tiebreaker here for an entity row: it's already the Sunbiz-resolved
    # candidate's own registered address (see above), exactly the address
    # Mario said to prefer when the property itself isn't already known.
    if not row["zip"].strip():
        owner_name_for_pa = (row["entity_name"] if row.get("is_entity")
                              else f"{row['last_name']} {row['first_name']}".strip())
        pa_result = find_property_by_owner_name(
            page, owner_name_for_pa, subject_address=row.get("address") or None,
            tiebreaker_address=match_address, debug=debug,
        )
        if pa_result.get("skip_reason"):
            # An LLC row whose Sunbiz people already carry their own zips can
            # still be searched under THOSE (verified against each person's
            # own on-file address) -- only give up when there's nothing at all
            # to search under (build order #212).
            if not (candidates and any(c.get("zip") for c in candidates)):
                return {"phone": "", "status": "SKIPPED", "notes": entity_note + pa_result["skip_reason"]}
            entity_note += ("Couldn't find the property's own zip on Property Appraiser "
                             f"({pa_result['skip_reason'][:160]}...) -- searching under the Sunbiz people's own zips instead. ")
        else:
            row["address"] = pa_result["address"]
            row["city"] = pa_result["city"]
            row["state"] = pa_result["state"]
            row["zip"] = pa_result["zip"]
            entity_note += pa_result.get("note", "")

    # Every (name, zip) pair actually searched for this row, so the
    # cross-product pass below never repeats one (each search is a real,
    # quota-counted FOREWARN lookup).
    tried_combos = set()

    def _combo(first, last, zip_used):
        return (first.strip().lower(), last.strip().lower(), (zip_used or "").strip())

    tried_combos.add(_combo(row["first_name"], row["last_name"], search_zip or row["zip"]))
    if (search_zip or row["zip"]).strip():
        result = _run_forewarn_search(page, row, debug=debug, search_zip=search_zip,
                                       match_address=match_address)
    else:
        result = {"phone": "", "status": "NOT_FOUND", "notes": "No zip to search this person under yet. "}

    # A match with "no phone on record" isn't a finished answer for an LLC row
    # (build order #213): another person on the same Sunbiz record may have a
    # number, so keep going through the rest and only fall back to the
    # no-phone match if nobody else turns one up.
    no_phone_keep = None
    if candidates and result["status"] in ("NOT_FOUND", "FOUND_NO_PHONE"):
        if result["status"] == "FOUND_NO_PHONE":
            no_phone_keep = (dict(result), row["first_name"], row["last_name"])
            entity_note += (f"{row['first_name']} {row['last_name']} matched but FOREWARN has no phone for them "
                             f"— checking the other names on this LLC. ")
        for fallback in candidates[1:]:
            fb_zip = fallback.get("zip") or None
            if not (fb_zip or row["zip"].strip()):
                continue  # nothing to search this person under
            row["first_name"] = fallback["first_name"]
            row["last_name"] = fallback["last_name"]
            search_zip = fb_zip
            match_address = fallback.get("address") or None
            if fallback.get("resolved_via") == "the case's second defendant":
                entity_note += (f"No FOREWARN match for that name — retrying the case's other named "
                                 f"defendant: {fallback['first_name']} {fallback['last_name']}. ")
            else:
                entity_note += (f"No FOREWARN match for that name — retrying via Sunbiz "
                                 f"({fallback['resolved_via']}): {fallback['first_name']} {fallback['last_name']}. ")
            tried_combos.add(_combo(fallback["first_name"], fallback["last_name"], search_zip or row["zip"]))
            result = _run_forewarn_search(page, row, debug=debug, search_zip=search_zip,
                                           match_address=match_address)
            if result["status"] == "FOUND_NO_PHONE" and no_phone_keep is None:
                no_phone_keep = (dict(result), row["first_name"], row["last_name"])
            if result["status"] == "FOUND":
                break
        if result["status"] != "FOUND" and no_phone_keep is not None:
            result = no_phone_keep[0]
            row["first_name"], row["last_name"] = no_phone_keep[1], no_phone_keep[2]

    # Mario (build order #212): "find a zip code and use that zip code against
    # a name until it finds a name, try every combination of names and zip
    # codes (that are on the LLC names not just any name) until we get a hit."
    # Each Sunbiz person above was only searched under their OWN zip. Now,
    # every person tied to THIS LLC is also tried under every zip tied to it:
    # the property's own zip (from the CSV or Property Appraiser) first, then
    # the other people's zips. Names come only from this LLC's Sunbiz record,
    # never from anywhere else. A hit here is verified against the property's
    # own address (strict -- no "unique candidate" shortcut, since this person
    # wasn't searched under their own zip).
    if candidates and result["status"] == "NOT_FOUND":
        zips_for_llc = []
        for z in [row["zip"].strip()] + [(c.get("zip") or "").strip() for c in candidates]:
            if z and z not in zips_for_llc:
                zips_for_llc.append(z)
        extra_runs = 0
        found_in_cross = False
        for z in zips_for_llc:
            for cand in candidates:
                if found_in_cross or extra_runs >= MAX_CROSS_COMBO_SEARCHES:
                    break
                if _combo(cand["first_name"], cand["last_name"], z) in tried_combos:
                    continue
                if not row["zip"].strip() or not row["address"].strip():
                    continue  # no property address to verify against
                row["first_name"] = cand["first_name"]
                row["last_name"] = cand["last_name"]
                tried_combos.add(_combo(cand["first_name"], cand["last_name"], z))
                extra_runs += 1
                entity_note += (f"Also tried {cand['first_name']} {cand['last_name']} under zip {z}. ")
                result = _run_forewarn_search(page, row, debug=debug, search_zip=z, match_address=None)
                if result["status"] != "NOT_FOUND":
                    found_in_cross = True
            if found_in_cross or extra_runs >= MAX_CROSS_COMBO_SEARCHES:
                break
        if extra_runs >= MAX_CROSS_COMBO_SEARCHES and result["status"] == "NOT_FOUND":
            entity_note += (f"(Stopped after {MAX_CROSS_COMBO_SEARCHES} extra name/zip combinations.) ")

    # Last resort before giving up entirely: Mario's own real case (build
    # order #151) — a plain individual owner whose FOREWARN search under
    # every zip already tried came back NOT_FOUND can still be found on
    # Sunbiz under a business record they're an officer/registered agent
    # of, with their own on-file address there, even though nothing in the
    # input CSV pointed at that entity at all. Only spends this extra
    # Sunbiz search once nothing else has worked, and only retries FOREWARN
    # if it turns up a genuinely different zip than what's already failed —
    # a match found here is verified against THIS on-file address, same
    # reasoning as an entity-resolved candidate (see build order #142).
    #
    # `not candidates` scopes this to a genuine plain individual (never
    # `is_entity`) — see build order #160. A row that WAS resolved via
    # Sunbiz's own entity-name search (candidates is truthy, e.g. "7720
    # View Drive Llc" -> registered agent Eddy Sile) already has its
    # person's real address straight from that LLC's own official Sunbiz
    # filing, which is more authoritative than anything a generic
    # officer/registered-agent NAME index search could turn up. Re-searching
    # Sunbiz's officer index for that exact same name is pure redundancy at
    # best (we already exhausted Sunbiz's knowledge of this person via the
    # entity's own page, including nested-company recursion, see build order
    # #138) and a real, confusing regression at worst — Mario hit this
    # live on a real row: URTO correctly resolved "7720 View Drive Llc" to
    # its registered agent "Eddy Sile" (with his own on-file address/zip
    # already extracted), then, when FOREWARN's search for that exact
    # candidate came back NOT_FOUND, ALSO ran this fallback and searched
    # Sunbiz's officer-name index for "Eddy Sile"/"Sile Eddy" all over
    # again — a wasted, confusing extra step that could never improve on
    # data already pulled directly from the real entity's own filing.
    if result["status"] == "NOT_FOUND" and not candidates:
        current_first = row["first_name"].strip()
        current_last = row["last_name"].strip()
        if current_first and current_last:
            sunbiz_person = find_person_zip_via_sunbiz_officer_search(
                page, current_first, current_last, debug=debug)
            candidate_zip = sunbiz_person.get("zip")
            already_tried_zips = {z for z in (search_zip, row["zip"].strip()) if z}
            swap_clause = (" (found under the reversed name order)"
                            if sunbiz_person.get("swapped") else "")
            if candidate_zip and candidate_zip not in already_tried_zips:
                entity_note += (f"FOREWARN found nothing under the zip(s) already tried for "
                                 f"'{current_first} {current_last}' — found them listed on a Sunbiz business "
                                 f"record{swap_clause} with an on-file address in zip {candidate_zip} instead; "
                                 f"retrying FOREWARN under that zip. ")
                result = _run_forewarn_search(page, row, debug=debug, search_zip=candidate_zip,
                                               match_address=sunbiz_person.get("address"))
            elif candidate_zip:
                # Sunbiz does list a record for this name, but at a zip
                # already tried and already failed -- nothing new to search
                # under, but say so plainly rather than leaving this whole
                # step invisible in the notes (see build order #155, Mario's
                # own question: "did URTO check every possible zip code").
                entity_note += (f"Also checked Sunbiz's officer/registered-agent index for "
                                 f"'{current_first} {current_last}'{swap_clause} — it lists a record, but at "
                                 f"zip {candidate_zip}, already tried above. ")
            else:
                entity_note += (f"Also checked Sunbiz's officer/registered-agent index directly for "
                                 f"'{current_first} {current_last}' (both name orders) — "
                                 f"{sunbiz_person.get('skip_reason', 'no additional matching record found')}. ")

    result["notes"] = entity_note + result["notes"]
    return result


def _run_forewarn_search(page, row: dict, debug: bool = False, search_zip: str = None,
                          match_address: str = None) -> dict:
    # Counts once per actual FOREWARN search attempt — this function is only
    # ever reached for rows that weren't skipped (at input-parsing time or,
    # for an entity row, by a failed Sunbiz resolution), so it's an accurate
    # tally of FOREWARN usage rather than every input row.
    try:
        crm.increment_weekly_lookup_count()
    except Exception:
        pass  # never let counter bookkeeping break an actual lookup

    first_name = row["first_name"].strip()
    last_name = row["last_name"].strip()
    address = row["address"].strip()
    zip_code = row["zip"].strip()

    # The SEARCH is run under `search_zip` when one was given (a Sunbiz-
    # resolved person's own zip, which is very often different from the
    # subject property's — a registered agent/officer usually lives
    # somewhere else entirely, see build order #138). MATCH VERIFICATION
    # normally stays anchored to the property's own real address/zip, since
    # that's the address we're trying to prove a direct owner is connected
    # to -- but when `match_address` is given (a Sunbiz-resolved person's
    # OWN on-file address), verification uses THAT instead: this person was
    # reached as an LLC's registered agent/officer, not as someone with any
    # necessary personal connection to the property itself, so requiring the
    # property's address to appear in their FOREWARN history is the wrong
    # check and silently rejects real matches (see build order #142) --
    # confirmed live: FOREWARN's own single returned candidate for "Orlando
    # Landaeta" showed his current on-file address as exactly the Sunbiz
    # registered-agent address used to search, with zero overlap with the
    # unrelated LLC-owned property, yet he was still genuinely the right
    # person to call.
    effective_search_zip = (search_zip or zip_code).strip()
    if match_address:
        # `match_address` is a flat, comma-joined "STREET, CITY STATE ZIP"
        # string (see llc_lookup._clean_address_block()) -- built for
        # DISPLAY in the note below, where showing the full address is
        # exactly what's useful. But address_tokens()'s whole design
        # deliberately excludes city/state from what's REQUIRED to match
        # (see build order #137 -- FOREWARN labels many real addresses
        # under a different city than the county/Sunbiz record uses), and
        # passing the full string straight through silently reintroduces
        # that exact bug for this path specifically: the street-address
        # portion could be a perfect match while a city-label difference
        # (e.g. Sunbiz's "NORTH BAY VILLAGE" vs FOREWARN's own "MIAMI" for
        # the identical physical address) still fails the whole check,
        # since NORTH/BAY/VILLAGE would silently become required tokens.
        # Confirmed live on a real row (build order #161, Mario: "in this
        # case, its the same address") -- only the FIRST comma-segment
        # (the street line _clean_address_block() always puts first) is
        # passed to address_tokens(), matching exactly how the property-
        # address path already only ever passes a bare street address.
        match_street = match_address.split(",")[0].strip()
        required_tokens = match_address_tokens(match_street, effective_search_zip)
        zip_note = (f"Verified against this person's own on-file address ({match_address}) "
                     f"rather than the property's ({address}, {zip_code}) — they were reached "
                     f"via Sunbiz corporate resolution, not as a direct owner. ")
    else:
        required_tokens = match_address_tokens(address, zip_code)
        zip_note = (f"Searched FOREWARN under zip {effective_search_zip} instead of the "
                    f"property's {zip_code} (that's where this person's own address is on file). "
                    if effective_search_zip and effective_search_zip != zip_code else "")

    # The owner's own mailing address from the tax roll is a second address a
    # candidate can be confirmed against (build order #249): a commercial or
    # second-home owner rarely lives at the property, so their history shows
    # where their tax bill goes, not the parcel. Skipped when it's the same
    # street as the property (nothing new to check).
    mail_street, mail_zip = mailing_street_and_zip(row.get("owner_mailing", "") or "",
                                                    row.get("owner_zip", "") or "")
    if mail_street and not mail_street.startswith("PO BOX") and \
            match_address_tokens(mail_street, mail_zip) == match_address_tokens(address, zip_code):
        mail_street = ""

    result = {"phone": "", "status": "NOT_FOUND", "notes": ""}

    run_search(page, first_name, last_name, effective_search_zip)
    count = wait_for_results_or_none(page)

    # A real first/last-name auto-swap retry used to live here (build order
    # #152) -- if the name as given returned zero results, it silently
    # burned a SECOND real FOREWARN search trying it reversed. Removed at
    # Mario's explicit request (build order #162): "It wastes a whole
    # search on forewarn and those are limited." The problem it was solving
    # (a file whose name order turns out to be reversed) is now caught
    # BEFORE any FOREWARN search ever happens at all -- see the Owner
    # Lookup tab's name-review step (`app.py`'s `/api/preview_names`,
    # `templates/index.html`'s `namePreviewOverlay`), which shows every
    # row's First/Last columns side by side and lets Mario click any row to
    # swap it, confirmed once before a single search is spent. Don't
    # reintroduce an automatic FOREWARN-side swap retry here -- that's
    # exactly the wasted-search pattern this build order removed.

    # Mario, from a real row ("Miryam Ravelo Romero", zip 34746) that came
    # back empty under the name as given: "this person has two last names.
    # Typical of hispanics, make sure to only include the second last name
    # to not get thrown off" -- then, narrowing the order: "if and only if
    # the second last name with the first name doesnt bear any fruit, try
    # first name with first last name." A Hispanic double surname (paternal
    # + maternal, e.g. "Ravelo Romero") stored whole in one field can fail
    # FOREWARN's own search, since FOREWARN's real records key on a single
    # surname, not a compound one. This is scoped to `last_name`
    # specifically (never `first_name`) to match exactly what Mario
    # described and observed -- a reversed-field case is now caught by the
    # pre-search name-review step above, before this function is ever
    # reached. Safe from ever causing a wrong-person match: every candidate
    # still has to pass the exact same Address History verification below,
    # so this can only turn a genuine zero-result miss into a real match,
    # never invent one.
    compound_note = ""
    surname_words = last_name.split() if last_name else []
    if count == 0 and first_name and len(surname_words) >= 2:
        second_surname = surname_words[-1]
        first_surname = surname_words[0]

        run_search(page, first_name, second_surname, effective_search_zip)
        count = wait_for_results_or_none(page)
        if count > 0:
            compound_note = (f"'{first_name} {last_name}' returned nothing on FOREWARN -- "
                              f"retried with just the second surname ('{first_name} {second_surname}'), "
                              f"a common Hispanic double-surname case, and that's what returned results. ")
            last_name = second_surname
        else:
            run_search(page, first_name, first_surname, effective_search_zip)
            count = wait_for_results_or_none(page)
            if count > 0:
                compound_note = (f"'{first_name} {' '.join(surname_words)}' returned nothing on FOREWARN or "
                                  f"with the second surname alone -- retried with just the first surname "
                                  f"('{first_name} {first_surname}'), and that's what returned results. ")
                last_name = first_surname

    # A trailing word after the middle name can be a second surname ("GONZALEZ
    # JESUS D RIVERA" -> Rivera). Only tried for a plain owner when everything
    # above returned nothing at all (build order #213) -- the same address check
    # below still has to confirm it.
    if count == 0 and first_name and not row.get("is_entity") and not match_address:
        for alt in row.get("alt_last_names") or []:
            if alt.strip().lower() in (last_name.strip().lower(), *[w.lower() for w in surname_words]):
                continue
            run_search(page, first_name, alt, effective_search_zip)
            count = wait_for_results_or_none(page)
            if count > 0:
                compound_note += (f"'{first_name} {last_name}' returned nothing on FOREWARN -- retried with the "
                                   f"extra surname in the name ('{first_name} {alt}'), and that's what returned results. ")
                last_name = alt
                break

    if count == 0:
        result["notes"] = compound_note + zip_note + "No results returned by FOREWARN for this name/zip."
        return result

    n = get_result_cards(page).count()
    if n == 0:
        # The "Found N results" line can render a moment before the result
        # cards themselves -- counting immediately read 0 cards and gave up on
        # real candidates ("Checked 0 candidate(s)", build order #240).
        try:
            get_result_cards(page).first.wait_for(timeout=10000)
        except PWTimeoutError:
            pass
        n = get_result_cards(page).count()
        if n == 0:
            result["notes"] = (compound_note + zip_note + f"FOREWARN said it found {count} result(s), "
                               "but URTO couldn't read the result cards on the page — try this row again.")
            return result

    # Always verify against each candidate's full Address History rather
    # than the address shown on the results-list card — that card only
    # shows one associated address per person, and trusting it directly
    # risks picking the wrong same-name/same-zip person entirely.
    for i in range(n):
        if debug:
            page.pause()

        # Re-fetch fresh each time: the DOM resets after each back-navigation.
        get_result_cards(page).nth(i).click()
        human_pause(0.4, 1.0)
        page.get_by_text("Address History", exact=False).click()
        try:
            page.wait_for_load_state("domcontentloaded")
        except PWTimeoutError:
            pass
        history_text = page.inner_text("body")

        matched = text_contains_address(history_text, required_tokens)
        matched_mailing = (not matched and bool(mail_street)
                           and text_matches_mailing(history_text, mail_street, mail_zip))
        # Mario, explicit confirmation (build order #161, after his real
        # "Eddy Sile" case): "yes, if it's the only candidate" -- when a
        # Sunbiz-resolved entity candidate is the ONLY name+zip result
        # FOREWARN returns at all, accept it even if their own Address
        # History still doesn't confirm the Sunbiz-listed address -- a
        # registered agent/officer's personal Address History can
        # genuinely never include an address they only ever filed as a
        # legal/business contact, never actually lived at. A unique
        # name+zip hit is already real evidence on its own. Deliberately
        # scoped to entity-resolved candidates only (`match_address` set)
        # -- a direct individual owner (`match_address` is None) still
        # requires the real address match, since that's the actual
        # wrong-property protection build order #30 exists for.
        accept_unmatched_unique = (not matched and not matched_mailing and match_address and n == 1)
        if matched or matched_mailing or accept_unmatched_unique:
            human_pause(0.3, 0.8)
            page.go_back()  # -> summary page
            phone = extract_first_phone(page)
            if compound_note:
                # The surname-only retry is what actually worked -- correct
                # the row's own names so build_output_row() shows the real
                # name, not the original compound-surname guess.
                row["first_name"], row["last_name"] = first_name, last_name
            outcome_note = ("Matched in address history." if matched else
                             f"Matched the owner's mailing address on the tax roll "
                             f"({row.get('owner_mailing', '').strip()}) in their address history, "
                             f"not the property's address." if matched_mailing else
                             "FOREWARN returned exactly one candidate for this name/zip -- accepted "
                             "without an address-history confirmation, since they were reached via "
                             "Sunbiz corporate resolution and a unique name/zip match is real evidence "
                             "on its own.")
            if phone:
                result["phone"] = phone
                result["status"] = "FOUND"
                result["notes"] = compound_note + zip_note + outcome_note
                return result
            result["status"] = "FOUND_NO_PHONE"
            result["notes"] = (compound_note + zip_note + outcome_note.rstrip(".") +
                                 " but no phone on record.")
            return result
        else:
            human_pause(0.3, 0.8)
            page.go_back()  # -> summary page
            page.go_back()  # -> results list
            human_pause(0.3, 0.7)

    result["notes"] = compound_note + zip_note + f"Checked {n} candidate(s), none matched the target address."
    return result
