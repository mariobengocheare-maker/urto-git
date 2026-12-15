"""
Resolves a registered business entity (LLC, Inc, Corp, ...) to a real
person — the registered agent, or failing that an officer/manager — via
Florida's Division of Corporations public entity search (Sunbiz), so a
property owned by an LLC doesn't just get skipped outright.

⚠️ Unverified against the live site. Sunbiz is blocked by this sandbox's
network policy (same restriction noted for FOREWARN in the project docs),
so every selector/label here is best-effort from Sunbiz's known, long-
stable page structure rather than something actually clicked through in
this environment. Treat the first real LLC row Mario runs through this as
the calibration run — use --debug (CLI) to pause with Playwright Inspector
right where the search/detail page loads if anything doesn't match, the
same way FOREWARN's card-click selectors were dialed in.

Deliberately conservative about guessing: if we can't tell whether a name
found on Sunbiz is a person or another company, or can't confidently split
it into first/last, we give up with a clear skip reason rather than take
a wrong guess — the exact same rule this app already applies to ambiguous
owner-name columns (see input_parser.py).
"""

import difflib
import re
import time

from playwright.sync_api import TimeoutError as PWTimeoutError

SUNBIZ_SEARCH_URL = "https://search.sunbiz.org/Inquiry/CorporationSearch/ByName"


class SunbizUnreachable(Exception):
    """The browser couldn't open Sunbiz at all — the window sat on a blank
    page (about:blank) or the connection failed outright. Different from
    "Sunbiz answered but had no match": nothing about the entity itself is
    known yet, so the row should be retried, not reported as a real miss
    (see build order #203)."""


# How many tries each Sunbiz page load gets. The LLC batch job lowers this to
# 1 while it's checking a fresh window / another browser, so a Sunbiz that
# isn't answering is reported in about a minute instead of several.
NAV_ATTEMPTS = 2

_WAITING_PAGE = """<html><body style="margin:0;font-family:Segoe UI,Arial,sans-serif;background:#0b1530;color:#f5e6c4;
display:flex;align-items:center;justify-content:center;height:100vh;text-align:center">
<div><div style="font-size:22px;font-weight:600">URTO is opening Sunbiz&hellip; (try {n} of {total})</div>
<div style="margin-top:10px;font-size:15px;color:#c9d3ea">If this page stays here, Sunbiz isn't answering.
URTO will tell you why in the LLC box &mdash; you don't need to do anything in this window.</div></div></body></html>"""


def _show_waiting_page(page, n: int, total: int) -> None:
    """Puts a short message in the window while Sunbiz loads, instead of a
    blank about:blank page (build order #204). The message stays visible
    until Sunbiz actually answers, so a stuck load explains itself."""
    try:
        # A failed load leaves Chrome's own error page behind, and writing
        # onto that page makes Chrome re-run the failed load, which then
        # collides with our retry. Start from a clean blank page first.
        if not (page.url or "").startswith("about:blank"):
            page.goto("about:blank", timeout=5000)
        page.set_content(_WAITING_PAGE.format(n=n, total=total), timeout=3000)
    except Exception:
        pass


def open_sunbiz_page(page, url: str = SUNBIZ_SEARCH_URL, attempts: int = None,
                     timeout_ms: int = 20000) -> None:
    """Navigates to a Sunbiz page and confirms the browser actually got
    there. Raises SunbizUnreachable after `attempts` tries.

    Waits only for the server's first response ("commit") instead of the
    whole page, so one slow image or script can't make a page that already
    loaded count as a failure; the page's own content is then given its own
    separate chance to finish loading. A plain 20-second timeout used to be
    the only attempt, and Mario hit a batch where every row failed with the
    Chromium window stuck on about:blank (see build order #203)."""
    if attempts is None:
        attempts = NAV_ATTEMPTS
    last = ""
    for i in range(max(1, attempts)):
        _show_waiting_page(page, i + 1, max(1, attempts))
        try:
            page.goto(url, wait_until="commit", timeout=timeout_ms)
        except PWTimeoutError:
            last = f"Sunbiz didn't answer within {timeout_ms // 1000} seconds"
        except Exception as e:
            last = (str(e).strip().splitlines() or ["unknown error"])[0][:200]
            if "interrupted by another navigation" in last:
                # Chrome re-tried the same page on its own (its error page
                # auto-reloads). Give that load a moment and accept it if it
                # really reached Sunbiz.
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
                except Exception:
                    pass
                if "sunbiz" in (page.url or "").lower() and (page.url or "").startswith("http"):
                    return
        else:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=20000)
            except PWTimeoutError:
                pass
            current = page.url or ""
            if current.startswith("http") and "sunbiz" in current.lower():
                return
            last = f"the window stayed on {current or 'a blank page'}"
        if i < attempts - 1:
            time.sleep(4)
    raise SunbizUnreachable(last or "Sunbiz didn't load")


def check_sunbiz_reachable(timeout: float = 12) -> tuple:
    """Asks Sunbiz for its search page straight from Python, outside any
    browser, and says what kind of answer came back. Returns
    (status, detail), status one of:
      "ok"          - Sunbiz served a normal page (2xx/3xx)
      "blocked"     - Sunbiz/Cloudflare refused this connection outright
                      (a block page, a rate-limit page, or a 403/429 that
                      isn't a challenge)
      "challenge"   - Cloudflare's "Just a moment" check (a real browser can
                      sometimes get past it, Python never can)
      "unreachable" - no answer at all (down, or this PC's connection)
    An answer is NOT the same as access: Mario's real case (build order
    #205) was an HTTP 403, which the old version wrongly reported as "this
    PC can reach Sunbiz"."""
    try:
        import requests
        resp = requests.get(SUNBIZ_SEARCH_URL, timeout=timeout,
                            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    except Exception as e:
        return "unreachable", (str(e).strip().splitlines() or ["no answer"])[0][:200]
    code = resp.status_code
    body = (resp.text or "")[:6000].lower()
    title = ""
    m = re.search(r"<title>(.*?)</title>", body, re.S)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()[:80]
    detail = f"HTTP {code}" + (f", page title '{title}'" if title else "")
    if code < 400:
        return "ok", detail
    if any(k in body for k in ("you have been blocked", "access denied", "error code: 1020",
                               "error code: 1015", "rate limited", "you are being rate limited")) or code == 429:
        return "blocked", detail
    if any(k in body for k in ("just a moment", "challenge-platform", "cf-chl", "checking your browser",
                               "verify you are human")):
        return "challenge", detail
    if code in (401, 403):
        return "blocked", detail
    return "unreachable", detail

# Sunbiz sits behind Cloudflare, which can serve a "Just a moment..." bot-
# check interstitial instead of the real page — confirmed live (see build
# order #150, a real skip Mario hit reading exactly this page's title/body).
# Most of these are Cloudflare's automatic, time-based JS challenge (no
# human action needed, just a few seconds for its own script to run and
# redirect) rather than an interactive CAPTCHA, so it's worth waiting out
# rather than giving up on the very first check.
CLOUDFLARE_CHALLENGE_MARKERS = ("just a moment", "checking your browser", "verify you are human")


# Cloudflare Turnstile's simplest mode is a plain "I am human" checkbox
# inside an iframe — Mario reported having to click this by hand (see build
# order #153). This is genuinely different from the automatic, self-
# resolving JS challenge _wait_out_bot_challenge() already waits out below:
# it's a real interactive widget, and this is a best-effort attempt to click
# it, not a CAPTCHA-solving service — it only ever looks for a plain
# checkbox and clicks it once, it makes no attempt at a harder image/puzzle
# challenge. Whether this actually gets past Cloudflare is genuinely
# unconfirmed: Turnstile is specifically built to fingerprint automated
# browsers (Playwright's own CDP connection, `navigator.webdriver`, etc.)
# regardless of whether the window is headed or headless, so it may still
# refuse the click even in Mario's own real, visible Chromium window — the
# only way to know is a real retry on his PC.
_TURNSTILE_FRAME_SELECTORS = [
    "iframe[src*='challenges.cloudflare.com']",
    "iframe[title*='Cloudflare' i]",
    "iframe[title*='challenge' i]",
    "iframe[title*='human' i]",
]


def _try_click_bot_challenge_checkbox(page) -> bool:
    """Looks for a Turnstile-style checkbox inside a known challenge iframe
    and clicks it once. Returns whether it found (and clicked) anything —
    never raises, since a failed attempt here should just fall through to
    the normal "challenge didn't clear" skip_reason, not crash the row."""
    for sel in _TURNSTILE_FRAME_SELECTORS:
        try:
            frame = page.frame_locator(sel)
            checkbox = frame.locator("input[type='checkbox'], [role='checkbox']").first
            checkbox.wait_for(state="visible", timeout=1000)
            checkbox.click(timeout=3000)
            return True
        except Exception:
            continue
    return False


def _wait_out_bot_challenge(page, max_wait_seconds: float = 25) -> bool:
    """Polls the page's title for up to max_wait_seconds, returning True once
    it no longer looks like a Cloudflare-style bot-check interstitial (or
    never did). Most of these clear on their own within a few seconds (the
    automatic JS challenge, see build order #150) — but if it's still
    showing partway through the wait, makes ONE attempt to click through a
    plain Turnstile checkbox (see _try_click_bot_challenge_checkbox above)
    before continuing to wait out whatever's left of the budget, in case
    that click's own redirect/reload takes a moment to settle. False means
    it's still showing after all of that — most likely a harder challenge
    (an image puzzle) that no amount of waiting or a plain checkbox click
    can get through."""
    deadline = time.time() + max_wait_seconds
    click_after = time.time() + min(8.0, max_wait_seconds / 2)
    click_attempted = False
    while True:
        try:
            title = page.title().strip().lower()
        except Exception:
            return True  # can't read the page at all -- let the normal flow's own diagnostics handle it
        if not any(marker in title for marker in CLOUDFLARE_CHALLENGE_MARKERS):
            return True
        now = time.time()
        if not click_attempted and now >= click_after:
            click_attempted = True
            if _try_click_bot_challenge_checkbox(page):
                time.sleep(2.0)  # let a real click's own redirect/reload settle
                continue
        if now >= deadline:
            return False
        time.sleep(1.5)

# Sunbiz's own long-stable section headers on an entity detail page. Text-
# anchored extraction (rather than CSS classes/ids we can't verify) so this
# survives minor markup changes.
REGISTERED_AGENT_LABEL = re.compile(r"Registered Agent Name\s*&?\s*Address", re.IGNORECASE)
OFFICER_SECTION_LABELS = [
    re.compile(r"Authorized Person\(?s?\)?\s*Detail", re.IGNORECASE),  # LLCs
    re.compile(r"Officer\s*/?\s*Director\s*Detail", re.IGNORECASE),     # Corporations
]
NEXT_SECTION_LABEL = re.compile(
    r"(Registered Agent Name|Authorized Person|Officer\s*/?\s*Director|"
    r"Annual Reports|Document Images|Name History|Filing Information)",
    re.IGNORECASE,
)

# A 5-digit zip (optionally +4) inside a Sunbiz address block — used so a
# FOREWARN search for a Sunbiz-resolved person can be run under THEIR OWN
# zip code, not the subject property's, since a registered agent/officer
# very often lives somewhere else entirely (see build order #138).
ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")

# Common registered-agent *service* companies (not a real person) — checked
# in addition to the generic entity-suffix check, since firms like these
# often don't contain a token like "LLC"/"INC" in their commercial name.
# These are professional registrars, not another link in a real ownership
# chain — never worth recursing into (see _is_agent_service_firm below).
AGENT_SERVICE_KEYWORDS = [
    "REGISTERED AGENT", "CORPORATION SERVICE COMPANY", "CT CORPORATION",
    "COGENCY GLOBAL", "INCORP SERVICES", "NORTHWEST REGISTERED",
    "NATIONAL REGISTERED AGENTS", "LEGALINC", "ZENBUSINESS", "LEGALZOOM",
    "ROCKET LAWYER", "HARBOR COMPLIANCE", "RASI",
]

# A Sunbiz-extracted "person" name that's actually a law firm/practice name
# (e.g. a PA/PLLC name like "Valdes Firm" that _try_extract_pa_person happily
# parses as First="Firm" Last="Valdes", since "FIRM" isn't a registered-
# entity suffix ENTITY_TOKENS would ever catch) — not a real person to spend
# a FOREWARN search on. Deliberately narrow (Mario's own two examples) and
# only ever used to drop ONE candidate out of the list `resolve_entity_owner`
# builds, never to skip the whole entity by itself — if Sunbiz also lists a
# real individual (an officer/manager, a different PA name, ...), that
# person is still tried exactly as before (see build order #153, and Mario's
# own explicit correction: an entity with one law-firm-shaped name AND one
# real officer name should still resolve via the real one, which it already
# did — this only closes the gap where the firm-shaped name was the ONLY
# candidate and would otherwise have been searched on FOREWARN for nothing).
FIRM_NAME_TOKENS = {"FIRM", "LAW"}


def _looks_like_firm_name(first_name: str, last_name: str) -> bool:
    return bool({first_name.strip().upper(), last_name.strip().upper()} & FIRM_NAME_TOKENS)


# How many extra Sunbiz entities we'll follow when a registered agent or
# officer/manager turns out to be itself another company (e.g. an LLC's
# manager is another LLC) rather than an individual. Bounded so a chain of
# holding companies (or two entities that name each other) can't turn one
# input row into an unbounded number of real Sunbiz page loads.
MAX_ENTITY_RESOLUTION_DEPTH = 2


_STATE_ZIP_RE = re.compile(r"\b[A-Z]{2}[ ,]+(\d{5})(?:-\d{4})?\b")


def _extract_zip(text: str) -> str:
    """The zip in a block of Sunbiz address text, or ''. Taken from right
    after the state ("MIAMI, FL 33156"), never the first 5-digit number:
    a 5-digit house number ("12945 SW 74th Court") used to be read as the
    zip, wasting FOREWARN searches under zips like 12945 and 77300 (build
    order #240). Falls back to a 5-digit number that doesn't start a line."""
    text = text or ""
    m = _STATE_ZIP_RE.search(text.upper())
    if m:
        return m.group(1)
    for line in text.splitlines():
        for z in ZIP_RE.finditer(line):
            if line[:z.start()].strip():
                return z.group(1)
    return ""


def _strip_first_line(text: str, first_line: str) -> str:
    """Returns `text` with its first occurrence of `first_line` (a name line
    already pulled out separately) removed, leaving just the lines that
    follow it — used to isolate a registered agent's ADDRESS lines from the
    name line sitting right above them in the same section block."""
    if not first_line:
        return text
    idx = text.find(first_line)
    return text[idx + len(first_line):] if idx != -1 else text


def _clean_address_block(text: str) -> str:
    """Collapses a multi-line Sunbiz address block (street line, then city/
    state/zip line) into one flat comma-joined string suitable for both
    address_tokens() matching and showing in a note. Blank lines dropped."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return ", ".join(lines)


def _is_agent_service_firm(name: str) -> bool:
    return any(kw in name.upper() for kw in AGENT_SERVICE_KEYWORDS)


def _looks_like_company(name: str) -> bool:
    from input_parser import ENTITY_TOKENS  # local import avoids a cycle at module load

    upper = name.upper()
    if _is_agent_service_firm(upper):
        return True
    # Strip periods WITHOUT inserting a space first, so a dotted abbreviation
    # like "P.A." or "L.L.C." collapses to "PA"/"LLC" instead of splitting
    # into single letters ("P", "A") that never match ENTITY_TOKENS. Other
    # punctuation (commas/parens/asterisks) still becomes a space to keep
    # separating real name components.
    tokens = re.sub(r"[().,*]", " ", upper.replace(".", "")).split()
    return any(t in ENTITY_TOKENS for t in tokens)


# Professional-entity suffixes Florida requires an individual licensed
# professional (attorney, doctor, CPA, ...) to form their own practice under
# — the entity name itself IS that person's own legal name, not some
# unrelated company. "EUGENIO DUARTE, P.A." is Eugenio Duarte's own firm.
PA_STYLE_SUFFIXES = {"PA", "PLLC", "PC", "PL", "CHTD", "CHARTERED"}


# A registered agent or officer listed as an attorney: "SMITH, JOHN, ESQ.",
# "JOHN SMITH ESQ", "SMITH, JOHN ESQUIRE".
_LAWYER_TITLE_RE = re.compile(r",?\s*\b(ESQ|ESQUIRE)\b\.?", re.I)


def _strip_lawyer_title(name: str) -> tuple:
    """Removes an Esq./Esquire title. Returns (name without it, True if it
    was there)."""
    cleaned = _LAWYER_TITLE_RE.sub(" ", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,")
    return cleaned, cleaned != re.sub(r"\s+", " ", (name or "")).strip(" ,")


def _parse_lawyer_name(name: str) -> dict:
    """A name that carried Esq.: 'LAST, FIRST' when there's a comma, else
    the plain 'First Last' order attorneys write their own names in (same
    rules as a P.A. name, so a list of partners is never read as one
    person)."""
    if "," in name:
        return _split_person_name(name)
    return _try_extract_pa_person(name + " PA")


def order_lawyers_last(candidates: list) -> tuple:
    """Mario: a lawyer (Esq., or a P.A./PLLC name) is only searched first
    when they're the only contact on the LLC; otherwise every other name
    goes first and the lawyer is the last fallback (build order #248).
    Returns (reordered candidates, note for the results)."""
    lawyers = [c for c in candidates if c.get("lawyer")]
    others = [c for c in candidates if not c.get("lawyer")]
    if not lawyers:
        return candidates, ""
    names = ", ".join(f"{c['first_name']} {c['last_name']}" for c in lawyers)
    if others:
        note = (f"Skipped lawyer {names} (tried last) — searching the LLC's other "
                f"{'person' if len(others) == 1 else 'people'} first")
    else:
        note = f"The only contact on the LLC is a lawyer ({names}) — searching them"
    return others + lawyers, note


def _try_extract_pa_person(name: str) -> dict:
    """Strips a trailing PA_STYLE_SUFFIXES token and reads the remaining
    tokens as the professional's own plain 'First [Middle] Last' name (this
    is a naming CONVENTION, not a per-name guess — same class of evidence-
    based extraction as input_parser.py's trust-name handling). Only fires
    when a recognized suffix is actually the last token; never guesses word
    order on a bare, un-suffixed name."""
    upper = name.upper().replace(".", "")
    tokens = re.sub(r"[(),*]", " ", upper).split()
    if not tokens or tokens[-1] not in PA_STYLE_SUFFIXES:
        return {"first_name": "", "last_name": "", "ok": False}
    core = tokens[:-1]
    # "SMITH, JOHN P.A." keeps Sunbiz's own LAST, FIRST comma before the
    # suffix; read it that way instead of as "Smith John".
    before_suffix = re.sub(r"[\s,]*\b" + re.escape(tokens[-1]) + r"\b[\s.,]*$", "", upper).strip(" ,")
    if "," in before_suffix:
        return _split_person_name(before_suffix)
    # A multi-partner firm ("NEIMAN & INTERIAN, PLLC") names more than one
    # person — there's no single individual to extract, so don't guess.
    if len(core) < 2 or "&" in core:
        return {"first_name": "", "last_name": "", "ok": False}
    # Three or more words is usually several partners' surnames ("CUNNINGHAM
    # MILLER RHYNE PA" was searched as "Cunningham Rhyne", build order #240).
    # Only read it as one person when there's a middle initial or the first
    # word is a common first name ("JOHN ALLEN SMITH PA").
    if len(core) >= 3:
        from name_hints import is_common_first_name
        if not (any(len(t) == 1 for t in core[1:-1]) or is_common_first_name(core[0])):
            return {"first_name": "", "last_name": "", "ok": False}
    return {"first_name": core[0].title(), "last_name": core[-1].title(), "ok": True}


_NAME_SUFFIXES = {"JR", "SR", "II", "III", "IV", "V"}


def _split_person_name(name: str) -> dict:
    """Sunbiz lists officer/agent individuals as 'LAST, FIRST [MIDDLE]'. Only
    parse when that comma convention is actually present — never guess word
    order on a bare 'A B' pair, the same caution input_parser.py uses for
    the general owner-name column.

    Someone with a generational suffix is often listed as a THIRD
    comma-separated segment instead — 'LAST, SUFFIX, FIRST [MIDDLE]' (e.g.
    'HACKETT, II, JOHN') — which a plain split-on-first-comma mangles into
    a garbage name (the suffix segment gets swallowed into "first name").
    Detected and handled as its own case rather than guessed at generically."""
    name = name.strip()
    if "," not in name:
        return {"first_name": "", "last_name": "", "ok": False}
    parts = [p.strip() for p in name.split(",")]
    if len(parts) == 3 and parts[1].upper().rstrip(".") in _NAME_SUFFIXES:
        last, rest = parts[0], parts[2]
    else:
        last, _, rest = name.partition(",")
        rest = rest.strip()
    rest_tokens = rest.split()
    if not last.strip() or not rest_tokens:
        return {"first_name": "", "last_name": "", "ok": False}
    return {"first_name": rest_tokens[0].title(), "last_name": last.strip().title(), "ok": True}


def _section_text(body_text: str, label_pattern) -> str:
    """Body text from `label_pattern` up to whichever known section label
    comes next (or end of text)."""
    m = label_pattern.search(body_text)
    if not m:
        return ""
    tail = body_text[m.end():]
    next_m = NEXT_SECTION_LABEL.search(tail)
    return tail[: next_m.start()] if next_m else tail


def _first_nonblank_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _officer_candidate_blocks(section_text: str) -> list:
    """Sunbiz's Authorized Person(s)/Officer section repeats short blocks of
    (Title, Name, Address...) lines per person — a title line is a short
    one/two-letter code (MGR, AMBR, P, VP, S, D, T, CP...), and the name is
    the next non-blank line after it. Returns (name, block_text) pairs —
    block_text is that person's own trailing lines (their address, notably
    their own zip) up to the next title code, so a zip can be attributed to
    THE RIGHT specific officer rather than anywhere in a section that can
    list several people with different addresses."""
    lines = [l.strip() for l in section_text.splitlines()]
    # "Title MGR", "Title AMBR", but also spelled-out titles on newer filings
    # ("Title Authorized Member", "Title Manager", "Title P/D") -- a short
    # code only used to be accepted, which skipped whole LLCs (build order #249).
    title_re = re.compile(r"^(Title\b.{0,40}|[A-Z]{1,4})$")
    blocks = []
    i, n = 0, len(lines)
    while i < n:
        if lines[i] and title_re.match(lines[i]):
            j = i + 1
            while j < n and not lines[j]:
                j += 1
            if j < n:
                name = lines[j]
                k = j + 1
                while k < n and not (lines[k] and title_re.match(lines[k])):
                    k += 1
                blocks.append((name, "\n".join(lines[j + 1:k])))
                i = k
                continue
        i += 1
    return blocks


# Legal endings that don't change which business a name means. "WHITE AND
# BLUE LLC" on the tax roll can be "WHITE & BLUE CORP" on Sunbiz (build
# order #249).
_LEGAL_ENDINGS = {"LLC", "LC", "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY",
                  "LTD", "LIMITED", "LP", "LLP", "LLLP", "PA", "PLLC", "PL", "PC"}


def _core_name(name: str) -> str:
    s = (name or "").upper().replace("&", " AND ").replace(".", "")
    toks = re.sub(r"[^A-Z0-9]+", " ", s).split()
    while toks and toks[-1] in _LEGAL_ENDINGS:
        toks.pop()
    if toks and toks[0] == "THE":
        toks = toks[1:]
    return "".join(toks)


# Score given to a "same name, different legal ending" match: high enough to
# be treated like a same-name tie (>= 0.95), below an exact match (1.0).
CORE_NAME_SCORE = 0.96


def _result_link_matches(page, entity_name: str) -> list:
    """Scores every link on a Sunbiz results list against entity_name.
    Returns [(score, index, text)] for links that look like a real match,
    best first. Also leaves the non-matching names Sunbiz showed in
    _click_best_match.seen for the "No matching entity" note."""
    target = re.sub(r"[^A-Z0-9]", "", entity_name.upper())
    target_core = _core_name(entity_name)
    seen, matches = [], []
    links = page.get_by_role("link")
    count = links.count()
    for i in range(min(count, 60)):  # cap: result pages can be long
        text = links.nth(i).inner_text().strip()
        if not text or len(text) < 3:
            continue
        candidate = re.sub(r"[^A-Z0-9]", "", text.upper())
        if not candidate:
            continue
        if candidate == target:
            matches.append((1.0, i, text))
            continue
        seen.append(text)
        if target_core and _core_name(text) == target_core:
            matches.append((CORE_NAME_SCORE, i, text))
            continue
        if target in candidate or candidate in target:
            score = min(len(target), len(candidate)) / max(len(target), len(candidate))
            if score >= 0.6:
                matches.append((score, i, text))
        else:
            # A near-identical spelling ("KROME GROWN FARM CORP" vs "KROME
            # GROWN FARMS CORP"): accepted only at a very high similarity, so
            # a different business is never opened by mistake (build order #213).
            ratio = difflib.SequenceMatcher(None, target, candidate).ratio()
            if ratio >= 0.92:
                matches.append((max(ratio * 0.97, 0.6), i, text))
    _click_best_match.seen = seen[:8]
    matches.sort(key=lambda m: (-m[0], m[1]))
    return matches


def _click_best_match(page, entity_name: str) -> bool:
    """Clicks the search-results link whose text best matches entity_name.
    Returns False if nothing looks like a real match (rather than guessing
    and opening an unrelated entity)."""
    matches = _result_link_matches(page, entity_name)
    if not matches:
        return False
    page.get_by_role("link").nth(matches[0][1]).click()
    return True


# How many same-name businesses are opened to find the right one.
MAX_SAME_NAME_ENTITIES = 6


def _entity_context_score(body_text: str, context: dict) -> tuple:
    """How well one Sunbiz filing fits the property being looked up (build
    order #246). Sunbiz can list several businesses with the exact same
    name ("CNE INVESTMENTS, LLC" and "CNE INVESTMENTS,LLC"); the right one
    is the one whose addresses point at this property or its owner: the
    property's own street address or zip, the owner's mailing zip from the
    tax roll, the property's city. Active status and a newer filing only
    break ties. Returns (score, [reasons], status, date_filed)."""
    up = " ".join((body_text or "").upper().split())
    ctx = context or {}
    score, reasons = 0, []
    addr = (ctx.get("address") or "").upper()
    m = re.match(r"\s*(\d+)\s+(.*)", addr)
    if m:
        number = m.group(1)
        words = [w for w in re.sub(r"[^A-Z0-9 ]", " ", m.group(2)).split()
                 if w not in ("N", "S", "E", "W", "NE", "NW", "SE", "SW") and len(w) > 1]
        if words and re.search(rf"\b{number}\s+(?:[NSEW]{{1,2}}\s+)?{re.escape(words[0])}", up):
            score += 5
            reasons.append(f"the property's address ({number} {words[0].title()})")
    pzip = (ctx.get("zip") or "").strip()[:5]
    ozip = (ctx.get("owner_zip") or "").strip()[:5]
    if pzip and re.search(rf"\b{pzip}\b", up):
        score += 3
        reasons.append(f"the property's zip {pzip}")
    if ozip and ozip != pzip and re.search(rf"\b{ozip}\b", up):
        score += 3
        reasons.append(f"the owner's mailing zip {ozip}")
    # The checks above are the "obvious parallels". A city match is weaker:
    # it only says the filing is nearby, which distance (below) measures
    # better, so it isn't part of `strong`.
    strong = score
    city = (ctx.get("city") or "").strip().upper()
    if len(city) > 3 and city in up:
        score += 1
        reasons.append(f"the city {city.title()}")
    sm = re.search(r"\bSTATUS\s+(ACTIVE|INACTIVE|INACT)\b", up)
    status = sm.group(1) if sm else ""
    dm = re.search(r"DATE FILED\s+(\d{2})/(\d{2})/(\d{4})", up)
    filed = f"{dm.group(3)}-{dm.group(1)}-{dm.group(2)}" if dm else ""
    return score, reasons, status, filed, strong


# ---- Distance from a filing's addresses to the property ----
# Mario: when none of the same-name filings names the property, its zip or
# the owner's mailing zip, use the one whose address is closest to the
# property (someone who lives near the business in the Keys, say, but not at
# it). Distances are between zip code centers (fl_zip_centroids.csv): a
# filing address outside Florida counts as far away.
_FL_ZIPS = None
OUT_OF_STATE_MILES = 3000.0


def _fl_zip_location(zip_code: str):
    global _FL_ZIPS
    if _FL_ZIPS is None:
        _FL_ZIPS = {}
        try:
            from pathlib import Path
            with open(Path(__file__).parent / "fl_zip_centroids.csv", encoding="utf-8") as f:
                for line in f:
                    parts = line.strip().split(",")
                    if len(parts) == 3 and parts[0].isdigit():
                        _FL_ZIPS[parts[0]] = (float(parts[1]), float(parts[2]))
        except OSError:
            pass
    return _FL_ZIPS.get((zip_code or "")[:5])


def _miles_between(a, b) -> float:
    import math
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _filing_distance(body_text: str, property_zip: str):
    """(miles, zip) for the filing address nearest the property, judging by
    every "STATE ZIP" on the filing (principal, mailing, registered agent,
    officers). None when the property's zip or the filing's zips can't be
    placed."""
    home = _fl_zip_location(property_zip)
    if not home:
        return None
    up = " ".join((body_text or "").upper().split())
    best = None
    for st, z in re.findall(r"\b([A-Z]{2})\s+(\d{5})(?:-\d{4})?\b", up):
        if st == "FL":
            loc = _fl_zip_location(z)
            if not loc:
                continue
            miles = _miles_between(home, loc)
        else:
            miles = OUT_OF_STATE_MILES
        if best is None or miles < best[0]:
            best = (miles, z if st == "FL" else f"{st} {z}")
    return best


def _pick_same_name_entity(page, entity_name: str, context: dict) -> tuple:
    """On a results list, finds the right filing when Sunbiz has more than
    one business with the same name. Returns (body_text, note) for the page
    to resolve, (None, "") when there's no match at all. With one match it
    just opens it, as before."""
    matches = _result_link_matches(page, entity_name)
    if not matches:
        return None, ""
    top = matches[0][0]
    tied = [m for m in matches if m[0] >= top - 0.02 and m[0] >= 0.95][:MAX_SAME_NAME_ENTITIES]
    links = page.get_by_role("link")
    ending_note = ""
    if top == CORE_NAME_SCORE:
        ending_note = (f"Sunbiz has no business named exactly '{entity_name}' — used "
                       f"'{matches[0][2]}' (same name, different ending like LLC/Inc/Corp); "
                       f"double-check this one")
    if len(tied) < 2:
        links.nth(matches[0][1]).click()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except PWTimeoutError:
            pass
        return page.inner_text("body"), ending_note

    from urllib.parse import urljoin
    base = page.url
    urls = []
    for _, i, text in tied:
        try:
            href = links.nth(i).get_attribute("href") or ""
        except Exception:
            href = ""
        if href:
            urls.append((urljoin(base, href), text))
    scored = []
    for url, text in urls:
        try:
            open_sunbiz_page(page, url)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except PWTimeoutError:
                pass
            body = page.inner_text("body")
        except Exception:
            continue
        if not REGISTERED_AGENT_LABEL.search(body):
            continue
        sc, reasons, status, filed, strong = _entity_context_score(body, context)
        dist = _filing_distance(body, (context or {}).get("zip", ""))
        scored.append({"score": sc, "strong": strong, "reasons": reasons, "active": status == "ACTIVE",
                       "filed": filed, "body": body, "text": text, "dist": dist})
    if not scored:
        # Couldn't open the individual filings — fall back to the first one.
        page.goto(base)
        links = page.get_by_role("link")
        links.nth(tied[0][1]).click()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except PWTimeoutError:
            pass
        return page.inner_text("body"), ""
    body, note = _choose_filing(scored, entity_name)
    if ending_note:
        note = (note.replace(f"named '{entity_name}'",
                             f"named like '{entity_name}' (none with exactly that ending — LLC/Inc/Corp)", 1)
                if note else ending_note)
        if "double-check" not in note:
            note += "; double-check this one"
    return body, note


def _choose_filing(scored: list, entity_name: str) -> tuple:
    """Order: an obvious parallel (the property's address or zip, the owner's
    mailing zip) first; then the filing whose nearest address is closest to
    the property; then the property's city; then active, then newest.
    Returns (body_text, note)."""
    far = float("inf")
    scored = sorted(scored, key=lambda e: (-e["strong"], e["dist"][0] if e["dist"] else far,
                                           -e["score"], not e["active"], _neg_date(e["filed"])))
    best = scored[0]
    n = len(scored)
    filed = f" filed {best['filed'][:4]}" if best["filed"] else ""
    others = [e for e in scored[1:] if e["dist"]]
    if best["strong"] > 0:
        why = " and ".join(best["reasons"][:3])
        note = (f"Sunbiz has {n} businesses named '{entity_name}' — used the one{filed} "
                f"whose filing mentions {why}")
    elif best["dist"] and (not others or others[0]["dist"][0] - best["dist"][0] >= 1):
        miles, z = best["dist"]
        def say(m):
            return "out of state" if m >= OUT_OF_STATE_MILES else f"about {max(1, round(m))} miles away"
        other_txt = (f"; the next closest is {say(others[0]['dist'][0])}" if others else "")
        note = (f"Sunbiz has {n} businesses named '{entity_name}' and none mention this property, its zip "
                f"or the owner's mailing zip — used the one{filed} with an address closest to the property "
                f"(zip {z}, {say(miles)}{other_txt})")
        if miles > 50:
            note += "; double-check this one"
    else:
        why = "the active one" if best["active"] else "the most recently filed one"
        note = (f"Sunbiz has {n} businesses named '{entity_name}' and none mention this "
                f"property's address or zip — used {why}{filed}; double-check this one")
    return best["body"], note


def _neg_date(d: str) -> str:
    # Sorts newer dates first in an ascending sort.
    return "".join(chr(ord("9") - ord(c) + ord("0")) if c.isdigit() else c for c in (d or "0000-00-00"))
    return best["body"], note


def _resolve_nested_company(page, company_name: str, debug: bool, visited: set, depth: int,
                            context: dict = None) -> list:
    """Recurses into a company found as a registered agent or officer/
    manager (e.g. an LLC's own manager is another LLC), so a real person can
    still be found further down the ownership chain instead of giving up the
    moment the first name found isn't a person. Bounded by
    MAX_ENTITY_RESOLUTION_DEPTH and a `visited` set of already-seen entity
    names (both per the module docstring's shared caution: don't guess, and
    don't let a cycle between two entities that name each other loop
    forever). Returns a (possibly empty) list of candidate dicts, each
    tagged with the chain it came through."""
    if depth >= MAX_ENTITY_RESOLUTION_DEPTH or _is_agent_service_firm(company_name):
        return []
    key = re.sub(r"[^A-Z0-9]", "", company_name.upper())
    if not key or key in visited:
        return []
    visited.add(key)
    nested = resolve_entity_owner(page, company_name, debug=debug, context=context,
                                  _visited=visited, _depth=depth + 1)
    if nested["skip_reason"]:
        return []
    # A law practice ("SMITH LAW GROUP PA") found as an agent or manager:
    # whoever is behind it is a lawyer too, so they go last.
    toks = re.sub(r"[(),*]", " ", company_name.upper().replace(".", "")).split()
    is_practice = bool(toks) and toks[-1] in PA_STYLE_SUFFIXES
    tagged = []
    for c in nested.get("candidates") or []:
        c = {k: v for k, v in c.items() if k != "lawyer_note"}
        tagged.append({**c, "lawyer": bool(c.get("lawyer") or is_practice),
                       "resolved_via": f"{c['resolved_via']}, via nested entity '{company_name}'"})
    return tagged


def resolve_entity_owner(page, entity_name: str, debug: bool = False, context: dict = None,
                          _visited: set = None, _depth: int = 0) -> dict:
    """Attempts to resolve `entity_name` to a real person via Sunbiz.

    Returns {"first_name", "last_name", "resolved_via", "skip_reason"} —
    skip_reason is set (and the name fields blank) whenever resolution
    can't be done with confidence. Each entry in "candidates" also carries
    a "zip" (the person's own address zip on file with Sunbiz, when one
    could be read) — the caller should search FOREWARN under THAT zip
    rather than the subject property's, since a registered agent/officer
    very often lives somewhere else entirely (see build order #138) — and
    an "address" (that same address, cleaned to one flat string), which the
    caller should verify a FOREWARN candidate's Address History against
    INSTEAD of the subject property's address: this person was reached as
    an LLC's registered agent/officer, not as someone who ever necessarily
    lived at (or had any real connection to) the property itself, so
    requiring the property's address to show up in their personal history
    is the wrong check entirely and silently rejects real matches (see
    build order #142).

    `context` ({"address", "city", "zip", "owner_zip"} of the row being
    looked up) picks the right filing when Sunbiz has several businesses
    with the same name — see _pick_same_name_entity() (build order #246).
    When that happened, the result carries "entity_note" explaining which
    one was used, and each candidate's "resolved_via" says so too.

    `_visited`/`_depth` are internal recursion state for following a
    registered agent or officer/manager that's itself another company —
    callers should never pass these themselves.
    """
    visited = _visited if _visited is not None else set()
    try:
        try:
            open_sunbiz_page(page)
        except SunbizUnreachable as e:
            return {"first_name": "", "last_name": "", "resolved_via": "", "unreachable": True,
                    "skip_reason": f"Couldn't open Sunbiz ({e}) — this row will be tried again"}

        # A slow client-side render (not just the initial HTML) could still
        # be filling in the search form after domcontentloaded fires — give
        # it a real chance to settle before giving up on finding an input.
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except PWTimeoutError:
            pass

        # Sunbiz can answer with a Cloudflare "Just a moment..." bot-check
        # instead of the real search page — give its own automatic JS
        # challenge a real chance to clear before ever looking for a search
        # box that genuinely isn't there yet (see build order #150).
        cleared = _wait_out_bot_challenge(page)
        if cleared:
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except PWTimeoutError:
                pass

        # Best-effort search-box locator — label text and known ids first,
        # falling back progressively to any visible input Sunbiz's markup
        # exposes, regardless of its exact type/attributes (see build order
        # #147 — a real live-site skip Mario hit here with every one of the
        # narrower selectors below coming up empty).
        search_box = None
        for getter in (
            lambda: page.get_by_label(re.compile("entity name", re.IGNORECASE)),
            lambda: page.locator("#SearchTerm"),
            lambda: page.get_by_role("textbox").first,
            lambda: page.locator("input[type=search]:visible").first,
            lambda: page.locator("input[type=text]:visible").first,
            lambda: page.locator("input:visible").first,
        ):
            try:
                loc = getter()
                if loc.count() > 0:
                    search_box = loc.first
                    break
            except Exception:
                continue
        if search_box is None:
            # A black-box "couldn't find it" with no further detail meant
            # every future occurrence needed Mario to reproduce it live and
            # screenshot it before anything could be fixed. Capturing what
            # Sunbiz actually served instead (a CAPTCHA/rate-limit
            # interstitial, a cookie-consent overlay, a maintenance notice,
            # or genuinely changed markup) turns this into something
            # diagnosable straight from the results CSV's own Notes column.
            try:
                title = page.title()
                diag = (f"page title: '{title}', url: {page.url}, "
                        f"body starts: '{page.inner_text('body')[:200].strip()}'")
            except Exception:
                title = ""
                diag = "(could not read the page itself for diagnostics)"
            if not cleared or any(m in title.strip().lower() for m in CLOUDFLARE_CHALLENGE_MARKERS):
                return {"first_name": "", "last_name": "", "resolved_via": "",
                        "skip_reason": f"Sunbiz showed a bot-check page that didn't clear in time (this is Sunbiz's "
                                       f"own Cloudflare protection, not a real code problem) — try this row again "
                                       f"later, or on its own in a smaller batch — {diag}"}
            return {"first_name": "", "last_name": "", "resolved_via": "",
                    "skip_reason": f"Could not find Sunbiz's search box (page layout may have changed) — {diag}"}

        if debug:
            page.pause()

        search_box.click()
        search_box.fill(entity_name)

        clicked_search = False
        for getter in (
            lambda: page.get_by_role("button", name=re.compile("search", re.IGNORECASE)),
            lambda: page.get_by_text(re.compile(r"^\s*search\s*$", re.IGNORECASE)),
        ):
            try:
                loc = getter()
                if loc.count() > 0:
                    loc.first.click()
                    clicked_search = True
                    break
            except Exception:
                continue
        if not clicked_search:
            search_box.press("Enter")  # generic fallback that works on almost any search form

        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except PWTimeoutError:
            pass

        if debug:
            page.pause()

        # If Sunbiz went straight to a single entity's detail page (exact
        # unique match), there's nothing to click through — check for the
        # registered-agent label before assuming we're on a results list.
        body_text = page.inner_text("body")
        entity_note = ""
        if not REGISTERED_AGENT_LABEL.search(body_text):
            picked, entity_note = _pick_same_name_entity(page, entity_name, context)
            if picked is None:
                return {"first_name": "", "last_name": "", "resolved_via": "",
                        "skip_reason": f"No matching entity found on Sunbiz for '{entity_name}'"
                                       + (f" (Sunbiz listed: {'; '.join(getattr(_click_best_match, 'seen', []))})"
                                          if getattr(_click_best_match, 'seen', None) else "")}
            body_text = picked

        if debug:
            page.pause()

        agent_section = _section_text(body_text, REGISTERED_AGENT_LABEL)
        agent_name = _first_nonblank_line(agent_section)

        # Build every candidate Sunbiz can possibly surface for this entity
        # before ever giving up — see build order #147, Mario's explicit
        # ask to exhaust every name/zip combination rather than settling
        # for a single guess. This used to return immediately with ONLY the
        # registered agent once it parsed as a real person, never even
        # looking at the officers/managers section — meaning a NOT_FOUND on
        # FOREWARN for that one name ended the whole row right there, even
        # when a different, equally real person (an officer/manager) was
        # sitting right there on the same Sunbiz page the whole time.
        candidates = []
        agent_plain, agent_is_esq = _strip_lawyer_title(agent_name) if agent_name else ("", False)
        if agent_name and not _looks_like_company(agent_plain):
            parsed = _parse_lawyer_name(agent_plain) if agent_is_esq else _split_person_name(agent_plain)
            if parsed["ok"]:
                candidates.append({"first_name": parsed["first_name"], "last_name": parsed["last_name"],
                                    "resolved_via": "registered agent, lawyer (Esq.)" if agent_is_esq
                                                    else "registered agent",
                                    "lawyer": agent_is_esq, "zip": _extract_zip(agent_section),
                                    "address": _clean_address_block(_strip_first_line(agent_section, agent_name))})

        # PA/PLLC extraction is tried whenever the agent's own comma-parse
        # above didn't already give us a candidate — covers BOTH a name
        # that plainly looks like a company (PLLC/PA/PC/...) AND one that
        # merely carries a PA_STYLE_SUFFIXES token ENTITY_TOKENS doesn't
        # separately recognize as a company (e.g. a trailing "PL"/"CHTD")
        # but that also isn't a plain comma-formatted individual name.
        # Florida requires a PA/PLLC/PC-style entity to be named after the
        # actual licensed professional running it — search FOREWARN under
        # that embedded name FIRST (faster, usually correct) rather than
        # only going through the officers/managers list below — but still
        # keep that list as a fallback too: a same-named PA occasionally
        # isn't run by that exact person, so trying both raises the odds of
        # landing on the right one instead of committing to just one guess.
        if agent_name and not candidates:
            pa_person = _try_extract_pa_person(agent_name)
            if pa_person["ok"]:
                candidates.append({"first_name": pa_person["first_name"], "last_name": pa_person["last_name"],
                                    "resolved_via": "PA/PLLC name", "lawyer": True,
                                    "zip": _extract_zip(agent_section),
                                    "address": _clean_address_block(_strip_first_line(agent_section, agent_name))})

        for label in OFFICER_SECTION_LABELS:
            officer_section = _section_text(body_text, label)
            if not officer_section:
                continue
            for candidate_name, block_text in _officer_candidate_blocks(officer_section):
                plain, is_esq = _strip_lawyer_title(candidate_name)
                if _looks_like_company(plain):
                    # A manager/authorized person that's itself another
                    # company (e.g. an LLC managed by another LLC) isn't a
                    # dead end the way a registered-agent-service firm is --
                    # there's still a real person somewhere behind IT too.
                    candidates.extend(_resolve_nested_company(page, candidate_name, debug, visited, _depth, context))
                    continue
                parsed = _parse_lawyer_name(plain) if is_esq else _split_person_name(plain)
                if parsed["ok"]:
                    candidates.append({"first_name": parsed["first_name"], "last_name": parsed["last_name"],
                                        "resolved_via": "officer/manager, lawyer (Esq.)" if is_esq
                                                        else "officer/manager",
                                        "lawyer": is_esq, "zip": _extract_zip(block_text),
                                        "address": _clean_address_block(block_text)})

        # The registered agent itself being a company is the same situation,
        # just one level up -- follow it too, unless it's a known agent-
        # service firm (a professional registrar has no further real person
        # behind it, it's a dead end by definition).
        if agent_name and _looks_like_company(agent_name):
            candidates.extend(_resolve_nested_company(page, agent_name, debug, visited, _depth, context))

        # De-dupe — the same person sometimes shows up as both the PA-name
        # match and an officer — while preserving priority order.
        # If the same person shows up once as a lawyer (the P.A. agent) and
        # once plainly (an officer), keep the plain entry: they run the LLC.
        seen, deduped = {}, []
        for c in candidates:
            key = (c["first_name"].lower(), c["last_name"].lower())
            if key in seen:
                i = seen[key]
                if deduped[i].get("lawyer") and not c.get("lawyer"):
                    deduped[i] = c
                continue
            seen[key] = len(deduped)
            deduped.append(c)
        candidates = deduped


        # Mario: "if a prop is owned only by a law firm... if the ONLY name
        # in the Sunbiz says 'firm' or 'law' then skip it" — but explicitly
        # NOT when a real individual is also available (his own example: an
        # entity with one law-firm-shaped candidate name and one genuine
        # officer name should still resolve via the real one, exactly as it
        # already did). So this only ever drops the firm-shaped candidate(s)
        # from the list — it can never cause a skip on its own unless doing
        # so empties the list entirely.
        firm_candidates = [c for c in candidates if _looks_like_firm_name(c["first_name"], c["last_name"])]
        candidates = [c for c in candidates if not _looks_like_firm_name(c["first_name"], c["last_name"])]

        if not candidates:
            if firm_candidates:
                firm_name = f"{firm_candidates[0]['first_name']} {firm_candidates[0]['last_name']}"
                return {"first_name": "", "last_name": "", "resolved_via": "",
                        "skip_reason": f"Found '{entity_name}' on Sunbiz, but the only resolvable name "
                                        f"('{firm_name}') looks like a law firm/practice, not an individual — "
                                        f"skipping rather than searching FOREWARN for a non-person name",
                        "candidates": []}
            return {"first_name": "", "last_name": "", "resolved_via": "",
                    "skip_reason": f"Found '{entity_name}' on Sunbiz but couldn't confidently resolve it to a person "
                                    f"(registered agent didn't parse as an individual, and no officer/manager did either)",
                    "candidates": []}

        # Mario: a lawyer is only searched first when they're the only
        # contact on the LLC (build order #248).
        candidates, lawyer_note = order_lawyers_last(candidates)
        if entity_note:
            candidates = [{**c, "entity_note": entity_note} for c in candidates]
        if lawyer_note and _depth == 0:
            candidates = [{**c, "lawyer_note": lawyer_note} for c in candidates]
        primary = candidates[0]
        return {"first_name": primary["first_name"], "last_name": primary["last_name"],
                "resolved_via": primary["resolved_via"], "skip_reason": "", "candidates": candidates,
                "entity_note": entity_note, "lawyer_note": lawyer_note if _depth == 0 else ""}

    except PWTimeoutError:
        return {"first_name": "", "last_name": "", "resolved_via": "",
                "skip_reason": "Sunbiz search timed out"}
    except Exception as e:
        return {"first_name": "", "last_name": "", "resolved_via": "",
                "skip_reason": f"Sunbiz lookup error: {e}"}


# Sunbiz's own "Search by Officer/Registered Agent Name" index -- a
# genuinely different search than resolve_entity_owner() above, which
# searches BY ENTITY NAME. This one searches directly by a PERSON's name to
# find any business record listing them, used only as a last-resort
# fallback (see build order #151) once every zip already tried for a name
# has come back NOT_FOUND on FOREWARN -- Mario's own real case: a plain
# individual owner ("Molly Reichman") whose property-zip FOREWARN search
# found nobody, but who turned out to have her own address on file on an
# LLC's Sunbiz page he found by searching her name directly. Never
# confirmed against the live site -- same caveat as everything else in this
# file -- built defensively with real diagnostics on any failure.
SUNBIZ_OFFICER_SEARCH_URL = "https://search.sunbiz.org/Inquiry/CorporationSearch/ByOfficerRA"


def _page_diag(page) -> str:
    try:
        return (f"page title: '{page.title()}', url: {page.url}, "
                f"body starts: '{page.inner_text('body')[:200].strip()}'")
    except Exception:
        return "(could not read the page itself for diagnostics)"


def _name_key(last_name: str, first_name: str) -> str:
    return re.sub(r"[^A-Z]", "", f"{last_name}{first_name}".upper())


def find_person_zip_via_sunbiz_officer_search(page, first_name: str, last_name: str, debug: bool = False) -> dict:
    """Searches Sunbiz's officer/registered-agent name index for
    `first_name`/`last_name` and, if a business record lists that exact
    person, extracts THEIR OWN on-file address/zip from it -- the same way
    `resolve_entity_owner()` already extracts a registered agent's address,
    just reached by searching a person's name directly instead of an
    entity's. Returns {"zip", "address"} on success (plus "swapped": True
    when it was the swapped order that actually worked), or
    {"skip_reason": ...} when nothing usable is found under EITHER name
    order -- a failure here is never fatal to the row, it just means this
    fallback had nothing new to offer.

    Mario's own real case (build order #151) was a plain individual owner
    findable on Sunbiz despite no LLC anywhere in the input CSV -- but
    Sunbiz's own Last Name/First Name fields are two SEPARATE inputs, so if
    this file's name order is reversed (build order #152's own reason for
    existing), searching them straight fills the wrong field with the wrong
    half of the name and can miss a real Sunbiz record entirely. Applying
    the exact same "try it swapped before giving up" philosophy here (see
    build order #155) closes that gap -- a swapped match still has to pass
    the identical exact-name confirmation check as the first attempt, so
    this can never produce a wrong-person result, only recover a genuine
    miss caused by guessing the wrong field order."""
    first_name = (first_name or "").strip()
    last_name = (last_name or "").strip()
    result = _officer_search_attempt(page, first_name, last_name, debug=debug)
    if result.get("zip"):
        return result
    first_reason = result.get("skip_reason", "")
    if first_name.lower() == last_name.lower() or not first_name or not last_name:
        return result
    swapped = _officer_search_attempt(page, last_name, first_name, debug=debug)
    if swapped.get("zip"):
        swapped["swapped"] = True
        return swapped
    second_reason = swapped.get("skip_reason", "")
    return {"skip_reason": (f"Checked Sunbiz's officer/registered-agent index under both "
                             f"'{first_name} {last_name}' and '{last_name} {first_name}' (in case this "
                             f"file's name order is reversed) — neither turned up a usable address. "
                             f"({first_reason} / {second_reason})")}


# Real Sunbiz link text for the officer/registered-agent search option,
# in decreasing order of how likely each phrasing is -- see build order
# #156: the old direct SUNBIZ_OFFICER_SEARCH_URL guess turned out to be
# genuinely wrong (Sunbiz's own ASP.NET error page, not a bot-check --
# confirmed live from Mario's screenshot of search.sunbiz.org/Home/Error).
_SUNBIZ_OFFICER_LINK_PATTERNS = [
    re.compile(r"officer\s*/?\s*(?:or\s*)?registered\s*agent", re.IGNORECASE),
    re.compile(r"registered\s*agent\s*name", re.IGNORECASE),
    re.compile(r"officer\s*/?\s*r\.?\s*a\.?\b", re.IGNORECASE),
]


def _navigate_to_officer_search_page(page) -> bool:
    """Reaches Sunbiz's officer/registered-agent name search form by
    clicking through from the known-good entity-name search page
    (SUNBIZ_SEARCH_URL, confirmed working live since build order #18),
    instead of deep-linking to a guessed URL that turned out to be wrong.
    Returns True once a link/tab matching the officer/RA search option was
    found and clicked; False if none of the known phrasings turned up
    anything, in which case the caller falls back to the old guessed URL
    as a last resort."""
    try:
        open_sunbiz_page(page)
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except PWTimeoutError:
            pass
        _wait_out_bot_challenge(page)
    except Exception:
        return False

    for getter in (
        lambda p: page.get_by_role("link", name=p),
        lambda p: page.get_by_text(p),
    ):
        for pattern in _SUNBIZ_OFFICER_LINK_PATTERNS:
            try:
                loc = getter(pattern)
                if loc.count() > 0:
                    loc.first.click()
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except PWTimeoutError:
                        pass
                    _wait_out_bot_challenge(page)
                    return True
            except Exception:
                continue
    return False


def _officer_search_attempt(page, first_name: str, last_name: str, debug: bool = False) -> dict:
    """One single-order Sunbiz officer/registered-agent search attempt --
    see `find_person_zip_via_sunbiz_officer_search()` above, which tries
    this once as given and once more with first/last swapped before
    giving up."""
    target = _name_key(last_name, first_name)
    if not target:
        return {"skip_reason": "No name to search Sunbiz's officer/registered-agent index with"}
    try:
        if not _navigate_to_officer_search_page(page):
            # Last resort -- the old guessed URL, kept in case some Sunbiz
            # deployment/path variant actually does serve it correctly.
            open_sunbiz_page(page, SUNBIZ_OFFICER_SEARCH_URL, attempts=1)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except PWTimeoutError:
                pass
            cleared = _wait_out_bot_challenge(page)
            if cleared:
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except PWTimeoutError:
                    pass

        if debug:
            page.pause()

        last_box = None
        for getter in (
            lambda: page.get_by_label(re.compile("last name", re.IGNORECASE)),
            lambda: page.locator("#LastName"),
            lambda: page.get_by_role("textbox").first,
        ):
            try:
                loc = getter()
                if loc.count() > 0:
                    last_box = loc.first
                    break
            except Exception:
                continue
        if last_box is None:
            return {"skip_reason": "Could not find Sunbiz's officer/registered-agent name search fields "
                                    f"(page layout may have changed) — {_page_diag(page)}"}
        first_box = None
        for getter in (
            lambda: page.get_by_label(re.compile("first name", re.IGNORECASE)),
            lambda: page.locator("#FirstName"),
        ):
            try:
                loc = getter()
                if loc.count() > 0:
                    first_box = loc.first
                    break
            except Exception:
                continue

        if first_box is not None:
            # One box labeled like "Last Name First Name" matches both lookups.
            try:
                if first_box.evaluate("(el, other) => el === other", last_box.element_handle()):
                    first_box = None
            except Exception:
                pass

        last_box.click()
        if first_box is not None:
            last_box.fill(last_name)
            first_box.click()
            first_box.fill(first_name)
        else:
            # One name box (Sunbiz's real page): "LAST FIRST". Typing only the
            # last name listed everyone with that surname from the start of the
            # alphabet and the right person was never on the page (build order #249).
            last_box.fill(f"{last_name} {first_name}".strip())

        clicked_search = False
        for getter in (
            lambda: page.get_by_role("button", name=re.compile("search", re.IGNORECASE)),
            lambda: page.get_by_text(re.compile(r"^\s*search\s*$", re.IGNORECASE)),
        ):
            try:
                loc = getter()
                if loc.count() > 0:
                    loc.first.click()
                    clicked_search = True
                    break
            except Exception:
                continue
        if not clicked_search:
            last_box.press("Enter")

        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except PWTimeoutError:
            pass
        _wait_out_bot_challenge(page)

        if debug:
            page.pause()

        body_text = page.inner_text("body")

        # A single unique match can go straight to an entity detail page
        # with no results list at all -- only click through a results link
        # when we're actually still looking at one (no registered-agent/
        # officer section present yet on the current page).
        if not REGISTERED_AGENT_LABEL.search(body_text) and not any(
            label.search(body_text) for label in OFFICER_SECTION_LABELS
        ):
            # A results table: the person's name is the row's first cell.
            # Open only a row whose name contains the whole LAST+FIRST (a
            # bare "CHRISTENSEN" row is someone else, build order #249).
            row_link = None
            try:
                rows = page.locator("tr")
                for r in range(min(rows.count(), 80)):
                    row = rows.nth(r)
                    cells = row.locator("td")
                    if cells.count() < 2 or row.locator("a").count() == 0:
                        continue
                    cell = re.sub(r"[^A-Z]", "", cells.first.inner_text().upper())
                    if cell.startswith(target) or (target in cell and len(cell) - len(target) <= 3):
                        row_link = row.locator("a").first
                        break
            except Exception:
                row_link = None
            if row_link is not None:
                row_link.click()
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=15000)
                except PWTimeoutError:
                    pass
                body_text = page.inner_text("body")
        if not REGISTERED_AGENT_LABEL.search(body_text) and not any(
            label.search(body_text) for label in OFFICER_SECTION_LABELS
        ):
            links = page.get_by_role("link")
            count = links.count()
            best_idx, best_score = -1, 0.0
            for i in range(min(count, 60)):
                try:
                    text = links.nth(i).inner_text().strip()
                except Exception:
                    continue
                if not text or len(text) < 3:
                    continue
                candidate = re.sub(r"[^A-Z]", "", text.upper())
                if not candidate:
                    continue
                if candidate == target:
                    best_idx, best_score = i, 1.0
                    break
                # The link must contain the whole name; a link that is only
                # part of it (a bare surname) is a different person.
                if target in candidate:
                    score = len(target) / len(candidate)
                    if score > best_score:
                        best_idx, best_score = i, score
            if best_idx < 0 or best_score < 0.5:
                return {"skip_reason": f"No Sunbiz officer/registered-agent record found for "
                                        f"'{first_name} {last_name}' — {_page_diag(page)}"}
            links.nth(best_idx).click()
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except PWTimeoutError:
                pass
            body_text = page.inner_text("body")

        # Confirm THIS exact person (not some other name on the same page)
        # and pull their own address block -- check the registered-agent
        # line first, then every officer/manager block.
        agent_section = _section_text(body_text, REGISTERED_AGENT_LABEL)
        agent_name = _first_nonblank_line(agent_section)
        if agent_name:
            parsed = _split_person_name(agent_name)
            if parsed["ok"] and _name_key(parsed["last_name"], parsed["first_name"]) == target:
                zip_code = _extract_zip(agent_section)
                if zip_code:
                    return {"zip": zip_code,
                            "address": _clean_address_block(_strip_first_line(agent_section, agent_name))}

        for label in OFFICER_SECTION_LABELS:
            officer_section = _section_text(body_text, label)
            if not officer_section:
                continue
            for candidate_name, block_text in _officer_candidate_blocks(officer_section):
                parsed = _split_person_name(candidate_name)
                if not parsed["ok"] or _name_key(parsed["last_name"], parsed["first_name"]) != target:
                    continue
                zip_code = _extract_zip(block_text)
                if zip_code:
                    return {"zip": zip_code, "address": _clean_address_block(block_text)}

        return {"skip_reason": f"Found a Sunbiz record but couldn't confirm "
                                f"'{first_name} {last_name}' own address on it — {_page_diag(page)}"}
    except PWTimeoutError:
        return {"skip_reason": "Sunbiz officer/registered-agent search timed out"}
    except Exception as e:
        return {"skip_reason": f"Sunbiz officer/registered-agent search failed: {e}"}
