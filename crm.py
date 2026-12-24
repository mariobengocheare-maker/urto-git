"""
Local CRM data layer for URTO. SQLite-backed, single file on disk
(urto_crm.db), never synced anywhere — this module owns all client and
follow-up data and schedule math.
"""

import calendar
import csv
import hashlib
import json
import mimetypes
import os
import re
import requests
import secrets
import shutil
import string
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from werkzeug.utils import secure_filename

import google_drive_api
import microsoft_graph_api
import ors_routing

# Keep this in sync with urto_updater.pyw's REPO_ZIP_URL — same repo/branch,
# just also surfaced as a plain link inside the backups themselves so the
# code is recoverable even starting from nothing but a Google Drive/OneDrive
# folder (e.g. after losing the PC entirely).
GITHUB_REPO_URL = "https://github.com/mariobengocheare-maker/urto-git"
GITHUB_ZIP_URL = "https://codeload.github.com/mariobengocheare-maker/urto-git/zip/refs/heads/claude/context-window-dgen3k"

_PROJECT_DIR = Path(__file__).parent

_MIAMI_TZ = ZoneInfo("America/New_York")


def _now() -> datetime:
    """The current moment, in Mario's own Miami-Dade timezone (EST/EDT, real
    IANA DST rules) — a NAIVE datetime (no tzinfo attached), so every stored
    timestamp keeps the exact same "YYYY-MM-DD HH:MM:SS" shape the frontend's
    formatters already parse (formatNoteTime/formatLastCalled etc. in
    templates/index.html). On desktop, `datetime.now()` already happened to
    equal this since Mario's own PC clock IS Miami time — but the hosted
    deployment's server clock (Render, UTC) does NOT match his timezone, so
    every "now" in this file must go through here rather than the bare
    stdlib call, or timestamps/follow-up dates silently drift by hours
    depending on which deployment wrote them. Use this everywhere a moment
    in time is being recorded or a duration is being measured against "now"."""
    return datetime.now(_MIAMI_TZ).replace(tzinfo=None)


def _today() -> date:
    """Today's date in Miami time — see _now() above for why this can't be
    the bare `date.today()`. Matters most right around midnight: a server
    running in UTC crosses into "tomorrow" 4-5 hours before Miami does, which
    would have silently made follow-ups/notes/events land on the wrong day
    for a chunk of every evening on the hosted deployment."""
    return _now().date()


def _resolve_data_dir() -> Path:
    """Where urto_crm.db and uploaded documents actually live. Deliberately
    kept OUTSIDE the project folder (same fix already used by the sibling
    Wardrobe app's db.py) — every update (the URTO Updater OR a manual
    ZIP-and-replace) installs into/over the project folder, so real client
    data living inside it was never actually safe from an update wiping it
    out. `URTO_DATA_DIR`, when set, wins over everything else — this is how
    the hosted deployment (hosted_app.py, see CLAUDE.md "Hosted CRM/Dialer")
    points storage at Render's persistent disk instead of guessing from
    LOCALAPPDATA, which doesn't exist on a Linux host. Falls back to living
    alongside this file when neither is set (e.g. this sandbox)."""
    explicit = os.environ.get("URTO_DATA_DIR")
    if explicit:
        return Path(explicit)
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "URTO"
    return _PROJECT_DIR


DATA_DIR = _resolve_data_dir()
# sqlite3.connect() does NOT create missing parent directories -- on desktop
# this was always masked by %LOCALAPPDATA%\URTO already existing from a
# prior run, but a genuinely fresh disk (a brand-new Render persistent disk,
# or a truly first-ever desktop install) has no such folder yet, and
# get_conn() would fail outright with "unable to open database file" before
# _migrate_legacy_data_dir() ever runs (it only creates DATA_DIR when an old
# legacy DB is found to migrate, which isn't the case here). Ensure it
# unconditionally up front instead.
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "urto_crm.db"

# Transaction Manager's uploaded document files (blank templates + signed
# copies) — gitignored, same reasoning as urto_crm.db: real files, never
# committed. Mirrored into the backup dir alongside the DB (see below).
DOCUMENTS_DIR = DATA_DIR / "documents"
TEMPLATES_DIR = DOCUMENTS_DIR / "templates"
SIGNED_DIR = DOCUMENTS_DIR / "signed"
COMMISSION_FILES_DIR = DOCUMENTS_DIR / "commission_files"
HALF_DAY_PROOF_DIR = DOCUMENTS_DIR / "half_day_proof"


def _migrate_legacy_data_dir():
    """One-time move of an existing urto_crm.db/documents folder from their
    OLD location (inside the project folder, before this fix) into the new
    stable DATA_DIR — only runs when DATA_DIR actually changed (LOCALAPPDATA
    present) and the new location doesn't already have a DB. This is exactly
    the bug that reset Mario's weekly lookup counter: the DB lived inside
    the folder an update replaces, so nothing carried it forward. Safe to
    run on every startup — it's a no-op once the DB already exists at the
    new location."""
    if DATA_DIR == _PROJECT_DIR or DB_PATH.exists():
        return
    legacy_db = _PROJECT_DIR / "urto_crm.db"
    if not legacy_db.exists():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(legacy_db, DB_PATH)
    legacy_docs = _PROJECT_DIR / "documents"
    if legacy_docs.exists() and not DOCUMENTS_DIR.exists():
        shutil.copytree(legacy_docs, DOCUMENTS_DIR)


_migrate_legacy_data_dir()

# ---- Automatic backup ----
# urto_crm.db lives only on this PC and is gitignored on purpose (it holds
# real client data). If Windows' OneDrive sync is present (the standard
# OneDrive env var it sets for every signed-in install), back up there so a
# dead/stolen PC doesn't mean losing every client — otherwise fall back to a
# local backups/ folder, which still protects against file corruption.
#
# Two things live in the backup folder:
#   * urto_crm_latest.db — a *live mirror* rewritten the instant anything
#     changes (client saved, note added, contact deleted). This is always the
#     current state, so a deletion is reflected on OneDrive immediately.
#   * urto_crm_YYYYMMDD_HHMMSS.db — periodic timestamped snapshots kept for
#     point-in-time history (startup, the "Backup Now" button, and a slow
#     watcher), capped so they don't accumulate forever.
LATEST_NAME = "urto_crm_latest.db"
# Desktop's app.py turns this off (disable_cloud_mirrors(), build order #176).
# Since "one cloud" (build order #71) the desktop's local urto_crm.db only
# holds the weekly lookup counter -- its client data is frozen at whatever
# existed before desktop became a client of Render. Mirroring that stale copy
# into OneDrive / Google Drive for Desktop's "URTO Backups" folder collided
# with Render's REAL backup, which the Google Drive API pushes into the very
# same "URTO Backups" folder: two writers on the same files made Google Drive
# for Desktop dump copies into its lost_and_found folder, and the desktop's
# full-diff CRM Contacts export kept deleting contacts Render had just added.
_cloud_mirrors_enabled = True
_backup_lock = threading.Lock()
_dirty = False
_last_backup = {"at": None, "destinations": None}


def disable_cloud_mirrors():
    """Desktop-only: back up to the local backups/ folder only -- never to
    OneDrive or Google Drive for Desktop. See _cloud_mirrors_enabled."""
    global _cloud_mirrors_enabled
    _cloud_mirrors_enabled = False


def _detect_google_drive_dir():
    """Best-effort detection of Google Drive for Desktop's local **Mirror**
    folder — NOT the default Stream/virtual-drive mode, which isn't a real
    writable local path the same way OneDrive's synced folder is. Google
    Drive doesn't set an env var the way OneDrive does, so this just checks
    the common default locations; a manual override set via
    set_google_drive_dir() (surfaced in the CRM's backup status bar) always
    wins over this guess."""
    candidates = [Path.home() / "Google Drive", Path.home() / "My Drive"]
    for letter in string.ascii_uppercase:
        candidates.append(Path(f"{letter}:/My Drive"))
    for c in candidates:
        try:
            if c.exists() and c.is_dir():
                return c
        except OSError:
            continue
    return None


def get_google_drive_dir():
    """A saved manual path (app_settings) takes priority over auto-detection
    — Mario can point this at wherever his Google Drive folder actually is
    if auto-detect guesses wrong, without touching a console."""
    conn = get_conn()
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'google_drive_dir'").fetchone()
    conn.close()
    if row and row["value"]:
        p = Path(row["value"])
        if p.exists() and p.is_dir():
            return p
    return _detect_google_drive_dir()


def set_google_drive_dir(path_str: str):
    p = Path(path_str)
    if not p.exists() or not p.is_dir():
        raise ValueError(f"'{path_str}' isn't a folder that exists on this PC")
    conn = get_conn()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('google_drive_dir', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(p),),
    )
    conn.commit()
    conn.close()


def _get_setting(key: str):
    conn = get_conn()
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else None


def _set_setting(key: str, value: str):
    conn = get_conn()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def get_google_oauth_refresh_token():
    """Set once via the hosted server's /admin/google_auth one-time consent
    flow (see google_drive_api.py) — None means Mario hasn't connected his
    real Google Drive yet (the local-synced-folder trick, get_google_drive_dir()
    above, is a completely separate desktop-only mechanism)."""
    return _get_setting("google_oauth_refresh_token")


def save_google_oauth_refresh_token(token: str):
    _set_setting("google_oauth_refresh_token", token)


def get_google_oauth_scope():
    """The space-separated scope string Google actually granted at the
    most recent consent (from the token endpoint's own "scope" field) --
    used to tell a genuinely fully-connected Google account apart from one
    connected before Calendar access existed (see build order #89's scope
    widening) or before this tracking existed at all, in which case this
    returns None and the connection is correctly treated as needing a
    fresh consent rather than trusted just because a refresh_token exists."""
    return _get_setting("google_oauth_scope")


def save_google_oauth_scope(scope: str):
    _set_setting("google_oauth_scope", scope or "")


def get_google_drive_folder_id():
    """Cached id of the "URTO Backups" folder in Mario's real Google Drive,
    so every backup doesn't have to re-search for it by name."""
    return _get_setting("google_drive_folder_id")


def save_google_drive_folder_id(folder_id: str):
    _set_setting("google_drive_folder_id", folder_id)


def get_microsoft_oauth_refresh_token():
    """Set once via the hosted server's /admin/microsoft_auth one-time
    consent flow (see microsoft_graph_api.py) -- None means Mario hasn't
    connected Outlook yet. A completely separate connection from Google's
    (see get_google_oauth_refresh_token above); Microsoft and Google don't
    share credentials or scopes."""
    return _get_setting("microsoft_oauth_refresh_token")


def save_microsoft_oauth_refresh_token(token: str):
    _set_setting("microsoft_oauth_refresh_token", token)


def get_microsoft_oauth_scope():
    """Same reasoning as get_google_oauth_scope() above, for the Microsoft
    side -- None means either never connected or connected before this
    tracking existed, both of which should show as needing a fresh
    consent rather than a false "connected"."""
    return _get_setting("microsoft_oauth_scope")


def save_microsoft_oauth_scope(scope: str):
    _set_setting("microsoft_oauth_scope", scope or "")


# Real meetings default to 30 minutes -- Mario didn't specify a duration,
# and this is a reasonable default for a call/showing-style meeting
# without adding a whole new "duration" field to the event form for now.
_VIRTUAL_MEETING_MINUTES = 30


def create_virtual_meeting(provider: str, title: str, date_str: str, time_str: str,
                            attendee_email: str = None, notes: str = "") -> str:
    """Creates a REAL meeting on Mario's actual Google Calendar (Meet) or
    Outlook calendar (Teams) via the connected provider's API, and returns
    the join link -- called from create_event/update_event when Mario
    picks a Virtual meeting (see build order #89). Raises RuntimeError
    with a clear, user-facing message on any failure (not connected, a
    real API error) so the caller can surface it and refuse to save a
    "virtual" event with no actual link, rather than saving a broken one
    silently."""
    def _describe_api_error(e: Exception) -> str:
        # requests.HTTPError's default str(e) is just the generic status
        # line ("403 Client Error: Forbidden for url: ...") -- the actually
        # useful detail (e.g. Google's "insufficient authentication
        # scopes," or "Calendar API has not been used in this project")
        # lives in the response BODY, which raise_for_status() never
        # includes. Surfacing it here is the difference between "it
        # failed" and actually knowing why.
        response = getattr(e, "response", None)
        if response is not None:
            body = (response.text or "").strip()
            if body:
                return f"{e} — {body[:400]}"
        return str(e)

    if not time_str:
        raise RuntimeError("A virtual meeting needs a specific time.")

    start_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    end_dt = start_dt + timedelta(minutes=_VIRTUAL_MEETING_MINUTES)
    start_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%S")
    end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%S")
    timezone = "America/New_York"

    if provider == "google_meet":
        refresh_token = get_google_oauth_refresh_token()
        if not refresh_token:
            raise RuntimeError("Google isn't connected yet — connect it from the CRM backup bar first.")
        try:
            access_token = google_drive_api.refresh_access_token(refresh_token)
            event = google_drive_api.create_meet_event(
                access_token, summary=title, start_iso=start_iso, end_iso=end_iso,
                timezone=timezone, attendee_email=attendee_email, description=notes or "",
            )
        except Exception as e:
            raise RuntimeError(f"Couldn't create the Google Meet event: {_describe_api_error(e)}")
        link = event.get("hangoutLink")
        if not link:
            raise RuntimeError("Google created the event but didn't return a Meet link.")
        return link

    if provider == "teams":
        refresh_token = get_microsoft_oauth_refresh_token()
        if not refresh_token:
            raise RuntimeError("Outlook isn't connected yet — connect it from the CRM backup bar first.")
        try:
            access_token = microsoft_graph_api.refresh_access_token(refresh_token)
            event = microsoft_graph_api.create_teams_event(
                access_token, subject=title, start_iso=start_iso, end_iso=end_iso,
                timezone=timezone, attendee_email=attendee_email, body_html=notes or "",
            )
        except Exception as e:
            raise RuntimeError(f"Couldn't create the Teams event: {_describe_api_error(e)}")
        link = (event.get("onlineMeeting") or {}).get("joinUrl")
        if not link:
            raise RuntimeError("Outlook created the event but didn't return a Teams link.")
        return link

    raise RuntimeError(f"Unknown meeting provider: {provider}")


def get_notification_time() -> str:
    """The Miami-time hour:minute the morning follow-up push fires at —
    "HH:MM" (24-hour), Mario-adjustable in-app (see hosted_app.py's
    /api/notifications/settings) rather than fixed by an env var that
    needed a redeploy to change. Defaults to 7am."""
    return _get_setting("notification_time") or "07:00"


def set_notification_time(value: str):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value or ""):
        raise ValueError("Time must be in HH:MM 24-hour format")
    _set_setting("notification_time", value)


def get_briefing_token() -> str:
    """A long random token that lets an unattended automation (iOS Shortcuts,
    see build order #76) fetch the spoken morning briefing text WITHOUT a
    logged-in session -- Shortcuts can't do the normal username/password
    login flow. Generated once on first use and stored in app_settings, same
    pattern as every other single-value setting in this file. Anyone holding
    this token can only ever read that one sentence of text (today's
    follow-up count + meeting time/address) -- nothing else in the CRM is
    reachable with it."""
    token = _get_setting("briefing_api_token")
    if not token:
        token = secrets.token_urlsafe(24)
        _set_setting("briefing_api_token", token)
    return token


def regenerate_briefing_token() -> str:
    token = secrets.token_urlsafe(24)
    _set_setting("briefing_api_token", token)
    return token


# ---- Carrier spam-flag status from ARMOR (build order #258) ----
# Mario's ARMOR (armorhq.com) account is connected to Claude, not to URTO,
# so URTO can't ask ARMOR itself. A scheduled Claude session reads ARMOR
# and sends a snapshot here (hosted_app's /api/armor/sync, gated by this
# key). The Dialer only ever shows the latest snapshot.
ARMOR_CARRIERS = (("att", "AT&T"), ("verizon", "Verizon"), ("tmobile", "T-Mobile"))
_ARMOR_CARRIER_KEYS = {
    "att": "att", "at&t": "att", "at_t": "att", "at t": "att",
    "verizon": "verizon",
    "tmobile": "tmobile", "t-mobile": "tmobile", "t mobile": "tmobile", "t_mobile": "tmobile",
}
ARMOR_MAX_NUMBERS = 50


def get_armor_sync_key() -> str:
    """The key the scheduled Claude sync sends with each snapshot. It can only
    replace the carrier-status snapshot; nothing else is reachable with it."""
    key = _get_setting("armor_sync_key")
    if not key:
        key = secrets.token_urlsafe(24)
        _set_setting("armor_sync_key", key)
    return key


def regenerate_armor_sync_key() -> str:
    key = secrets.token_urlsafe(24)
    _set_setting("armor_sync_key", key)
    return key


def _armor_text(value, limit=700):
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:limit] or None


def _armor_when(value):
    """A date ("2026-12-17") or date-time ("2026-12-21T23:47:46Z") from ARMOR,
    kept as text. Anything else is dropped."""
    text = _armor_text(value, 40)
    if not text or not re.match(r"^\d{4}-\d{2}-\d{2}([T ][0-9:.]+(Z|[+-]\d{2}:?\d{2})?)?$", text):
        return None
    return text


def _armor_link(value):
    text = _armor_text(value, 400)
    if not text or not re.match(r"^https://([a-z0-9-]+\.)*armorhq\.com/", text, re.I):
        return None
    return text


def _armor_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "flagged", "1")
    return bool(value)


def save_carrier_status(payload: dict) -> dict:
    """Replace the stored snapshot with what the sync sent. Only AT&T,
    Verizon and T-Mobile are kept, in that order. Raises ValueError when the
    payload isn't usable."""
    if not isinstance(payload, dict):
        raise ValueError("Send a JSON object.")
    numbers_in = payload.get("numbers")
    if not isinstance(numbers_in, list):
        raise ValueError("'numbers' must be a list.")
    order = {key: i for i, (key, _) in enumerate(ARMOR_CARRIERS)}
    names = dict(ARMOR_CARRIERS)
    numbers = []
    for item in numbers_in[:ARMOR_MAX_NUMBERS]:
        if not isinstance(item, dict):
            continue
        digits = re.sub(r"\D", "", str(item.get("phone_number") or ""))
        if not 10 <= len(digits) <= 15:
            continue
        carriers = {}
        for c in item.get("carriers") or []:
            if not isinstance(c, dict):
                continue
            key = _ARMOR_CARRIER_KEYS.get(str(c.get("carrier") or "").strip().lower())
            if not key or key in carriers:
                continue
            tested = c.get("tested")
            category = _armor_text(c.get("category"), 40)
            carriers[key] = {
                "carrier": key,
                "name": names[key],
                "tested": True if tested is None else _armor_bool(tested),
                "flagged": _armor_bool(c.get("flagged")),
                "message": _armor_text(c.get("message")),
                "category": category,
                "needs_you": category == "awaiting_info",
                "flagged_on": _armor_when(c.get("flagged_on")),
                "last_tested": _armor_when(c.get("last_tested")),
                "screenshot_url": _armor_link(c.get("screenshot_url")),
            }
        numbers.append({
            "phone_number": "+" + digits if len(digits) > 10 else "+1" + digits,
            "description": _armor_text(item.get("description"), 120),
            "carriers": sorted(carriers.values(), key=lambda c: order[c["carrier"]]),
        })
    health = payload.get("health_percent")
    try:
        health = max(0, min(100, int(round(float(health))))) if health is not None else None
    except (TypeError, ValueError):
        health = None
    snapshot = {
        "numbers": numbers,
        "health_percent": health,
        "next_report": _armor_text(payload.get("next_report"), 200),
        "as_of": _armor_when(payload.get("as_of")),
        # With Miami's offset, so the page can tell it apart from ARMOR's UTC times.
        "synced_at": datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds"),
    }
    _set_setting("armor_carrier_status", json.dumps(snapshot))
    mark_dirty()
    return snapshot


def get_carrier_status() -> dict:
    raw = _get_setting("armor_carrier_status")
    try:
        snapshot = json.loads(raw) if raw else None
    except ValueError:
        snapshot = None
    if not isinstance(snapshot, dict):
        return {"connected": False, "numbers": []}
    return {"connected": True, **snapshot}


def resolve_backup_dirs() -> list:
    """Every place a backup actually gets written. Always includes the
    local backups/ folder as a guaranteed baseline (never depends on either
    cloud being present), plus OneDrive and/or Google Drive whenever
    detected/configured — Mario wants both clouds simultaneously, not
    either/or, so this is a list rather than the single-destination design
    the original OneDrive-only backup used. Returns [{"label", "path"}, ...]."""
    dests = []
    onedrive = (os.environ.get("OneDriveConsumer") or os.environ.get("OneDrive")) if _cloud_mirrors_enabled else None
    if onedrive:
        p = Path(onedrive) / "URTO Backups"
        p.mkdir(parents=True, exist_ok=True)
        dests.append({"label": "OneDrive", "path": p})
    gdrive = get_google_drive_dir() if _cloud_mirrors_enabled else None
    if gdrive:
        p = gdrive / "URTO Backups"
        p.mkdir(parents=True, exist_ok=True)
        dests.append({"label": "Google Drive", "path": p})
    # "Local" normally lives next to the code (_PROJECT_DIR) -- fine on
    # desktop, where the URTO Updater explicitly protects backups/ from
    # being wiped by an update (see its NEVER_TOUCH set). On the hosted
    # deployment there IS no updater and no protected folder: Render
    # rebuilds the whole code checkout from git on every deploy, so
    # anything written next to hosted_app.py/crm.py is gone on the next
    # push. `URTO_DATA_DIR` being explicitly set only ever happens for the
    # hosted deployment (see _resolve_data_dir()) -- when it's set, put
    # "Local" on the same persistent disk as the live DB instead, so
    # snapshots actually survive a redeploy. Desktop's LOCALAPPDATA-based
    # DATA_DIR is untouched by this check and keeps its existing behavior
    # exactly as before.
    local_base = DATA_DIR if os.environ.get("URTO_DATA_DIR") else _PROJECT_DIR
    local = local_base / "backups"
    local.mkdir(parents=True, exist_ok=True)
    dests.append({"label": "Local", "path": local})
    return dests


def mark_dirty():
    global _dirty
    _dirty = True


def _copy_if_newer(src: Path, dest: Path, expected: set):
    """Shared copy step for the human-organized document mirror below —
    tracks every dest path actually expected to exist so leftover files
    (renamed/removed documents) can be cleaned up afterward."""
    expected.add(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not dest.exists() or dest.stat().st_mtime < src.stat().st_mtime:
            shutil.copy2(src, dest)
    except OSError:
        pass


def _iter_document_backup_files():
    """Yields (rel_folder_parts, filename, src_path) for every real uploaded
    file that belongs in a human-browsable backup mirror — Transaction
    Manager's shared templates/per-transaction signed copies, AND Commission
    Tracker's per-entry photo/file uploads. This is the single source of
    truth both `_mirror_documents_folder()` (local/OneDrive/Google-Drive-
    local-folder copy) and `_push_documents_to_google_drive()` (the real
    Google Drive API push) walk, so the two destinations can never silently
    drift out of agreement about which files should exist."""
    for txn_type, label in TRANSACTION_TYPES:
        type_folder = ("Transaction Checklist Documents", _safe_name(label, txn_type))
        for dt in list_document_types(txn_type):
            if not dt.get("template_filename"):
                continue
            src = TEMPLATES_DIR / dt["template_filename"]
            if not src.exists():
                continue
            ext = Path(dt.get("template_original_name") or dt["template_filename"]).suffix
            yield type_folder, f"{_safe_name(dt['name'], 'Document')}{ext}", src

    for folder in TRANSACTION_FOLDERS:
        for txn in list_transactions(folder):
            txn_folder = ("Transactions", f"{_safe_name(txn['title'], 'Transaction')} ({txn['id']})")
            for doc in txn.get("documents") or []:
                doc_name = _safe_name(doc.get("name") or "Document", "Document")
                # Template: only the shared type-level file, if the doc's
                # link to a document_type still exists (ON DELETE SET NULL
                # when the type-level doc is removed — see build order #22).
                dt_id = doc.get("document_type_id")
                if dt_id:
                    dt = get_document_type(dt_id)
                    if dt and dt.get("template_filename"):
                        src = TEMPLATES_DIR / dt["template_filename"]
                        if src.exists():
                            ext = Path(dt.get("template_original_name") or dt["template_filename"]).suffix
                            yield txn_folder, f"{doc_name} - Template{ext}", src
                if doc.get("signed_filename"):
                    src = SIGNED_DIR / doc["signed_filename"]
                    if src.exists():
                        ext = Path(doc.get("signed_original_name") or doc["signed_filename"]).suffix
                        yield txn_folder, f"{doc_name} - Signed{ext}", src

    conn = get_conn()
    commission_rows = conn.execute(
        "SELECT id, title, file_filename, file_original_name FROM commission_entries WHERE file_filename IS NOT NULL"
    ).fetchall()
    conn.close()
    for row in commission_rows:
        src = COMMISSION_FILES_DIR / row["file_filename"]
        if not src.exists():
            continue
        ext = Path(row["file_original_name"] or row["file_filename"]).suffix
        filename = f"{_safe_name(row['title'] or 'Commission', 'Commission')} ({row['id']}){ext}"
        yield ("Commission Files",), filename, src

    conn = get_conn()
    proof_rows = conn.execute(
        "SELECT day, label, proof_filename, proof_original_name FROM no_work_days WHERE proof_filename IS NOT NULL"
    ).fetchall()
    conn.close()
    for row in proof_rows:
        src = HALF_DAY_PROOF_DIR / row["proof_filename"]
        if not src.exists():
            continue
        ext = Path(row["proof_original_name"] or row["proof_filename"]).suffix
        yield ("Half Day Proof",), f"{row['day']} - {_safe_name(row['label'] or 'Half day', 'Half day')}{ext}", src


def _mirror_documents_folder(backup_dir: Path):
    """Mirrors Transaction Manager's uploaded files AND Commission Tracker's
    per-entry file uploads into human-browsable folders (real names, not the
    internal stored/uuid filenames) rather than a flat raw copy of
    DOCUMENTS_DIR:

      * 'Transaction Checklist Documents/<Type>/<Document Name><ext>' — the
        shared blank template for each document on a type's checklist.
      * 'Transactions/<Transaction Title> (id)/<Document Name> - Template
        <ext>' and '... - Signed<ext>' — one folder per actual transaction
        (across every folder: active/closings/archive), using that
        transaction's own snapshotted document names.
      * 'Commission Files/<Title> (id)<ext>' — one file per commission entry
        that has an attached photo/file upload.

    Full diff each run: copies new/changed files AND deletes anything in
    the backup no longer expected (deleted document, renamed transaction,
    removed signed upload, transaction itself deleted), same principle as
    the CRM's instant-mirror deletions elsewhere."""
    roots = {
        "Transaction Checklist Documents": backup_dir / "Transaction Checklist Documents",
        "Transactions": backup_dir / "Transactions",
        "Commission Files": backup_dir / "Commission Files",
        "Half Day Proof": backup_dir / "Half Day Proof",
    }
    expected = set()

    for rel_parts, filename, src in _iter_document_backup_files():
        dest = backup_dir.joinpath(*rel_parts, filename)
        _copy_if_newer(src, dest, expected)

    for root in roots.values():
        if not root.exists():
            continue
        for existing in list(root.rglob("*")):
            if existing.is_file() and existing not in expected:
                existing.unlink(missing_ok=True)
        for existing in sorted([p for p in root.rglob("*") if p.is_dir()], key=lambda p: -len(str(p))):
            try:
                existing.rmdir()  # only removes it if now empty
            except OSError:
                pass


def _push_documents_to_google_drive(access_token: str, root_folder_id: str):
    """Pushes the same Transaction Manager + Commission Tracker files
    `_mirror_documents_folder()` writes locally up to Mario's REAL Google
    Drive, in the same nested folder structure, then removes anything in
    those folders that's no longer expected (a removed document, a deleted
    transaction) -- the same deletion-propagation every other backup
    destination gets.

    The three root folders are walked FIRST (a full recursive listing, so a
    subfolder whose last file was removed still gets cleaned up). That
    listing also says which files Drive already has, so only files that are
    new, changed since this server last sent them, or missing from Drive
    are uploaded -- several at a time. Re-sending every file one by one on
    every pass is what made a full backup take minutes.
    Every step is individually tolerant of failure -- one bad file/folder
    must never abort the rest."""
    with _drive_docs_lock:
        state = _get_drive_state(root_folder_id)
        sent = state["documents"]

        items = []
        expected = {}
        for rel_parts, filename, src in _iter_document_backup_files():
            expected.setdefault(rel_parts, set()).add(filename)
            items.append((rel_parts, filename, src))

        found_files = {}   # (rel_parts, filename) -> Drive file id
        folder_id_cache = {(): root_folder_id}
        for root_name in ("Transaction Checklist Documents", "Transactions", "Commission Files", "Half Day Proof"):
            try:
                root_id = google_drive_api.find_or_create_folder(access_token, root_name, root_folder_id)
                folder_id_cache[(root_name,)] = root_id
                _prune_drive_folder(access_token, root_id, (root_name,), expected, found_files, folder_id_cache)
            except Exception:
                continue

        def _folder_id_for(rel_parts):
            if rel_parts in folder_id_cache:
                return folder_id_cache[rel_parts]
            parent_id = _folder_id_for(rel_parts[:-1])
            fid = google_drive_api.find_or_create_folder(access_token, rel_parts[-1], parent_id)
            folder_id_cache[rel_parts] = fid
            return fid

        pending = []
        for rel_parts, filename, src in items:
            key = "/".join(rel_parts + (filename,))
            try:
                content = src.read_bytes()
            except Exception:
                continue
            digest = hashlib.sha1(content).hexdigest()
            existing_id = found_files.get((rel_parts, filename))
            if existing_id and sent.get(key) == digest:
                continue
            try:
                folder_id = _folder_id_for(rel_parts)
            except Exception:
                continue
            mimetype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            pending.append((key, filename, content, digest, mimetype, folder_id, existing_id))

        def _upload(item):
            key, filename, content, digest, mimetype, folder_id, existing_id = item
            google_drive_api.upload_or_update_file(
                access_token, filename, content, mimetype, folder_id, existing_id=existing_id,
            )
            return key, digest

        if pending:
            with ThreadPoolExecutor(max_workers=DRIVE_PUSH_WORKERS) as pool:
                for fut in [pool.submit(_upload, item) for item in pending]:
                    try:
                        key, digest = fut.result()
                        sent[key] = digest
                    except Exception:
                        continue
        # Forget files that no longer exist locally, so the saved state
        # doesn't grow forever.
        live_keys = {"/".join(r + (f,)) for r, f, _ in items}
        for key in list(sent):
            if key not in live_keys:
                sent.pop(key, None)
        _save_drive_state()


def _prune_drive_folder(access_token: str, folder_id: str, rel_parts: tuple, expected: dict,
                        found_files: dict = None, found_folders: dict = None) -> bool:
    """Recursively deletes anything under folder_id that isn't listed in
    `expected` (a rel_parts -> {filenames} map), removing now-empty
    subfolders too. Returns True if folder_id itself ends up completely
    empty, so the caller can remove it as well. When given, found_files
    collects the id of every expected file Drive already has, and
    found_folders the id of every subfolder kept, so the caller can update
    them in place without searching for each one again."""
    try:
        children = google_drive_api.list_files_in_folder(access_token, folder_id)
    except Exception:
        return False
    expected_names = expected.get(rel_parts, set())
    remaining = 0
    for child in children:
        try:
            if child.get("is_folder"):
                child_parts = rel_parts + (child["name"],)
                child_empty = _prune_drive_folder(
                    access_token, child["id"], child_parts, expected, found_files, found_folders,
                )
                if child_empty and child_parts not in expected:
                    google_drive_api.delete_file(access_token, child["id"])
                else:
                    remaining += 1
                    if found_folders is not None:
                        found_folders.setdefault(child_parts, child["id"])
            elif child["name"] in expected_names:
                remaining += 1
                if found_files is not None:
                    key = (rel_parts, child["name"])
                    if key in found_files:
                        # A duplicate copy of the same file -- keep one.
                        google_drive_api.delete_file(access_token, child["id"])
                    else:
                        found_files[key] = child["id"]
            else:
                google_drive_api.delete_file(access_token, child["id"])
        except Exception:
            remaining += 1
    return remaining == 0


def _safe_name(name: str, fallback: str) -> str:
    """Filesystem-safe version of a human name for a backup file/folder —
    strips characters Windows rejects but keeps spaces/apostrophes/parens so
    the result still reads naturally when Mario browses the backup folder."""
    cleaned = re.sub(r'[<>:"/\\|?*]', "", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback


def _write_crm_contacts_export(backup_dir: Path):
    """One human-readable .txt file per client under 'CRM Contacts/' — so
    Mario's contacts are actually browsable/readable straight from OneDrive
    or Google Drive, not just locked inside the raw urto_crm.db file. Cheap
    (small text files), so this runs on the INSTANT mirror path, not just
    the periodic snapshot — deletion propagates the same way as everywhere
    else: anything not in the current client list gets removed."""
    dest_root = backup_dir / "CRM Contacts"
    dest_root.mkdir(parents=True, exist_ok=True)

    clients = list_clients()
    expected = set()
    for c in clients:
        fname = f"{_safe_name(c['name'], 'Unnamed Client')} ({c['id']}).txt"
        expected.add(fname)
        lines = [
            c["name"] or "(no name)",
            f"Phone: {c.get('phone') or '—'}",
            f"Address: {c.get('address') or '—'}",
            f"Contact info: {c.get('contact_info') or '—'}",
            f"Client since: {c.get('created_at') or '—'}",
            "",
        ]
        if c.get("frequency_label"):
            lines.append(f"Individual follow-up: {c['frequency_label']} — next: {c.get('next_followup_date') or '—'}")
        for lf in c.get("list_followups") or []:
            lines.append(f"Contact List follow-up ({lf['name']}): next {lf['next_call_date']}")
        if not c.get("frequency_label") and not c.get("list_followups"):
            lines.append("No automatic follow-up.")
        lines.append("")
        lines.append("--- Notes ---")
        notes = list_notes(c["id"])
        if notes:
            for n in notes:
                lines.append(f"[{n.get('created_at', '')}] {n.get('text', '')}")
        else:
            lines.append("(no notes yet)")
        try:
            (dest_root / fname).write_text("\n".join(lines), encoding="utf-8")
        except OSError:
            pass

    for existing in dest_root.glob("*.txt"):
        if existing.name not in expected:
            existing.unlink(missing_ok=True)


def _write_full_data_export(backup_dir: Path):
    """Single JSON file with EVERY piece of URTO data — clients, notes,
    contact lists + membership, calendar events, transactions + their
    documents, document checklists, and the weekly lookup count. Meant to
    be pasted straight into a fresh Claude conversation to describe the
    entire current state of Mario's CRM (e.g. to rebuild/restore it, or
    just as a complete point-in-time reference) — cheap to regenerate
    (a handful of SELECTs + json.dumps), so it runs on every single instant
    mirror, not just the periodic snapshot."""
    conn = get_conn()
    export = {
        "_note": (
            "Full data export of URTO (Mario Bengochea's real-estate CRM/tool). "
            "This file is regenerated automatically every time any data changes. "
            "It describes every client, note, follow-up, contact list, calendar "
            "event, transaction, commission, showing route, EOS rock and waterfall "
            "item currently in the app, plus activity_log: a running, timestamped "
            "record (Miami time) of every change, newest last."
        ),
        "exported_at": _now().isoformat(timespec="seconds"),
        "clients": [dict(r) for r in conn.execute("SELECT * FROM clients ORDER BY id").fetchall()],
        "notes": [dict(r) for r in conn.execute("SELECT * FROM notes ORDER BY id").fetchall()],
        "call_log": [dict(r) for r in conn.execute("SELECT * FROM call_log ORDER BY id").fetchall()],
        "dialer_calls": [dict(r) for r in conn.execute("SELECT * FROM dialer_calls ORDER BY id").fetchall()],
        "weekly_scorecards": [dict(r) for r in conn.execute("SELECT * FROM weekly_scorecards ORDER BY week_start").fetchall()],
        "no_work_days": [dict(r) for r in conn.execute("SELECT * FROM no_work_days ORDER BY day").fetchall()],
        "deleted_clients": [dict(r) for r in conn.execute("SELECT * FROM deleted_clients ORDER BY id").fetchall()],
        "trash": [dict(r) for r in conn.execute("SELECT * FROM trash ORDER BY id").fetchall()],
        "contact_lists": [dict(r) for r in conn.execute("SELECT * FROM contact_lists ORDER BY id").fetchall()],
        "contact_list_members": [dict(r) for r in conn.execute("SELECT * FROM contact_list_members").fetchall()],
        "cre_units": [dict(r) for r in conn.execute("SELECT * FROM cre_units ORDER BY id").fetchall()],
        "chess_pieces": [dict(r) for r in conn.execute("SELECT * FROM chess_pieces ORDER BY id").fetchall()],
        "events": [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY id").fetchall()],
        "document_types": [dict(r) for r in conn.execute("SELECT * FROM document_types ORDER BY id").fetchall()],
        "transactions": [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id").fetchall()],
        "transaction_documents": [
            dict(r) for r in conn.execute("SELECT * FROM transaction_documents ORDER BY id").fetchall()
        ],
        "lookup_stats": [dict(r) for r in conn.execute("SELECT * FROM lookup_stats ORDER BY week_start").fetchall()],
        "text_presets": [dict(r) for r in conn.execute("SELECT * FROM text_presets ORDER BY sort_order, id").fetchall()],
        "text_sequences": [dict(r) for r in conn.execute("SELECT * FROM text_sequences ORDER BY id").fetchall()],
        "text_sequence_sends": [dict(r) for r in conn.execute("SELECT * FROM text_sequence_sends ORDER BY id").fetchall()],
        "commission_entries": [dict(r) for r in conn.execute("SELECT * FROM commission_entries ORDER BY id").fetchall()],
        "eos_rocks": [dict(r) for r in conn.execute("SELECT * FROM eos_rocks ORDER BY days").fetchall()],
        "waterfall_items": [dict(r) for r in conn.execute("SELECT * FROM waterfall_items ORDER BY sort_order, id").fetchall()],
        "showing_days": [dict(r) for r in conn.execute("SELECT * FROM showing_days ORDER BY id").fetchall()],
        "showing_stops": [dict(r) for r in conn.execute("SELECT * FROM showing_stops ORDER BY id").fetchall()],
        "skiptrace_results": [dict(r) for r in conn.execute("SELECT * FROM skiptrace_results ORDER BY id").fetchall()],
        "lead_tier_moves": [dict(r) for r in conn.execute("SELECT * FROM lead_tier_moves ORDER BY id").fetchall()],
        "whiteboard_notes": [dict(r) for r in conn.execute("SELECT * FROM whiteboard_notes ORDER BY id").fetchall()],
        "year_goals": [dict(r) for r in conn.execute("SELECT * FROM year_goals ORDER BY year, sort_order, id").fetchall()],
        "activity_log": [dict(r) for r in conn.execute("SELECT * FROM activity_log ORDER BY id").fetchall()],
    }
    conn.close()
    try:
        (backup_dir / "URTO_Full_Data_Export.json").write_text(
            json.dumps(export, indent=2, default=str), encoding="utf-8"
        )
    except OSError:
        pass


def _insert_export_rows(conn, table: str, rows: list) -> int:
    """Inserts rows exactly as exported, using whichever columns are
    actually present in each row dict (the export is literally `dict(r)`
    off a `SELECT *`, so the keys always match the real column names —
    safer than hand-typing a column list here that could silently drift
    out of sync with the schema)."""
    if not rows:
        return 0
    columns = list(rows[0].keys())
    placeholders = ", ".join("?" for _ in columns)
    sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
    for row in rows:
        conn.execute(sql, [row.get(c) for c in columns])
    return len(rows)


def import_full_data_export(data: dict) -> dict:
    """One-time bulk import of the URTO_Full_Data_Export.json backup format
    (see _write_full_data_export above) into a fresh database — used by the
    hosted deployment (hosted_app.py) to bring Mario's real existing CRM
    data over instead of starting empty. Preserves every original row id
    exactly, since notes/events/contact_list_members/transaction_documents
    all reference each other by id — remapping ids would mean rewriting
    every cross-reference in the export. Refuses to run at all if the
    database already has any clients, so this can only ever seed a
    genuinely empty database, never silently merge into or duplicate real
    data that's already there. Insert order respects every foreign key
    (clients before notes/events, contact_lists before its members,
    document_types/transactions before transaction_documents)."""
    conn = get_conn()
    existing = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
    if existing > 0:
        conn.close()
        return {
            "imported": False,
            "error": "This database already has clients — import only runs on an empty database, to avoid id collisions or duplicating data.",
        }

    table_order = [
        "clients", "notes", "call_log", "dialer_calls", "contact_lists", "contact_list_members", "cre_units",
        "chess_pieces", "events", "document_types", "transactions", "transaction_documents",
        "lookup_stats", "text_presets", "text_sequences", "text_sequence_sends", "commission_entries", "eos_rocks", "waterfall_items",
        "showing_days", "showing_stops", "skiptrace_results", "weekly_scorecards", "no_work_days", "deleted_clients", "trash", "lead_tier_moves", "whiteboard_notes", "year_goals", "activity_log",
    ]
    counts = {}
    try:
        # init_db() auto-seeds document_types with the four default
        # Transaction Manager checklists (see DEFAULT_DOCUMENT_TYPES) even on
        # a database with zero clients, so a "genuinely fresh" DB still has
        # rows here whose ids collide with the exported ones. This import is
        # a full takeover of a fresh instance, so the seeded placeholders are
        # exactly what's meant to be replaced by Mario's real (possibly
        # customized) checklist from the export.
        conn.execute("DELETE FROM document_types")
        # Same for the three seeded (blank) EOS rocks -- replaced by the
        # exported ones, but only if the export actually carries them.
        if data.get("eos_rocks"):
            conn.execute("DELETE FROM eos_rocks")
        for table in table_order:
            counts[table] = _insert_export_rows(conn, table, data.get(table) or [])
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        return {"imported": False, "error": str(e)}
    conn.close()
    on_data_changed("full data import")
    return {"imported": True, "counts": counts}


def _write_code_download_link(backup_dir: Path):
    """A plain-text pointer to the app's own code, sitting right next to the
    data backups — so recovering from losing this PC entirely is genuinely
    two steps (GitHub for the code, this backup folder for the data), not
    'go find the GitHub link from somewhere else.' Static content, so this
    is nearly free to rewrite on every instant mirror."""
    text = (
        "URTO — code recovery\n"
        "=====================\n\n"
        "This folder has your DATA (client/CRM database, documents, this "
        "text file). The APP ITSELF (the code) lives on GitHub, not here:\n\n"
        f"Download link (ZIP): {GITHUB_ZIP_URL}\n"
        f"Repository page: {GITHUB_REPO_URL}\n\n"
        "If you ever lose this PC or need a fresh install:\n"
        "  1. Download the ZIP link above and extract it — that's the app.\n"
        "  2. Copy urto_crm.db and the documents/ folder from this backup "
        "folder into the new install's data location (URTO migrates it "
        "into place automatically the first time it runs).\n"
        "  3. Re-run 'Create URTO Updater Desktop Icon.vbs' once so future "
        "updates go back to being one click.\n"
    )
    try:
        (backup_dir / "CODE_DOWNLOAD_LINK.txt").write_text(text, encoding="utf-8")
    except OSError:
        pass


def _instant_document_mirror():
    """Mirrors the Transaction Manager + Commission Tracker document folders
    to every backup destination right away — called from the specific
    document-mutation functions (upload/remove a template, signed, or
    commission file; create/delete a transaction or commission entry)
    rather than from the general on_data_changed() instant path, so routine
    note/follow-up saves don't pay for real file I/O on every single edit —
    only actual document changes do. The real Google Drive API push (a
    genuine outbound network round-trip) is fired on a background thread —
    same reasoning as on_data_changed()'s own backup dispatch (build order
    #83) and push_test() (build order #85): a slow/stuck Drive call must
    never make the save request itself hang."""
    for dest_info in resolve_backup_dirs():
        try:
            _mirror_documents_folder(dest_info["path"])
        except Exception:
            pass
    threading.Thread(target=_push_instant_documents_to_google_drive_safe, daemon=True).start()


def _push_instant_documents_to_google_drive_safe():
    try:
        refresh_token = get_google_oauth_refresh_token()
        if not refresh_token or not google_drive_api.is_configured():
            return
        access_token = google_drive_api.refresh_access_token(refresh_token)
        folder_id = get_google_drive_folder_id()
        if not folder_id:
            folder_id = google_drive_api.find_or_create_folder(access_token, "URTO Backups")
            save_google_drive_folder_id(folder_id)
        _push_documents_to_google_drive(access_token, folder_id)
    except Exception:
        pass


# How many files go up to Google Drive at once. Sending them one at a time
# made a full backup (one file per client) take several minutes.
DRIVE_PUSH_WORKERS = 6

# What this server has already sent to Google Drive (a content hash per
# file, plus the Drive file id for each client's contact file), saved on the
# persistent disk so a restart or redeploy doesn't mean re-uploading every
# file again. Tied to one Drive folder id -- a new folder starts fresh.
_DRIVE_STATE_PATH = DATA_DIR / "drive_push_state.json"
_drive_state = None
_drive_state_lock = threading.Lock()
_drive_docs_lock = threading.Lock()


def _get_drive_state(folder_id: str) -> dict:
    global _drive_state
    with _drive_state_lock:
        if _drive_state is None:
            try:
                _drive_state = json.loads(_DRIVE_STATE_PATH.read_text())
            except Exception:
                _drive_state = {}
        if _drive_state.get("folder_id") != folder_id:
            _drive_state = {"folder_id": folder_id}
        _drive_state.setdefault("contacts", {})
        _drive_state.setdefault("documents", {})
        return _drive_state


def _save_drive_state():
    with _drive_state_lock:
        if _drive_state is None:
            return
        try:
            tmp = _DRIVE_STATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(_drive_state))
            tmp.replace(_DRIVE_STATE_PATH)
        except Exception:
            pass


def _push_contacts_to_google_drive(access_token: str, folder_id: str, contacts_dir: Path, verify: bool):
    """Uploads each client's CRM Contacts .txt whose content changed since
    this server last sent it, several at a time. On a verify pass (every
    full backup) the Drive folder is listed once: files someone deleted in
    Drive get re-sent, and files for clients no longer in the CRM are
    removed, matching the local export. Raises only if every single upload
    failed (a real problem worth reporting), not on one bad file."""
    files = sorted(contacts_dir.glob("*.txt"))
    state = _get_drive_state(folder_id)
    cache = state["contacts"]

    contacts_folder_id = state.get("contacts_folder_id")
    on_drive = None
    if verify or not contacts_folder_id:
        found_id = google_drive_api.find_or_create_folder(access_token, "CRM Contacts", folder_id)
        if found_id != contacts_folder_id:
            cache.clear()
        contacts_folder_id = state["contacts_folder_id"] = found_id
    if verify:
        on_drive = {}
        for item in google_drive_api.list_files_in_folder(access_token, contacts_folder_id):
            if item.get("is_folder"):
                continue
            if item["name"] in on_drive:
                google_drive_api.delete_file(access_token, item["id"])  # duplicate copy
            else:
                on_drive[item["name"]] = item["id"]
        local_names = {f.name for f in files}
        # Only prune when the local export clearly worked (it always has at
        # least one file when the CRM has clients), never against an empty
        # folder that might just mean the export failed this pass.
        if local_names:
            for name, file_id in on_drive.items():
                if name not in local_names:
                    try:
                        google_drive_api.delete_file(access_token, file_id)
                    except Exception:
                        pass
        for name in list(cache):
            if name not in local_names:
                cache.pop(name, None)

    pending = []
    for txt_file in files:
        content = txt_file.read_bytes()
        digest = hashlib.sha1(content).hexdigest()
        entry = cache.get(txt_file.name) or {}
        if on_drive is not None:
            existing_id = on_drive.get(txt_file.name)
            if existing_id and entry.get("hash") == digest:
                continue
        else:
            if entry.get("hash") == digest:
                continue
            existing_id = entry.get("id") or google_drive_api._LOOKUP
        pending.append((txt_file.name, content, digest, existing_id))

    if not pending:
        _save_drive_state()
        return

    def _upload(item):
        name, content, digest, existing_id = item
        res = google_drive_api.upload_or_update_file(
            access_token, name, content, "text/plain", contacts_folder_id, existing_id=existing_id,
        )
        return name, digest, (res or {}).get("id")

    failures, last_error = 0, None
    with ThreadPoolExecutor(max_workers=DRIVE_PUSH_WORKERS) as pool:
        for fut in [pool.submit(_upload, item) for item in pending]:
            try:
                name, digest, file_id = fut.result()
                cache[name] = {"hash": digest, "id": file_id}
            except Exception as e:
                failures += 1
                last_error = e
    _save_drive_state()
    if failures and failures == len(pending):
        raise last_error


def _google_drive_api_push(local_dir: Path, snapshot: bool) -> bool:
    """Pushes the same files just written to the "Local" destination up to
    Mario's REAL Google Drive over the API (see google_drive_api.py) —
    the only way a hosted deployment (no filesystem access to a locally-
    synced Drive folder, unlike desktop) can reach Google Drive at all.
    Reuses the bytes already written locally rather than regenerating them
    a second time. Returns True on success; any failure here must never
    break the rest of the backup, so this is always called from inside a
    try/except by the caller."""
    refresh_token = get_google_oauth_refresh_token()
    if not refresh_token or not google_drive_api.is_configured():
        return False

    access_token = google_drive_api.refresh_access_token(refresh_token)
    folder_id = get_google_drive_folder_id()
    if not folder_id:
        folder_id = google_drive_api.find_or_create_folder(access_token, google_drive_api.BACKUP_FOLDER_NAME)
        save_google_drive_folder_id(folder_id)
    if _get_setting("google_drive_folder_named") != google_drive_api.BACKUP_FOLDER_NAME:
        try:
            google_drive_api.rename_file(access_token, folder_id, google_drive_api.BACKUP_FOLDER_NAME)
            _set_setting("google_drive_folder_named", google_drive_api.BACKUP_FOLDER_NAME)
        except Exception as e:
            # The cached folder was deleted/trashed in Drive -- start a
            # fresh one instead of failing every push from here on.
            if getattr(getattr(e, "response", None), "status_code", None) == 404:
                folder_id = google_drive_api.find_or_create_folder(access_token, google_drive_api.BACKUP_FOLDER_NAME)
                save_google_drive_folder_id(folder_id)
                _set_setting("google_drive_folder_named", google_drive_api.BACKUP_FOLDER_NAME)
            else:
                raise

    # The full JSON export goes first: it's the one file meant to reflect
    # every single change, so it shouldn't wait behind anything else.
    json_path = local_dir / "URTO_Full_Data_Export.json"
    if json_path.exists():
        google_drive_api.upload_or_update_file(
            access_token, json_path.name, json_path.read_bytes(), "application/json", folder_id,
        )

    db_bytes = (local_dir / LATEST_NAME).read_bytes()
    google_drive_api.upload_or_update_file(access_token, LATEST_NAME, db_bytes, "application/x-sqlite3", folder_id)

    contacts_dir = local_dir / "CRM Contacts"
    if contacts_dir.exists():
        _push_contacts_to_google_drive(access_token, folder_id, contacts_dir, verify=snapshot)

    if snapshot:
        snaps = sorted(local_dir.glob("urto_crm_[0-9]*.db"))
        if snaps:
            newest = snaps[-1]
            google_drive_api.upload_or_update_file(
                access_token, newest.name, newest.read_bytes(), "application/x-sqlite3", folder_id,
            )
        # Real uploaded files (Transaction Manager templates/signed copies,
        # Commission Tracker attachments) also ride the periodic snapshot
        # pass, as a backstop in case a prior instant push (see
        # _instant_document_mirror()) never fired or failed.
        try:
            _push_documents_to_google_drive(access_token, folder_id)
        except Exception:
            pass

    return True


def _write_backup(reason, snapshot: bool, keep=30, push_drive=True) -> dict:
    """Copy the live DB to every backup destination (OneDrive/Google
    Drive/Local — see resolve_backup_dirs()). Always refreshes the live
    mirror, the human-readable CRM Contacts export, and the full JSON data
    export (all cheap); when snapshot=True also writes a timestamped DB
    copy, prunes old ones, and mirrors the Transaction Manager documents
    folders (kept off the high-frequency instant-mirror path since it can
    involve real file I/O — see _instant_document_mirror() for the
    document-specific exception). One destination failing (e.g. a cloud
    folder briefly locked) never blocks the others."""
    global _dirty, _last_backup
    with _backup_lock:
        if not DB_PATH.exists():
            return _last_backup
        results = []
        local_dir = None
        for dest_info in resolve_backup_dirs():
            backup_dir = dest_info["path"]
            if dest_info["label"] == "Local":
                local_dir = backup_dir
            try:
                mirror = backup_dir / LATEST_NAME
                shutil.copy2(DB_PATH, mirror)
                dest_path = mirror

                if snapshot:
                    stamp = _now().strftime("%Y%m%d_%H%M%S")
                    dest_path = backup_dir / f"urto_crm_{stamp}.db"
                    shutil.copy2(DB_PATH, dest_path)
                    snaps = sorted(backup_dir.glob("urto_crm_[0-9]*.db"))
                    for old in snaps[:-keep]:
                        old.unlink(missing_ok=True)

                try:
                    _write_crm_contacts_export(backup_dir)
                except Exception:
                    pass
                try:
                    _write_full_data_export(backup_dir)
                except Exception:
                    pass
                try:
                    _write_code_download_link(backup_dir)
                except Exception:
                    pass
                if snapshot:
                    try:
                        _mirror_documents_folder(backup_dir)
                    except Exception:
                        pass  # never let a documents-folder hiccup break the DB backup

                results.append({"label": dest_info["label"], "path": str(dest_path)})
            except Exception:
                continue

        if local_dir is not None and push_drive:
            try:
                if _google_drive_api_push(local_dir, snapshot):
                    results.append({"label": "Google Drive (real)", "path": "Google Drive"})
                    _record_google_drive_result(None)
            except Exception as e:
                # A Google API hiccup must never break the rest of the
                # backup -- but it must never be silent either (it used to
                # be: if Google cut the connection, nothing anywhere said so).
                _record_google_drive_result(e)

        _dirty = False
        _last_backup = {"at": _now().isoformat(timespec="seconds"), "destinations": results, "reason": reason}
        return _last_backup


_full_backup_running = 0
_full_backup_again = False
_full_backup_state_lock = threading.Lock()


def _end_full_backup():
    """Called when a full backup finishes. If another one was asked for
    while it ran (e.g. Google was reconnected mid-pass, so this pass may
    have used the old connection), run exactly one more in the background."""
    global _full_backup_running, _full_backup_again
    with _full_backup_state_lock:
        _full_backup_running -= 1
        again = _full_backup_again and _full_backup_running == 0
        if again:
            _full_backup_again = False
    if again:
        start_backup_in_background("follow-up")


def backup_now(reason="manual", keep=30, push_drive=True) -> dict:
    """Full backup: refresh the live mirror and write a timestamped snapshot."""
    global _full_backup_running
    with _full_backup_state_lock:
        _full_backup_running += 1
    try:
        return _write_backup(reason, snapshot=True, keep=keep, push_drive=push_drive)
    finally:
        _end_full_backup()


def is_full_backup_running() -> bool:
    return _full_backup_running > 0


def start_backup_in_background(reason="manual") -> bool:
    """Runs a full backup without making the caller wait for it. A full
    backup can take a while on the hosted server (it re-checks everything
    in Google Drive), and a "Backup Now" click used to sit on "Backing up…"
    the whole time. If one is already running, this one is queued to run
    right after it (once, however many times it's asked) and returns False."""
    global _full_backup_running, _full_backup_again
    with _full_backup_state_lock:
        if _full_backup_running > 0:
            _full_backup_again = True
            return False
        _full_backup_running += 1

    def _run():
        try:
            _write_backup(reason, snapshot=True)
        except Exception:
            pass
        finally:
            _end_full_backup()

    threading.Thread(target=_run, daemon=True).start()
    return True


def backup_instant(reason="save") -> dict:
    """Instant backup after a data change: refresh the live mirror only, so the
    current state (including deletions) is on every backup destination
    immediately without churning through the capped snapshot history on
    every single edit."""
    return _write_backup(reason, snapshot=False)


class _deferred_backup:
    """Context manager for a loop that calls create_client/update_client/
    add_note many times in one request (a bulk import) — each of those
    normally calls on_data_changed() itself, which does a FULL instant
    mirror (whole-DB copy + a re-written CRM Contacts .txt per existing
    client + the full JSON export, to every backup destination). Doing
    that once per row in a 50+ row import means dozens of full mirror
    passes in a single request, which on a real OneDrive/Google Drive
    synced folder (or just a CRM with a few hundred existing clients) is
    slow enough to look hung. Inside this block, on_data_changed() is
    swapped for the cheap mark_dirty()-only version; the real one-time
    mirror runs once when the block exits."""
    def __enter__(self):
        global on_data_changed
        self._real = on_data_changed
        def _cheap(reason="save", detail=""):
            _log_activity(reason, detail)
            mark_dirty()
        on_data_changed = _cheap
        return self

    def __exit__(self, *exc):
        global on_data_changed
        on_data_changed = self._real
        on_data_changed("bulk import")
        return False


ACTIVITY_LOG_KEEP = 20000


def _client_name(client_id) -> str:
    try:
        conn = get_conn()
        r = conn.execute("SELECT name FROM clients WHERE id = ?", (client_id,)).fetchone()
        conn.close()
        return r["name"] if r else f"client #{client_id}"
    except Exception:
        return f"client #{client_id}"


def _log_activity(reason, detail=""):
    """Appends one row to activity_log. Never allowed to break a save."""
    try:
        conn = get_conn()
        conn.execute(
            "INSERT INTO activity_log (at, action, detail) VALUES (?, ?, ?)",
            (_now().isoformat(timespec="seconds"), reason or "save", (detail or "")[:500]),
        )
        conn.execute(
            "DELETE FROM activity_log WHERE id <= (SELECT MAX(id) FROM activity_log) - ?",
            (ACTIVITY_LOG_KEEP,),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


# One background worker runs instant backups. A change that lands while a
# pass is already running just sets _instant_pending, and the worker runs
# exactly one more pass afterward -- so a burst of edits can't queue up a
# pile of full backup passes (each with its own Google Drive round-trip),
# and the last pass always reflects the latest change.
_instant_state_lock = threading.Lock()
_instant_pending = False
_instant_worker_running = False
_instant_reason = "save"


def _instant_backup_worker():
    global _instant_pending, _instant_worker_running
    while True:
        with _instant_state_lock:
            if not _instant_pending:
                _instant_worker_running = False
                return
            _instant_pending = False
            reason = _instant_reason
        try:
            backup_instant(reason)
        except Exception:
            # A backup failure (e.g. a cloud folder briefly locked) must
            # never break the actual save — the dirty flag means the
            # watcher retries.
            pass
        with _instant_state_lock:
            if _instant_pending:
                mark_dirty()  # backup_instant() cleared it; more is still coming


def on_data_changed(reason="save", detail=""):
    """Called after any CRM mutation: mirror everywhere right away, and flag
    the DB so the slow watcher also lays down a timestamped history
    snapshot. The mirror itself runs on a background thread rather than
    blocking the request that triggered it -- on the hosted deployment,
    backup_instant() includes a REAL synchronous Google Drive API round-
    trip (token refresh + folder lookup + file uploads, see
    _google_drive_api_push), and a slow/degraded connection there was
    stretching an ordinary save (e.g. adding one calendar event) long
    enough to hit Render's own request timeout -- which looks to Mario
    like "Saving..." forever, then "Couldn't reach URTO's server," even
    though the actual database write had already succeeded instantly.
    _write_backup()'s own _backup_lock already serializes concurrent
    mirror passes, so firing this off in a new thread per call is safe --
    it just queues behind the lock rather than racing anything."""
    global _instant_pending, _instant_worker_running, _instant_reason
    _log_activity(reason, detail)
    mark_dirty()
    if reason in _GEO_KICK_REASONS:
        _kick_geocode()
    with _instant_state_lock:
        _instant_pending = True
        _instant_reason = reason
        if _instant_worker_running:
            return
        _instant_worker_running = True
    threading.Thread(target=_instant_backup_worker, daemon=True).start()


# A closed deal should show up on the Map right away, not whenever the
# background pass next comes around (build order #221).
_GEO_KICK_REASONS = {"transaction created", "transaction updated", "commission entry added",
                     "commission entry updated", "closings processed"}


def _kick_geocode():
    def run():
        try:
            geocode_pending(time_budget=25, max_items=10)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def backup_if_dirty():
    if _dirty:
        backup_now("auto")


def _describe_google_error(e) -> str:
    resp = getattr(e, "response", None)
    body = ""
    if resp is not None:
        try:
            body = resp.text[:300]
        except Exception:
            body = ""
    return (f"{e} {body}").strip()[:500]


def _record_google_drive_result(error):
    """Persists the outcome of the latest real Google Drive push so the CRM
    tab (and hosted_app.py's alert watcher) can show it. Saved in
    app_settings, not memory, so a Render restart doesn't hide a failure."""
    if error is None:
        _set_setting("gdrive_last_ok_at", _now().isoformat(timespec="seconds"))
        _set_setting("gdrive_last_error", "")
        return
    text = _describe_google_error(error)
    _set_setting("gdrive_last_error", text)
    _set_setting("gdrive_last_error_at", _now().isoformat(timespec="seconds"))


def get_google_drive_health() -> dict:
    """Is the real Google Drive backup actually working right now?
    needs_reconnect is true when Google rejected the saved connection
    (invalid_grant) -- with a Google Cloud app still in "Testing" mode
    this happens every 7 days, and the only fix is a fresh Connect click
    (plus publishing the app so it stops recurring)."""
    error = _get_setting("gdrive_last_error") or ""
    return {
        "connected": bool(get_google_oauth_refresh_token()),
        "last_ok_at": _get_setting("gdrive_last_ok_at"),
        "error": error,
        "error_at": _get_setting("gdrive_last_error_at") if error else None,
        "needs_reconnect": "invalid_grant" in error or "unauthorized_client" in error,
        "folder_name": google_drive_api.BACKUP_FOLDER_NAME,
    }


def get_backup_status() -> dict:
    onedrive = os.environ.get("OneDriveConsumer") or os.environ.get("OneDrive")
    gdrive = get_google_drive_dir()
    return {
        "destinations": [{"label": d["label"], "path": str(d["path"])} for d in resolve_backup_dirs()],
        "onedrive_detected": bool(onedrive),
        "google_drive_detected": bool(gdrive),
        "google_drive_dir": str(gdrive) if gdrive else None,
        "last_backup_at": _last_backup["at"],
        "backup_running": is_full_backup_running(),
        "last_backup_destinations": _last_backup.get("destinations"),
        "google_drive_api_available": google_drive_api.is_configured(),
        "google_drive_api_connected": bool(get_google_oauth_refresh_token()),
        "google_drive_api_health": get_google_drive_health(),
    }


def get_meeting_provider_status() -> dict:
    """Whether each Virtual Meeting provider (build order #89) is set up
    on the server (CLIENT_ID/SECRET env vars present) and actually usable
    for CREATING A MEETING right now. This is deliberately a stricter
    check than backup status's google_drive_api_connected: a refresh token
    existing only proves Mario connected to SOMETHING at some point, not
    that the connection actually carries Calendar access. Mario hit this
    for real -- his Google connection predated Calendar being added to the
    scope (see build order #89), so a refresh token existed and the old
    check happily reported "connected" while every real meeting creation
    403'd with "insufficient authentication scopes." Comparing the actual
    granted scope (recorded at the OAuth callback, see
    save_google_oauth_scope/save_microsoft_oauth_scope) against what's
    needed catches that case -- and also means a FUTURE scope widening
    will self-heal the same way, without needing another one-off "always
    show the reconnect button" patch. A connection made before this scope
    tracking existed at all has no recorded scope and correctly reads as
    needing reconsent too, rather than being trusted on faith."""
    google_scope = (get_google_oauth_scope() or "").lower()
    microsoft_scope = (get_microsoft_oauth_scope() or "").lower()
    return {
        "google_meet_available": google_drive_api.is_configured(),
        "google_meet_connected": bool(get_google_oauth_refresh_token()) and "calendar" in google_scope,
        "teams_available": microsoft_graph_api.is_configured(),
        "teams_connected": bool(get_microsoft_oauth_refresh_token()) and "calendars" in microsoft_scope,
    }


def _count_clients_in_db(db_path: Path):
    """Read-only client count from an arbitrary sqlite file — used to judge
    backup snapshots without ever risking a write to them. Returns None if
    the file doesn't exist or isn't a valid URTO database (a corrupt/partial
    copy, or a version too old to have the clients table)."""
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute("SELECT COUNT(*) AS c FROM clients").fetchone()
        conn.close()
        return row[0]
    except Exception:
        return None


def list_available_snapshots() -> list:
    """Every DB backup file (the always-current live mirror + every
    timestamped snapshot) across every backup destination, newest first,
    each annotated with how many clients it actually contains. Powers both
    check_data_health() below and the in-app 'Restore from backup' tool —
    Mario should never need a console or a manual file copy to recover from
    a bad state."""
    results = []
    for dest in resolve_backup_dirs():
        backup_dir = dest["path"]
        if not backup_dir.exists():
            continue
        candidates = []
        latest = backup_dir / LATEST_NAME
        if latest.exists():
            candidates.append(latest)
        candidates.extend(sorted(backup_dir.glob("urto_crm_[0-9]*.db"), reverse=True))
        for f in candidates:
            try:
                mtime = datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")
            except OSError:
                mtime = None
            results.append({
                "destination": dest["label"],
                "filename": f.name,
                "path": str(f),
                "modified_at": mtime,
                "client_count": _count_clients_in_db(f),
            })
    results.sort(key=lambda r: r["modified_at"] or "", reverse=True)
    return results


def _count_table_in_db(db_path: Path, table: str):
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        conn.close()
        return row[0]
    except Exception:
        return None


def _read_data_health_counts():
    """(live, best-known-in-the-mirror) for clients, notes and call history."""
    mirrors = [
        s for s in list_available_snapshots()
        if s["filename"] == LATEST_NAME and s["client_count"] is not None
    ]
    out = {}
    for label, table in (("clients", "clients"), ("notes", "notes"), ("calls", "call_log")):
        current = _count_table_in_db(DB_PATH, table) or 0
        vals = [_count_table_in_db(Path(m["path"]), table) for m in mirrors]
        best = max([v for v in vals if v is not None], default=current)
        out[label] = (current, best)
    return out


# ---- Offline copy for the desktop app (build order #185) ----
# The PC version keeps a copy of this database so it can keep working when
# the internet is down (see offline_mode.py). These keys are removed from
# the copy: they're only useful on the server, and the copy must never be
# able to reach Google, Microsoft or the phone on its own.
_OFFLINE_COPY_STRIP_SETTINGS = (
    "google_oauth_refresh_token", "microsoft_oauth_refresh_token", "briefing_api_token",
    "google_drive_folder_id", "armor_sync_key",
)


def offline_copy_etag() -> str:
    """Changes whenever the database file does, so the desktop can ask
    "anything new?" cheaply instead of downloading the copy every time."""
    try:
        st = DB_PATH.stat()
        return f'"{st.st_mtime_ns}-{st.st_size}"'
    except OSError:
        return '"none"'


def make_offline_copy_bytes() -> bytes:
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db", dir=str(DATA_DIR))
    os.close(fd)
    try:
        src = get_conn()
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            src.close()
        dst.execute(
            f"DELETE FROM app_settings WHERE key IN ({','.join('?' * len(_OFFLINE_COPY_STRIP_SETTINGS))})",
            _OFFLINE_COPY_STRIP_SETTINGS,
        )
        dst.execute("DELETE FROM push_subscriptions")
        dst.commit()
        dst.execute("VACUUM")  # don't leave the removed keys in free pages
        dst.close()
        return Path(tmp).read_bytes()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def check_data_health() -> dict:
    """Compares the LIVE database's client count against the most recent
    known backup mirror (urto_crm_latest.db, whichever destination has the
    newest one) — under normal operation these two should always be in
    lockstep, since on_data_changed() rewrites the mirror shortly after
    anything changes (client added/edited/deleted). If the live DB somehow
    has FEWER clients than that mirror, something bypassed the normal
    save-and-mirror path entirely — e.g. a stale or freshly-recreated
    database file got swapped into place (exactly what happened to Mario:
    contacts added while running one URTO folder never carried over when a
    different folder/location ended up being the one actually running
    later).

    A genuine, intentional deletion by Mario is *usually* invisible to this
    check, since the mirror gets updated to match right away — but since
    build order #83 moved on_data_changed()'s mirror write onto a
    background thread (so a real Google Drive API round-trip can never
    block the save itself), there's now a real — if normally brief —
    window right after any edit/deletion where the live DB has already
    moved but the mirror hasn't caught up yet, especially if a PRIOR
    change's own backup pass is still mid-flight on a slow network call
    (both share _backup_lock). A mismatch caught in exactly that window
    would otherwise look like a false "some data may be missing" alarm for
    a delete Mario just did on purpose. `_dirty` is true for exactly that
    window (set the instant a change happens, cleared only once the
    corresponding backup pass finishes), so a mismatch found while it's
    still true gets a brief bounded wait-and-recheck before ever being
    reported, rather than declaring data loss off a stale mirror read."""
    def verdict(counts):
        short = [k for k in ("clients", "notes", "calls") if counts[k][0] < counts[k][1]]
        res = {
            "ok": not short,
            "current_count": counts["clients"][0], "best_known_count": counts["clients"][1],
            "current_notes": counts["notes"][0], "best_notes": counts["notes"][1],
            "current_calls": counts["calls"][0], "best_calls": counts["calls"][1],
            "short": short,
        }
        return res

    result = verdict(_read_data_health_counts())
    if result["ok"]:
        return result
    for _ in range(15):
        if not _dirty:
            break
        time.sleep(0.2)
    return verdict(_read_data_health_counts())


def list_trash(limit=300) -> list:
    """Recently deleted things, newest first, with a short summary of what
    would come back. 'merged' rows are bookkeeping only (not restorable)."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM trash WHERE kind != 'merged' AND restored_at IS NULL ORDER BY id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        try:
            p = json.loads(r["payload"])
        except ValueError:
            continue
        if r["kind"] == "client":
            c = p.get("client", {})
            summary = f"{len(p.get('notes', []))} notes, {len(p.get('call_log', []))} calls"
            extra = c.get("phone") or c.get("address") or ""
        elif r["kind"] == "note":
            n = p.get("note", {})
            summary = (n.get("text") or "")[:120]
            extra = n.get("created_at") or ""
        else:
            summary = f"{len(p.get('client_ids', []))} members"
            extra = (p.get("list") or {}).get("description") or ""
        out.append({
            "id": r["id"], "kind": r["kind"], "label": r["label"],
            "deleted_at": r["deleted_at"], "summary": summary, "extra": extra,
        })
    return out


def restore_from_trash(trash_id) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM trash WHERE id = ?", (trash_id,)).fetchone()
    if not row or row["restored_at"] or row["kind"] == "merged":
        conn.close()
        raise ValueError("That item isn't in the recycle bin anymore.")
    p = json.loads(row["payload"])
    result = {"kind": row["kind"], "label": row["label"]}
    if row["kind"] == "client":
        c = p["client"]
        new_id = _reinsert_row(conn, "clients", c)
        if not new_id:
            conn.close()
            raise ValueError("Couldn't put this person back.")
        for n in p.get("notes", []):
            _reinsert_row(conn, "notes", n, {"client_id": new_id})
        for cl in p.get("call_log", []):
            _reinsert_row(conn, "call_log", cl, {"client_id": new_id})
        for lid in p.get("list_ids", []):
            if conn.execute("SELECT 1 FROM contact_lists WHERE id = ?", (lid,)).fetchone():
                conn.execute("INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)", (lid, new_id))
        for ev in p.get("events", []):
            _reinsert_row(conn, "events", ev, {"client_id": new_id})
        for pc in p.get("chess_pieces", []):
            _reinsert_row(conn, "chess_pieces", pc, {"client_id": new_id})
        for did in p.get("dialer_call_ids", []):
            conn.execute("UPDATE dialer_calls SET client_id = ? WHERE id = ? AND client_id IS NULL", (new_id, did))
        for sid in p.get("send_ids", []):
            conn.execute("UPDATE text_sequence_sends SET client_id = ? WHERE id = ? AND client_id IS NULL", (new_id, sid))
        conn.execute("DELETE FROM deleted_clients WHERE client_id = ? AND name = ?", (c.get("id"), c.get("name")))
        result["client_id"] = new_id
        result["notes"] = len(p.get("notes", []))
        result["calls"] = len(p.get("call_log", []))
    elif row["kind"] == "note":
        n = p["note"]
        if not conn.execute("SELECT 1 FROM clients WHERE id = ?", (n.get("client_id"),)).fetchone():
            conn.close()
            raise ValueError("The person this note belonged to isn't in your CRM anymore. Restore them first.")
        _reinsert_row(conn, "notes", n)
    elif row["kind"] == "list":
        lst = p["list"]
        new_id = _reinsert_row(conn, "contact_lists", lst)
        if not new_id:
            conn.close()
            raise ValueError("Couldn't put this list back.")
        for cid in p.get("client_ids", []):
            if conn.execute("SELECT 1 FROM clients WHERE id = ?", (cid,)).fetchone():
                conn.execute("INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)", (new_id, cid))
        for ev in p.get("events", []):
            _reinsert_row(conn, "events", ev, {"list_id": new_id})
        result["list_id"] = new_id
    conn.execute("UPDATE trash SET restored_at = ? WHERE id = ?", (_now().isoformat(timespec="seconds"), trash_id))
    conn.commit()
    conn.close()
    on_data_changed("restored from recycle bin", f"{row['kind']}: {row['label']}")
    return result


# ---- Recover notes & call history from backups (build order #220) ----

def _snapshot_files():
    seen, files = set(), []
    for s in list_available_snapshots():
        key = (s["filename"], s["modified_at"])
        if key in seen or not Path(s["path"]).exists():
            continue
        seen.add(key)
        files.append(Path(s["path"]))
    return files


def _backup_table_rows(conn, table, cols):
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if not have:
        return []
    pick = [c for c in cols if c in have]
    if not pick:
        return []
    return [dict(zip(pick, r)) for r in conn.execute(f"SELECT {','.join(pick)} FROM {table}").fetchall()]


def scan_backups_for_recovery() -> dict:
    """Reads every backup file (read-only) and finds what the live CRM is
    missing: notes and call history belonging to people who ARE still in the
    CRM, and whole people (with history) who aren't. Matches people by phone
    number first, then by exact name. Notes Mario deleted on purpose (they're
    in the recycle bin) are not offered back."""
    live = get_conn()
    live_clients = _rows_of(live, "SELECT id, name, phone FROM clients")
    by_phone, by_name = {}, {}
    for c in live_clients:
        k = _normalize_phone_key(c["phone"])
        if k:
            by_phone.setdefault(k, []).append(c["id"])
        by_name.setdefault(_name_key(c["name"]), []).append(c["id"])
    from collections import Counter
    live_notes = Counter((r["client_id"], r["text"], r["created_at"]) for r in _rows_of(live, "SELECT client_id, text, created_at FROM notes"))
    live_calls = Counter((r["client_id"], r["called_at"], r.get("kind") or "call") for r in _rows_of(live, "SELECT client_id, called_at, kind FROM call_log"))
    live_list_names = {_name_key(r["name"]): r["id"] for r in _rows_of(live, "SELECT id, name FROM contact_lists")}
    trashed_notes = set()
    for t in _rows_of(live, "SELECT payload FROM trash WHERE kind = 'note'"):
        try:
            n = json.loads(t["payload"]).get("note", {})
            trashed_notes.add((_name_key(_client_name(n.get("client_id"))), n.get("text"), n.get("created_at")))
        except ValueError:
            pass
    deleted_before = {}
    for d in _rows_of(live, "SELECT name, phone_key, deleted_at FROM deleted_clients ORDER BY id"):
        if d["phone_key"]:
            deleted_before[("p", d["phone_key"])] = d["deleted_at"]
        deleted_before[("n", _name_key(d["name"]))] = d["deleted_at"]
    live.close()

    add_notes = {}   # live client id -> {(text, created_at): copies missing}
    add_calls = {}   # live client id -> {(called_at, kind): copies missing}
    people = {}      # key -> person dict
    scanned = 0
    for f in _snapshot_files():
        try:
            conn = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
        except sqlite3.Error:
            continue
        try:
            clients = _backup_table_rows(conn, "clients", ["id", "name", "phone", "address", "email", "contact_info",
                                                          "created_at", "frequency_label", "interval_days", "next_followup_date"])
            if not clients:
                continue
            notes = _backup_table_rows(conn, "notes", ["client_id", "text", "created_at"])
            calls = _backup_table_rows(conn, "call_log", ["client_id", "called_at", "kind"])
            members = _backup_table_rows(conn, "contact_list_members", ["list_id", "client_id"])
            lists = {r["id"]: r["name"] for r in _backup_table_rows(conn, "contact_lists", ["id", "name"])}
        except sqlite3.Error:
            continue
        finally:
            conn.close()
        scanned += 1
        notes_by, calls_by, lists_by = {}, {}, {}
        for n in notes:
            notes_by.setdefault(n["client_id"], []).append(n)
        for c in calls:
            calls_by.setdefault(c["client_id"], []).append(c)
        for m in members:
            if m["list_id"] in lists:
                lists_by.setdefault(m["client_id"], set()).add(lists[m["list_id"]])
        for bc in clients:
            pk = _normalize_phone_key(bc.get("phone"))
            nk = _name_key(bc.get("name"))
            live_ids = list(by_phone.get(pk, [])) if pk else []
            if not live_ids and len(by_name.get(nk, [])) == 1 and nk:
                live_ids = list(by_name[nk])
            if live_ids:
                target = live_ids[0]
                bn = Counter((n["text"], n["created_at"]) for n in notes_by.get(bc["id"], []))
                for (text, created), cnt in bn.items():
                    if (nk, text, created) in trashed_notes:
                        continue
                    need = cnt - live_notes.get((target, text, created), 0)
                    if need > 0:
                        d = add_notes.setdefault(target, {})
                        d[(text, created)] = max(d.get((text, created), 0), need)
                bc_calls = Counter((c["called_at"], c.get("kind") or "call") for c in calls_by.get(bc["id"], []))
                for (called_at, kind), cnt in bc_calls.items():
                    need = cnt - live_calls.get((target, called_at, kind), 0)
                    if need > 0:
                        d = add_calls.setdefault(target, {})
                        d[(called_at, kind)] = max(d.get((called_at, kind), 0), need)
            else:
                pkey = pk or ("name:" + nk)
                person = people.setdefault(pkey, {
                    "key": pkey, "name": bc.get("name"), "phone": bc.get("phone"), "address": bc.get("address"),
                    "email": bc.get("email"), "contact_info": bc.get("contact_info"),
                    "notes": {}, "calls": {}, "lists": set(),
                })
                for k, cnt in Counter((n["text"], n["created_at"]) for n in notes_by.get(bc["id"], [])).items():
                    person["notes"][k] = max(person["notes"].get(k, 0), cnt)
                for k, cnt in Counter((c["called_at"], c.get("kind") or "call") for c in calls_by.get(bc["id"], [])).items():
                    person["calls"][k] = max(person["calls"].get(k, 0), cnt)
                person["lists"] |= lists_by.get(bc["id"], set())

    names = {c["id"]: c["name"] for c in live_clients}
    affected = sorted(
        ({"client_id": cid, "name": names.get(cid, ""), "notes": sum(add_notes.get(cid, {}).values()), "calls": sum(add_calls.get(cid, {}).values())}
         for cid in set(add_notes) | set(add_calls)),
        key=lambda a: -(a["notes"] + a["calls"]),
    )
    people_list = []
    for p in people.values():
        nk = _name_key(p["name"])
        pk = _normalize_phone_key(p["phone"])
        when = deleted_before.get(("p", pk)) if pk else None
        when = when or deleted_before.get(("n", nk))
        on_live_list = any(_name_key(n) in live_list_names for n in p["lists"])
        people_list.append({
            "key": p["key"], "name": p["name"], "phone": p["phone"], "address": p["address"],
            "notes": sum(p["notes"].values()), "calls": sum(p["calls"].values()), "lists": sorted(p["lists"]),
            "deleted_at": when, "default_checked": bool(on_live_list and not when),
        })
    people_list.sort(key=lambda p: (not p["default_checked"], -(p["notes"] + p["calls"]), (p["name"] or "").lower()))
    return {
        "backups_scanned": scanned,
        "notes_missing": sum(sum(v.values()) for v in add_notes.values()),
        "calls_missing": sum(sum(v.values()) for v in add_calls.values()),
        "clients_affected": len(affected),
        "affected": affected[:60],
        "people": people_list,
        "_add_notes": add_notes, "_add_calls": add_calls, "_people": people,
        "_live_list_names": live_list_names,
    }


def public_scan(scan: dict) -> dict:
    return {k: v for k, v in scan.items() if not k.startswith("_")}


def apply_backup_recovery(people_keys) -> dict:
    """Puts back the missing notes/calls found by scan_backups_for_recovery()
    and the chosen missing people (with their history and list memberships).
    Takes a safety snapshot first; never changes or removes anything that's
    already in the CRM."""
    scan = scan_backups_for_recovery()
    backup_now("pre-recovery safety snapshot", push_drive=False)
    notes_added = calls_added = people_added = 0
    with _deferred_backup():
        conn = get_conn()
        for cid, items in scan["_add_notes"].items():
            for (text, created), cnt in sorted(items.items(), key=lambda x: x[0][1] or ""):
                for _ in range(cnt):
                    conn.execute("INSERT INTO notes (client_id, text, created_at) VALUES (?, ?, ?)", (cid, text, created))
                    notes_added += 1
        for cid, items in scan["_add_calls"].items():
            for (called_at, kind), cnt in sorted(items.items()):
                for _ in range(cnt):
                    conn.execute("INSERT INTO call_log (client_id, called_at, kind) VALUES (?, ?, ?)", (cid, called_at, kind))
                    calls_added += 1
        wanted = set(people_keys or [])
        for key, p in scan["_people"].items():
            if key not in wanted:
                continue
            cur = conn.execute(
                "INSERT INTO clients (name, phone, contact_info, address, email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (p["name"], p["phone"], p["contact_info"], p["address"], p["email"], _now().isoformat(timespec="seconds")),
            )
            nid = cur.lastrowid
            for (text, created), cnt in sorted(p["notes"].items(), key=lambda x: x[0][1] or ""):
                for _ in range(cnt):
                    conn.execute("INSERT INTO notes (client_id, text, created_at) VALUES (?, ?, ?)", (nid, text, created))
                    notes_added += 1
            for (called_at, kind), cnt in sorted(p["calls"].items()):
                for _ in range(cnt):
                    conn.execute("INSERT INTO call_log (client_id, called_at, kind) VALUES (?, ?, ?)", (nid, called_at, kind))
                    calls_added += 1
            for ln in p["lists"]:
                lid = scan["_live_list_names"].get(_name_key(ln))
                if lid:
                    conn.execute("INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)", (lid, nid))
            people_added += 1
        conn.commit()
        conn.close()
    on_data_changed("recovered from backups", f"{notes_added} notes, {calls_added} calls, {people_added} people")
    return {"ok": True, "notes_added": notes_added, "calls_added": calls_added, "people_added": people_added}


def restore_from_snapshot(snapshot_path: str) -> dict:
    """Restores the live database from a chosen backup file — self-service
    recovery, no console, no manual file copying (per the standing 'no
    console' rule). Only ever restores from a path list_available_snapshots()
    itself returned, never an arbitrary path. Takes a fresh safety snapshot
    of whatever's currently live FIRST, so restoring the wrong one is itself
    trivially recoverable (it just becomes one more entry in the list)."""
    known_paths = {s["path"] for s in list_available_snapshots()}
    if snapshot_path not in known_paths:
        raise ValueError("That's not a recognized backup file.")
    src = Path(snapshot_path)
    if not src.exists() or not src.is_file():
        raise ValueError("That backup file no longer exists.")
    # Read the chosen backup into memory BEFORE taking the safety snapshot —
    # if the chosen file IS urto_crm_latest.db, backup_now() below would
    # otherwise overwrite it with the current (possibly broken) live state
    # before we ever get a chance to copy from it.
    restore_bytes = src.read_bytes()
    backup_now("pre-restore safety snapshot", push_drive=False)
    DB_PATH.write_bytes(restore_bytes)
    on_data_changed("restored from backup")
    return {"ok": True, "restored_from": str(src)}

FREQUENCY_PRESETS = {
    "2_weeks": ("2 Weeks", 14),
    "3_weeks": ("3 Weeks", 21),
    "4_weeks": ("4 Weeks", 28),
    "2_months": ("2 Months", 60),
    "6_months": ("6 Months", 180),
}


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT,
            contact_info TEXT,
            address TEXT,
            created_at TEXT NOT NULL,
            frequency_label TEXT,
            interval_days INTEGER,
            next_followup_date TEXT,
            last_called_at TEXT
        )
    """)
    # Migration for a clients table from before last_called_at existed (see
    # build order #55) — same guarded-ALTER pattern as events.list_id above.
    clients_cols = {row["name"] for row in conn.execute("PRAGMA table_info(clients)").fetchall()}
    if "last_called_at" not in clients_cols:
        conn.execute("ALTER TABLE clients ADD COLUMN last_called_at TEXT")
    if "email" not in clients_cols:
        # Needed so a Virtual meeting (Google Meet/Teams) can auto-fill the
        # attendee address instead of Mario typing it in by hand every time
        # -- see build order #89.
        conn.execute("ALTER TABLE clients ADD COLUMN email TEXT")
    if "lat" not in clients_cols:
        # Map tab (build order #173) -- where this client's address actually
        # is. geo_address remembers WHICH address string was geocoded (or
        # tried and failed), so an address edited later is automatically
        # re-geocoded on the next map pass (geo_address != address), while an
        # unchanged one is never looked up twice. geo_status: 'ok' (found
        # automatically), 'failed' (geocoder found nothing in Mario's market
        # -- he can place it by hand), 'manual' (placed by hand on the map).
        conn.execute("ALTER TABLE clients ADD COLUMN lat REAL")
        conn.execute("ALTER TABLE clients ADD COLUMN lng REAL")
        conn.execute("ALTER TABLE clients ADD COLUMN geo_address TEXT")
        conn.execute("ALTER TABLE clients ADD COLUMN geo_status TEXT")
    if "lead_tier" not in clients_cols:
        # Lead Tiers (build order #234): 1 = active listing ... 5 = cold.
        # NULL means tier 5 (everyone not placed higher).
        conn.execute("ALTER TABLE clients ADD COLUMN lead_tier INTEGER")
        conn.execute("ALTER TABLE clients ADD COLUMN lead_tier_changed_at TEXT")
    if "property_info" not in clients_cols:
        # Property details (build order #250): property_info = the one-line
        # summary ("Single family · 4 bed / 3 bath · 1,900 sq ft · built
        # 1985"), property_facts = the full lookup as JSON (or why it wasn't
        # found), property_address = which address string was looked up, so an
        # edited address shows as needing a refresh.
        conn.execute("ALTER TABLE clients ADD COLUMN property_info TEXT")
        conn.execute("ALTER TABLE clients ADD COLUMN property_facts TEXT")
        conn.execute("ALTER TABLE clients ADD COLUMN property_address TEXT")
        conn.execute("ALTER TABLE clients ADD COLUMN property_checked_at TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lead_tier_moves (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL,
            client_name TEXT,
            from_tier INTEGER NOT NULL,
            to_tier INTEGER NOT NULL,
            moved_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS call_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
            called_at TEXT NOT NULL
        )
    """)
    # Migration for a call_log table from before "skip" entries existed (see
    # build order #130) -- every pre-existing row is a real logged call, so
    # the ADD COLUMN's own DEFAULT backfills them all as 'call' for free.
    call_log_cols = {row["name"] for row in conn.execute("PRAGMA table_info(call_log)").fetchall()}
    if "kind" not in call_log_cols:
        conn.execute("ALTER TABLE call_log ADD COLUMN kind TEXT NOT NULL DEFAULT 'call'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER REFERENCES clients(id) ON DELETE CASCADE,
            list_id INTEGER REFERENCES contact_lists(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            date TEXT NOT NULL,
            time TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        )
    """)
    # Migration for an events table from before list_id existed (a manual
    # calendar event linked to a whole Contact List, not just one client —
    # see build order #54) — ALTER TABLE ADD COLUMN would error on a DB that
    # already has it, so only run it if the column is actually missing.
    events_cols = {row["name"] for row in conn.execute("PRAGMA table_info(events)").fetchall()}
    if "list_id" not in events_cols:
        conn.execute("ALTER TABLE events ADD COLUMN list_id INTEGER REFERENCES contact_lists(id) ON DELETE CASCADE")
    if "address" not in events_cols:
        # A manual event's own meeting-location address -- deliberately
        # separate from a linked client's stored CRM address (clients.address),
        # since a real estate meeting is very often AT A PROPERTY (a listing,
        # a showing) rather than the client's own home/mailing address. See
        # build order #75 (the morning voice briefing) for why this exists.
        conn.execute("ALTER TABLE events ADD COLUMN address TEXT")
    if "meeting_type" not in events_cols:
        # 'physical' (default) or 'virtual' -- see build order #89. A
        # virtual event also gets meeting_provider ('google_meet'/'teams')
        # and meeting_link (the real join URL, filled in once the actual
        # Google Calendar/Outlook event is created via the provider API).
        conn.execute("ALTER TABLE events ADD COLUMN meeting_type TEXT NOT NULL DEFAULT 'physical'")
        conn.execute("ALTER TABLE events ADD COLUMN meeting_provider TEXT")
        conn.execute("ALTER TABLE events ADD COLUMN meeting_link TEXT")
    if "rolls" not in events_cols:
        # A follow-up call pinned to a client (see build order #242): if
        # Mario hasn't called them by the end of its day it moves to the
        # next weekday, again and again, until he does. original_date keeps
        # the day it was first due; done_at is stamped by the call that
        # clears it. Existing "Follow up with ..." events from the last two
        # weeks onward are switched on so ones already missed roll too.
        conn.execute("ALTER TABLE events ADD COLUMN rolls INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE events ADD COLUMN original_date TEXT")
        conn.execute("ALTER TABLE events ADD COLUMN done_at TEXT")
        conn.execute(
            """UPDATE events SET rolls = 1 WHERE client_id IS NOT NULL
               AND COALESCE(meeting_type, 'physical') != 'virtual'
               AND title LIKE 'Follow up%' AND date >= ?""",
            ((_today() - timedelta(days=14)).isoformat(),),
        )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS contact_lists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            frequency_label TEXT,
            interval_days INTEGER,
            next_call_date TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS contact_list_members (
            list_id INTEGER NOT NULL REFERENCES contact_lists(id) ON DELETE CASCADE,
            client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
            PRIMARY KEY (list_id, client_id)
        )
    """)
    # Map tab (build order #173): a Contact List can be a real place on the
    # map -- a community/building outline Mario traces by hand (boundary =
    # JSON list of [lat, lng] vertices) -- and optionally a commercial asset
    # (is_commercial/asset_class) whose lease units live in cre_units below.
    list_cols = {row["name"] for row in conn.execute("PRAGMA table_info(contact_lists)").fetchall()}
    if "boundary" not in list_cols:
        conn.execute("ALTER TABLE contact_lists ADD COLUMN boundary TEXT")
    if "description" not in list_cols:
        # A free-text description per Contact List (build order #202).
        conn.execute("ALTER TABLE contact_lists ADD COLUMN description TEXT NOT NULL DEFAULT ''")
    if "county" not in list_cols:
        # Which county's Property Appraiser the Dialer / client card
        # "Property Search" button opens for this list (build order #226).
        conn.execute("ALTER TABLE contact_lists ADD COLUMN county TEXT NOT NULL DEFAULT 'miami_dade'")
    if "is_commercial" not in list_cols:
        conn.execute("ALTER TABLE contact_lists ADD COLUMN is_commercial INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE contact_lists ADD COLUMN asset_class TEXT")
    if "is_community" not in list_cols:
        # A Contact List is only a community on the Map once Mario says so
        # (build order #268). Lists he already outlined or marked commercial
        # were communities on purpose, so they stay ones.
        conn.execute("ALTER TABLE contact_lists ADD COLUMN is_community INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE contact_lists SET is_community = 1 "
                     "WHERE (boundary IS NOT NULL AND boundary != '') OR is_commercial = 1")
    # One row per leasable space in a commercial asset (e.g. one unit of a
    # retail plaza). Whether it's available is DERIVED (no tenant, or the
    # lease has already ended) rather than stored, so a lease expiring
    # simply flips the unit to "available" on that day with nothing to
    # remember to update.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cre_units (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            list_id INTEGER NOT NULL REFERENCES contact_lists(id) ON DELETE CASCADE,
            unit_label TEXT NOT NULL,
            sqft INTEGER,
            tenant TEXT,
            lease_start TEXT,
            lease_end TEXT,
            current_rent_psf REAL,
            asking_rent_psf REAL,
            rent_type TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        )
    """)
    # Transactions-tab Chessboard (build order #175): a client "promoted" out
    # of the pawn pool into a piece (rook/knight/bishop, all equal weight),
    # advanced one square at a time as real things happen, becoming a queen
    # (under contract) on rank 7 and "captured" once closed. A client has at
    # most one piece on the board at a time; captured rows are kept as history.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chess_pieces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
            piece_type TEXT NOT NULL,
            original_type TEXT NOT NULL,
            file INTEGER NOT NULL,
            rank INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            promoted_at TEXT,
            captured_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lookup_stats (
            week_start TEXT NOT NULL,
            account TEXT NOT NULL DEFAULT 'Mario',
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (week_start, account)
        )
    """)
    # Mario: "switch forewarn accounts for the lookups this week counter...
    # toggle between Mario and Abel" (see build order #154) -- the ORIGINAL
    # table had a plain `week_start TEXT PRIMARY KEY`, since there was only
    # ever one implicit account. SQLite can't ALTER a table's PRIMARY KEY in
    # place, so this rebuilds the table when the old single-column-PK shape
    # is detected: every pre-existing row (all real lookups counted before
    # this feature existed) is carried forward tagged as 'Mario', the same
    # account that was always implicitly the only one -- never silently
    # dropped or reset to zero.
    lookup_stats_cols = {row["name"] for row in conn.execute("PRAGMA table_info(lookup_stats)").fetchall()}
    if "account" not in lookup_stats_cols:
        conn.execute("ALTER TABLE lookup_stats RENAME TO lookup_stats_old")
        conn.execute("""
            CREATE TABLE lookup_stats (
                week_start TEXT NOT NULL,
                account TEXT NOT NULL DEFAULT 'Mario',
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (week_start, account)
            )
        """)
        conn.execute("""
            INSERT INTO lookup_stats (week_start, account, count)
            SELECT week_start, 'Mario', count FROM lookup_stats_old
        """)
        conn.execute("DROP TABLE lookup_stats_old")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS document_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_type TEXT NOT NULL,
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            template_filename TEXT,
            template_original_name TEXT,
            created_at TEXT NOT NULL
        )
    """)
    doc_type_cols = {row["name"] for row in conn.execute("PRAGMA table_info(document_types)").fetchall()}
    if "is_offer_contract" not in doc_type_cols:
        # Marks which ONE document in a transaction type's checklist is the
        # actual offer/purchase contract (see build order #108) -- a flag
        # rather than a name match, since checklists are fully custom per
        # type and guessing by name risks attaching the wrong file to a
        # commission entry. Mario sets this once per type in Manage
        # Document Checklists; enforced to at most one per transaction_type
        # by set_document_type_contract_flag(), never by a DB constraint
        # (SQLite has no easy partial-unique-index story worth the
        # complexity here for a single admin-only toggle).
        conn.execute("ALTER TABLE document_types ADD COLUMN is_offer_contract INTEGER NOT NULL DEFAULT 0")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_type TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            archived INTEGER NOT NULL DEFAULT 0,
            folder TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL
        )
    """)
    # Migrations for a urto_crm.db from before these columns existed — ALTER
    # TABLE ADD COLUMN would error on a DB that already has them, so only run
    # it if the column is actually missing.
    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()}
    if "archived" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
    if "folder" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN folder TEXT NOT NULL DEFAULT 'active'")
        # Preserve anything already moved to the old single "Closings" folder
        # (the `archived` flag) under the new three-way `folder` column.
        conn.execute("UPDATE transactions SET folder = 'closings' WHERE archived = 1")
    if "sale_price" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN sale_price REAL")
    if "commission_rate" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN commission_rate REAL")
    if "represented_as" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN represented_as TEXT NOT NULL DEFAULT 'seller'")
    if "closing_date" not in existing_cols:
        # See build order #121 -- an optional real closing date that drives
        # two automatic behaviors: auto-moving the transaction to Closed
        # and a celebratory push notification, both at 8:30 PM Miami time on
        # the closing date itself (not the instant the date starts).
        conn.execute("ALTER TABLE transactions ADD COLUMN closing_date TEXT")
    if "closing_notified" not in existing_cols:
        # Persisted (not in-memory) so the once-ever celebratory push
        # survives a Render redeploy/restart without either re-firing or
        # being silently lost -- see build order #121.
        conn.execute("ALTER TABLE transactions ADD COLUMN closing_notified INTEGER NOT NULL DEFAULT 0")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transaction_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
            document_type_id INTEGER REFERENCES document_types(id) ON DELETE SET NULL,
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            signed_filename TEXT,
            signed_original_name TEXT,
            signed_at TEXT
        )
    """)
    txn_doc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(transaction_documents)").fetchall()}
    if "is_offer_contract" not in txn_doc_cols:
        # Snapshotted from document_types.is_offer_contract at
        # create_transaction() time -- same snapshot-not-live-join
        # principle as this table's `name` column, so a later change to
        # the type's checklist (including which document is flagged as
        # the contract) never retroactively changes an already-created
        # transaction.
        conn.execute("ALTER TABLE transaction_documents ADD COLUMN is_offer_contract INTEGER NOT NULL DEFAULT 0")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    # Web Push subscriptions -- only ever written/read by the hosted phone
    # app (hosted_app.py); the desktop app has no service worker and never
    # touches this table. Lives here anyway so it rides along with the same
    # single-file SQLite backup as everything else.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    # Running record of every change made anywhere in URTO, newest last --
    # written by on_data_changed() before the backup runs, so each entry is
    # already in URTO_Full_Data_Export.json by the time it reaches Google
    # Drive. Capped at ACTIVITY_LOG_KEEP rows.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS activity_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            action TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT ''
        )
    """)
    # "Last Skiptraced clients" (build order #182): every Owner Lookup result
    # row, kept until Mario saves it (to the CRM / a Contact List) or deletes
    # it -- so closing URTO mid-batch never throws away paid-for lookups.
    # Desktop pushes rows here from its per-job result CSVs (see app.py's
    # _skiptrace_sync_*); (batch_id, row_index) is unique so a re-push is a
    # no-op, and saved/deleted rows are kept as tombstones (state != 'pending')
    # so a re-push can never bring them back.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skiptrace_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            batch_name TEXT NOT NULL DEFAULT '',
            batch_started_at TEXT NOT NULL DEFAULT '',
            row_index INTEGER NOT NULL,
            owner TEXT NOT NULL DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT '',
            zip TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            input_owner_name TEXT NOT NULL DEFAULT '',
            state_flag TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            UNIQUE (batch_id, row_index)
        )
    """)
    if "property" not in {r["name"] for r in conn.execute("PRAGMA table_info(skiptrace_results)").fetchall()}:
        conn.execute("ALTER TABLE skiptrace_results ADD COLUMN property TEXT NOT NULL DEFAULT ''")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS text_presets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    # Message sequences (build order #194): an ordered list of follow-up
    # texts, plus a memory of which step each phone number has already been
    # sent, so "Send Next Text" on the Dialer never repeats message 1 to
    # someone who already got it. `steps` is a JSON list of template strings
    # ({first_name}/{address} tokens intact), edited as a whole; `steps_es`
    # is the Spanish version of the same messages, same length ("" = not
    # written yet). A person's place is shared by both languages.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS text_sequences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            steps TEXT NOT NULL DEFAULT '[]',
            steps_es TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS text_sequence_sends (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sequence_id INTEGER NOT NULL REFERENCES text_sequences(id) ON DELETE CASCADE,
            phone_key TEXT NOT NULL,
            client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL,
            name TEXT,
            step_index INTEGER NOT NULL,
            language TEXT NOT NULL DEFAULT 'en',
            sent_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_seq_sends_phone ON text_sequence_sends (sequence_id, phone_key)")
    # ShowingDay: a real GPS-optimized route/schedule for a day of showings
    # (see build order re: Mario's request), via OpenRouteService — see
    # ors_routing.py. One showing_days row per built route; its stops are
    # added by address (geocoded once, on add — see add_showing_stop) and
    # only get a real sort_order/eta once optimize_showing_day() actually
    # runs. Deliberately its own pair of tables, not folded into `events` —
    # a showing route is a same-day planning tool with real lat/lng and an
    # optimizer-assigned order, nothing like a calendar reminder.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS showing_days (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            lunch_enabled INTEGER NOT NULL DEFAULT 1,
            lunch_start_time TEXT NOT NULL DEFAULT '12:30',
            lunch_minutes INTEGER NOT NULL DEFAULT 30,
            lunch_eta TEXT,
            start_type TEXT,
            start_address TEXT,
            start_lat REAL,
            start_lng REAL,
            optimized_at TEXT,
            total_drive_minutes INTEGER,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS showing_stops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            showing_day_id INTEGER NOT NULL REFERENCES showing_days(id) ON DELETE CASCADE,
            client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL,
            address TEXT NOT NULL,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            visit_minutes INTEGER NOT NULL DEFAULT 30,
            notes TEXT,
            sort_order INTEGER,
            eta TEXT,
            created_at TEXT NOT NULL
        )
    """)
    # EOS & Rocks -- three fixed slots (30/60/90-day), each independently
    # editable (title/description/start date), with the "by" date always
    # computed from start + the slot's own fixed day count rather than
    # stored, so it's never possible for the two to silently drift apart.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS eos_rocks (
            rock_key TEXT PRIMARY KEY,
            days INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            start_date TEXT
        )
    """)
    for rock_key, days in (("rock_30", 30), ("rock_60", 60), ("rock_90", 90)):
        conn.execute(
            "INSERT OR IGNORE INTO eos_rocks (rock_key, days, title, description, start_date) VALUES (?, ?, '', '', NULL)",
            (rock_key, days),
        )
    # Waterfall to-do -- a strictly sequential checklist (see
    # set_waterfall_item_completed()): item N can only be checked off once
    # every item before it already is, and un-checking an earlier item
    # re-locks everything after it, so the "each step depends on the last"
    # premise can never be silently violated by completing out of order.
    # Whiteboard (see build order #243): things Mario has to remember,
    # written on a dry-erase board. x/y are the note's spot on the board
    # (0-1, top-left), rot a small fixed tilt so it looks hand-placed.
    # Erasing only sets erased_at -- nothing written is ever really lost,
    # and Undo just clears it again.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS whiteboard_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            color TEXT NOT NULL DEFAULT 'black',
            x REAL NOT NULL DEFAULT 0.05,
            y REAL NOT NULL DEFAULT 0.05,
            rot REAL NOT NULL DEFAULT 0,
            done_at TEXT,
            erased_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # Year goals (EOS tab, build order #266): a goal for a calendar year with
    # a target. metric says what counts toward it -- one of YEAR_GOAL_METRICS;
    # every metric but 'manual' is counted live from URTO's own data, and
    # progress is only used for 'manual' goals (Mario updates those himself).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS year_goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            metric TEXT NOT NULL DEFAULT 'manual',
            target REAL NOT NULL,
            progress REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS waterfall_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            completed_at TEXT,
            created_at TEXT NOT NULL
        )
    """)
    # Daily call goal (EOS tab + Dialer progress bar) -- one row per call
    # placed from the Dialer, for ANY entry (a CRM client or not), unlike
    # call_log which only exists per client. call_date is the Miami calendar
    # day, stored so day/week/month counts never depend on the server clock.
    # client_id is ON DELETE SET NULL: deleting a client must never take
    # calls Mario already made off his count.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dialer_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            called_at TEXT NOT NULL,
            call_date TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dialer_calls_date ON dialer_calls(call_date)")
    # One tap after each call: no_answer / voicemail / talked / appointment /
    # bad_number (see DIALER_OUTCOMES). NULL = not marked yet.
    dialer_cols = {row["name"] for row in conn.execute("PRAGMA table_info(dialer_calls)").fetchall()}
    if "outcome" not in dialer_cols:
        conn.execute("ALTER TABLE dialer_calls ADD COLUMN outcome TEXT")
    # Weekly scorecard snapshots, saved Friday night. Almost every number is
    # recomputed live from the data; the snapshot keeps the one that can't
    # be (how many follow-ups were overdue when the week ended).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS weekly_scorecards (
            week_start TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            saved_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS no_work_days (
            day TEXT PRIMARY KEY,
            label TEXT NOT NULL DEFAULT 'No work',
            created_at TEXT NOT NULL
        )
    """)
    # 'off' = a full day off, 'half' = a half day (half the call goal).
    if "kind" not in [r[1] for r in conn.execute("PRAGMA table_info(no_work_days)").fetchall()]:
        conn.execute("ALTER TABLE no_work_days ADD COLUMN kind TEXT NOT NULL DEFAULT 'off'")
    # A half day must carry proof (a photo / PDF / any file) of what Mario was doing.
    _nwd_cols = [r[1] for r in conn.execute("PRAGMA table_info(no_work_days)").fetchall()]
    if "proof_filename" not in _nwd_cols:
        conn.execute("ALTER TABLE no_work_days ADD COLUMN proof_filename TEXT")
        conn.execute("ALTER TABLE no_work_days ADD COLUMN proof_original_name TEXT")
    # A written description can stand in for (or sit beside) the proof file.
    if "note" not in _nwd_cols:
        conn.execute("ALTER TABLE no_work_days ADD COLUMN note TEXT")
    # One row per client Mario deletes, so re-adding the same person later
    # can ask "you've deleted this contact before — are you sure?".
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deleted_clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER,
            name TEXT,
            phone TEXT,
            phone_key TEXT,
            address TEXT,
            email TEXT,
            deleted_at TEXT NOT NULL
        )
    """)
    # Recycle bin (build order #220): everything Mario deletes lands here with
    # its full history first, so a delete can always be undone.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trash (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            label TEXT,
            payload TEXT NOT NULL,
            deleted_at TEXT NOT NULL,
            restored_at TEXT
        )
    """)
    # One-time: copy the calls already logged for CRM clients into it, so the
    # week/month/year counters start with real history instead of zero.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'dialer_calls_backfilled'").fetchone():
        conn.execute("""
            INSERT INTO dialer_calls (called_at, call_date, name, phone, client_id)
            SELECT cl.called_at, substr(cl.called_at, 1, 10), COALESCE(c.name, ''), COALESCE(c.phone, ''), cl.client_id
            FROM call_log cl LEFT JOIN clients c ON c.id = cl.client_id
            WHERE cl.kind = 'call' ORDER BY cl.called_at, cl.id
        """)
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('dialer_calls_backfilled', '1')")
    # One-time repair (build order #215): calls placed from the Dialer before
    # the person was a CRM client were never attached to them, so "Last
    # called" said Never. Link every such call to the client with that phone.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'orphan_calls_linked_v1'").fetchone():
        _link_orphan_calls(conn)
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('orphan_calls_linked_v1', '1')")
    # Chessboard direction flip (build order #202): pieces now move DOWN the
    # board and become a Queen on rank 1 (it used to be rank 7). Pieces keep
    # the square they're shown on; only a Queen still sitting on rank 7 moves
    # down to rank 1, where Queens live now. Runs once.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'chess_moves_down'").fetchone():
        conn.execute("UPDATE chess_pieces SET rank = 1 WHERE piece_type = 'queen' AND rank = 7")
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('chess_moves_down', '1')")
    # Commission Tracker -- transaction_id is ON DELETE SET NULL (not
    # CASCADE): a commission already earned and recorded must never
    # disappear just because the transaction record itself is later
    # deleted -- it's Mario's real income history, independent of whether
    # the underlying transaction row still exists. split_pct is captured
    # PER ENTRY (not read live from the current default setting) so a
    # historic entry's numbers never silently change if Mario's default
    # split changes later at a new brokerage.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS commission_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            amount REAL NOT NULL DEFAULT 0,
            split_pct REAL NOT NULL DEFAULT 80,
            brokerage TEXT NOT NULL DEFAULT '',
            closed_date TEXT NOT NULL,
            file_filename TEXT,
            file_original_name TEXT,
            created_at TEXT NOT NULL
        )
    """)
    # Optional deal-detail fields, added after this table was already live
    # with Mario's real data -- guarded ALTER TABLE, same pattern as every
    # other post-launch schema addition in this file. All three are
    # deliberately nullable/blank-default: a commission entry added without
    # them must never display an empty "Seller: " line, just omit it
    # entirely (see _commission_entry_display fields below).
    commission_cols = {row["name"] for row in conn.execute("PRAGMA table_info(commission_entries)").fetchall()}
    if "seller_names" not in commission_cols:
        conn.execute("ALTER TABLE commission_entries ADD COLUMN seller_names TEXT")
    if "buyers_agent" not in commission_cols:
        conn.execute("ALTER TABLE commission_entries ADD COLUMN buyers_agent TEXT")
    if "co_listing_agent" not in commission_cols:
        conn.execute("ALTER TABLE commission_entries ADD COLUMN co_listing_agent TEXT")
    if "deal_type" not in commission_cols:
        conn.execute("ALTER TABLE commission_entries ADD COLUMN deal_type TEXT NOT NULL DEFAULT 'sale'")
    if "represented_as" not in commission_cols:
        conn.execute("ALTER TABLE commission_entries ADD COLUMN represented_as TEXT NOT NULL DEFAULT 'seller'")
    if "sale_price" not in commission_cols:
        # `amount` has always meant the take-home COMMISSION dollar figure
        # (see update_transaction()'s auto-create math: amount = sale_price
        # * rate% * split%) -- this column is the genuinely separate
        # closing sale/rent price Mario also wants tracked and shown
        # alongside it. Nullable: existing entries predate this field and
        # must render without a broken "Sold for" sub-line, not a fake $0.
        conn.execute("ALTER TABLE commission_entries ADD COLUMN sale_price REAL")
    # Map tab closed-deal pins (build order #174): a closed transaction or a
    # backfilled commission entry is placed on the map from its title (which
    # is the property address throughout this app) -- same geo columns and
    # same "geo_address != address means look it up" rule as clients.
    for table in ("transactions", "commission_entries"):
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "lat" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN lat REAL")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN lng REAL")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN geo_address TEXT")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN geo_status TEXT")
    # The city + zip the geocoder matched (build order #196), so a bare-street
    # address like "18001 SW 148TH AVE RD" can still be sent to Zillow as a
    # full address. NULL = not looked up yet; "" = looked up, provider gave none.
    for table in ("clients", "transactions", "commission_entries"):
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "geo_zip" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN geo_city TEXT")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN geo_zip TEXT")
    # One-time (build order #221): addresses that "failed" under the old
    # Miami-Dade-County anchoring (Keys deals like Marathon / Key Largo, and
    # anything with a unit number) get looked up again with the fixed lookup.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'geo_failed_retry_v2'").fetchone():
        for table in ("clients", "transactions", "commission_entries"):
            conn.execute(f"UPDATE {table} SET geo_address = NULL WHERE geo_status = 'failed'")
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('geo_failed_retry_v2', '1')")
    # One-time (build order #230): a Keys address that was pinned outside the
    # Keys (a geocoder matched a same-named street on the mainland) is looked up again.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'geo_keys_recheck_v1'").fetchone():
        try:
            import map_geo as _mg
            for table, col in (("clients", "address"), ("transactions", "title"), ("commission_entries", "title")):
                for r in conn.execute(f"SELECT id, {col} AS a, lat, lng FROM {table} "
                                      "WHERE geo_status = 'ok' AND lat IS NOT NULL").fetchall():
                    if _mg.names_keys_town(_mg.anchor_to_market(r["a"] or "")) and not _mg.in_keys(r["lat"], r["lng"]):
                        conn.execute(f"UPDATE {table} SET geo_address = NULL WHERE id = ?", (r["id"],))
        except Exception:
            pass
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('geo_keys_recheck_v1', '1')")
    # One-time (build order #232): a pin that is nowhere near where its street
    # numbers put it (a street-only geocoder match) is looked up again.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'geo_grid_recheck_v1'").fetchone():
        try:
            import map_geo as _mg
            for table, col in (("clients", "address"), ("transactions", "title"), ("commission_entries", "title")):
                for r in conn.execute(f"SELECT id, {col} AS a, lat, lng FROM {table} "
                                      "WHERE geo_status = 'ok' AND lat IS NOT NULL").fetchall():
                    if not _mg.grid_plausible(_mg.anchor_to_market(r["a"] or ""), r["lat"], r["lng"]):
                        conn.execute(f"UPDATE {table} SET geo_address = NULL WHERE id = ?", (r["id"],))
        except Exception:
            pass
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('geo_grid_recheck_v1', '1')")
    # Where each pin came from (build order #262): 'county' = the county's own
    # parcel records, 'manual' = placed by hand, anything else = a free
    # geocoder. NULL = placed before this existed; those are re-checked
    # against the county records in the background (geocode_pending()).
    for table in ("clients", "transactions", "commission_entries"):
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "geo_source" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN geo_source TEXT")
            conn.execute(f"UPDATE {table} SET geo_source = 'manual' WHERE geo_status = 'manual'")
    # One-time (build order #262): every address the free geocoders couldn't
    # find is looked up again, county records first.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'geo_failed_retry_v3'").fetchone():
        for table in ("clients", "transactions", "commission_entries"):
            conn.execute(f"UPDATE {table} SET geo_address = NULL WHERE geo_status = 'failed'")
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('geo_failed_retry_v3', '1')")
    # One-time (build order #268): county answers no longer have to pass the
    # Miami street-grid check (Homestead has its own grid, so every Homestead
    # address was being thrown out), and notes typed after an address are
    # ignored -- every address that failed is looked up again.
    if not conn.execute("SELECT 1 FROM app_settings WHERE key = 'geo_failed_retry_v4'").fetchone():
        for table in ("clients", "transactions", "commission_entries"):
            conn.execute(f"UPDATE {table} SET geo_address = NULL WHERE geo_status = 'failed'")
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('geo_failed_retry_v4', '1')")
    conn.commit()
    _seed_document_types(conn)
    conn.close()


# Only the documents Mario named explicitly (Listing Agreement, Compensation
# Agreement, Escrow Letter) are seeded — everything else is left for him to
# add himself via the checklist manager, rather than guessing at his actual
# required paperwork for the other transaction types. Gated by a one-time
# app_settings marker (not "is the table empty"), so deliberately deleting
# every row down to zero doesn't cause them to reappear on the next restart.
DEFAULT_DOCUMENT_TYPES = {
    "listing": ["Listing Agreement", "Compensation Agreement", "Escrow Letter"],
}
_SEED_MARKER_KEY = "document_types_seeded"


def _seed_document_types(conn):
    already = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", (_SEED_MARKER_KEY,)
    ).fetchone()
    if already:
        return
    now = _now().isoformat(timespec="seconds")
    for txn_type, names in DEFAULT_DOCUMENT_TYPES.items():
        for i, name in enumerate(names):
            conn.execute(
                "INSERT INTO document_types (transaction_type, name, sort_order, created_at) VALUES (?, ?, ?, ?)",
                (txn_type, name, i, now),
            )
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?)", (_SEED_MARKER_KEY, "1"))
    conn.commit()


def _monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())  # date.weekday(): Monday == 0


# Mario: "I can toggle between 'Mario' and 'Abel' (a second account that
# will count its own lookups this week)" — see build order #154. A fixed
# pair, the same pattern as this file's other small fixed lists (the four
# TRANSACTION_TYPES, the three EOS rocks) rather than an open-ended "add an
# account" UI, since Mario asked for exactly these two names, not a general
# multi-account feature.
LOOKUP_ACCOUNTS = ["Mario", "Abel"]
_LOOKUP_ACCOUNT_SETTING_KEY = "active_lookup_account"


def get_active_lookup_account() -> str:
    return _get_setting(_LOOKUP_ACCOUNT_SETTING_KEY) or LOOKUP_ACCOUNTS[0]


def set_active_lookup_account(account: str):
    if account not in LOOKUP_ACCOUNTS:
        raise ValueError(f"Unknown lookup account '{account}' — must be one of {LOOKUP_ACCOUNTS}")
    _set_setting(_LOOKUP_ACCOUNT_SETTING_KEY, account)


def get_weekly_lookup_count(account: str = None) -> dict:
    """Current Monday-to-Sunday week's lookup count for one account (the
    currently active one, if not given). Keyed by that Monday's date, so
    the count "resets" naturally when the week rolls over — no explicit
    reset needed, a new week just hasn't got a row yet."""
    account = account or get_active_lookup_account()
    week_start = _monday_of(_today())
    week_end = week_start + timedelta(days=6)
    conn = get_conn()
    row = conn.execute(
        "SELECT count FROM lookup_stats WHERE week_start = ? AND account = ?",
        (week_start.isoformat(), account),
    ).fetchone()
    conn.close()
    return {
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "count": row["count"] if row else 0,
        "account": account,
    }


def increment_weekly_lookup_count(n: int = 1, account: str = None):
    """Called once per actual FOREWARN search attempt (not for rows that
    were skipped before ever reaching FOREWARN) — see lookup_engine.py.
    Charged against the currently active account (whichever Mario has the
    toggle set to) unless a specific one is passed."""
    account = account or get_active_lookup_account()
    week_start = _monday_of(_today()).isoformat()
    conn = get_conn()
    conn.execute(
        """INSERT INTO lookup_stats (week_start, account, count) VALUES (?, ?, ?)
           ON CONFLICT(week_start, account) DO UPDATE SET count = count + excluded.count""",
        (week_start, account, n),
    )
    conn.commit()
    conn.close()
    on_data_changed("lookup counted")


def resolve_interval_days(frequency_key: str, custom_amount, custom_unit) -> tuple:
    """Returns (frequency_label, interval_days) or (None, None) for no follow-up."""
    if frequency_key == "none" or not frequency_key:
        return None, None
    if frequency_key in FREQUENCY_PRESETS:
        return FREQUENCY_PRESETS[frequency_key]
    if frequency_key == "custom":
        amount = int(custom_amount)
        unit = custom_unit or "days"
        days_per_unit = {"days": 1, "weeks": 7, "months": 30}.get(unit, 1)
        interval_days = amount * days_per_unit
        label = f"Every {amount} {unit}"
        return label, interval_days
    return None, None


class DuplicatePhoneError(Exception):
    """Raised when a client save would give two CRM clients the same phone
    number. A person can belong to multiple Contact Lists, but two separate
    CRM clients sharing one phone number is almost always the same person
    getting added twice — see Mario's explicit request."""
    def __init__(self, existing_client_name, existing_client_id=None):
        self.existing_client_name = existing_client_name
        self.existing_client_id = existing_client_id
        super().__init__(f"This phone number is already in your CRM, under {existing_client_name}.")


def _normalize_phone_key(phone: str) -> str:
    """Digits-only, US-country-code-stripped, so '(305) 555-1212',
    '305-555-1212', and '+13055551212' all compare equal. Returns '' for no
    phone at all — an empty phone never counts as a duplicate."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def find_client_by_phone(phone: str, exclude_id=None):
    """Returns the existing client dict whose phone matches (ignoring
    formatting), or None. Used both for duplicate-prevention on save and for
    merging a dial list into a Contact List without creating duplicate
    clients."""
    key = _normalize_phone_key(phone)
    if not key:
        return None
    conn = get_conn()
    rows = conn.execute("SELECT * FROM clients").fetchall()
    conn.close()
    for r in rows:
        if exclude_id is not None and r["id"] == exclude_id:
            continue
        if _normalize_phone_key(r["phone"]) == key:
            return client_to_dict(r)
    return None


def client_to_dict(row) -> dict:
    d = dict(row)
    today = _today()
    if d.get("next_followup_date"):
        due = date.fromisoformat(d["next_followup_date"])
        d["followup_status"] = "overdue" if due < today else ("due_today" if due == today else "upcoming")
    else:
        d["followup_status"] = None
    return d


def _repair_stale_followup_schedule(conn, d: dict) -> bool:
    """Self-heals a client's schedule against a real bug that shipped before
    build order #130's fix: log_call() used to only advance
    next_followup_date when the client was ALREADY overdue/due-today at the
    moment of the call, so a call placed EARLY (before the scheduled date)
    left the stale due date completely untouched -- exactly what happened to
    "Luis Gilgorri" (called Sep 17, schedule anchor still sitting on Sep 21
    from an Aug 10 Outlook import, so it kept showing "overdue" days after
    he'd genuinely just been called). The code fix alone only prevents this
    for FUTURE calls -- it can't retroactively fix a schedule a call from
    before the fix already left stuck, so this recomputes it the same way
    the FIXED log_call() would have at the time, using the call's own real
    date as the anchor (never today's date) -- a client genuinely never
    called since is completely untouched, and an already-correct schedule is
    a pure no-op every time after the first correction. Same self-healing-
    on-read pattern already established for get_transaction()'s document-
    checklist backfill (build order #119) -- only ever moves the due date
    FORWARD, never invents or backdates anything."""
    if not d["interval_days"] or not d["next_followup_date"] or not d["last_called_at"]:
        return False
    try:
        last_call_date = date.fromisoformat(d["last_called_at"][:10])
    except ValueError:
        return False
    candidate = last_call_date + timedelta(days=d["interval_days"])
    current_due = date.fromisoformat(d["next_followup_date"])
    if candidate <= current_due:
        return False
    conn.execute("UPDATE clients SET next_followup_date = ? WHERE id = ?", (candidate.isoformat(), d["id"]))
    d["next_followup_date"] = candidate.isoformat()
    return True


def _link_orphan_calls(conn, only_client=None) -> int:
    """Attaches Dialer calls that were logged with no client (the number was
    called before that person was in the CRM, or the Dialer hadn't matched
    them yet) to the CRM client with the same phone number: they get a
    call_log entry and the client's last_called_at moves forward if the call
    is newer. Without this, "Last called" said Never for someone Mario had
    definitely called (build order #215). Never removes or backdates
    anything. `only_client` limits it to one client id (used on save); None
    sweeps every client (used once at startup). Returns calls linked."""
    orphans = conn.execute(
        "SELECT id, called_at, phone FROM dialer_calls WHERE client_id IS NULL AND phone != ''").fetchall()
    if not orphans:
        return 0
    by_key = {}
    for r in orphans:
        k = _normalize_phone_key(r["phone"])
        if k:
            by_key.setdefault(k, []).append(r)
    if not by_key:
        return 0
    q = "SELECT id, phone, last_called_at FROM clients WHERE phone IS NOT NULL AND phone != ''"
    args = ()
    if only_client is not None:
        q += " AND id = ?"
        args = (only_client,)
    linked = 0
    for c in conn.execute(q, args).fetchall():
        calls = by_key.get(_normalize_phone_key(c["phone"]))
        if not calls:
            continue
        newest = c["last_called_at"] or ""
        for r in calls:
            conn.execute("UPDATE dialer_calls SET client_id = ? WHERE id = ?", (c["id"], r["id"]))
            if not conn.execute("SELECT 1 FROM call_log WHERE client_id = ? AND called_at = ?",
                                (c["id"], r["called_at"])).fetchone():
                conn.execute("INSERT INTO call_log (client_id, called_at, kind) VALUES (?, ?, 'call')",
                             (c["id"], r["called_at"]))
            if r["called_at"] > newest:
                newest = r["called_at"]
            linked += 1
        if newest and newest != (c["last_called_at"] or ""):
            conn.execute("UPDATE clients SET last_called_at = ? WHERE id = ?", (newest, c["id"]))
        by_key.pop(_normalize_phone_key(c["phone"]), None)
    return linked


def create_client(name, phone, contact_info, address, frequency_key, custom_amount, custom_unit, list_ids=None, start_date=None, email=None,
                  property_info=None) -> dict:
    dup = find_client_by_phone(phone)
    if dup:
        raise DuplicatePhoneError(dup["name"], dup["id"])
    label, interval_days = resolve_interval_days(frequency_key, custom_amount, custom_unit)
    created_at = _today().isoformat()
    next_followup_date = None
    if interval_days:
        # start_date lets a caller anchor the schedule to an explicit date
        # (e.g. "follow up every 4 weeks starting next Monday" from the
        # voice-add-client feature) instead of the default today+interval.
        next_followup_date = start_date if start_date else (_today() + timedelta(days=interval_days)).isoformat()

    conn = get_conn()
    cur = conn.execute(
        """INSERT INTO clients
           (name, phone, contact_info, address, created_at, frequency_label, interval_days, next_followup_date, email)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (name, phone, contact_info, address, created_at, label, interval_days, next_followup_date, email or None),
    )
    client_id = cur.lastrowid
    if (property_info or "").strip():
        # e.g. saved straight from a Skip Trace result that already says what the property is
        conn.execute(
            "UPDATE clients SET property_info = ?, property_facts = ?, property_address = ?, property_checked_at = ? WHERE id = ?",
            (property_info.strip(), json.dumps({"found": True, "summary": property_info.strip(), "source": "Skip Trace"}),
             address or "", _now().isoformat(timespec="seconds"), client_id))
    if list_ids is not None:
        for list_id in list_ids:
            conn.execute(
                "INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)",
                (list_id, client_id),
            )
    _link_orphan_calls(conn, client_id)
    conn.commit()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("client added", row["name"] if row else "")
    return client_to_dict(row)


def _attach_list_followups(conn, clients: list):
    """A client on a Contact List with a recurring schedule has no
    individual `frequency_label` of their own — their call schedule lives
    on the shared list instead (see complete_list_round()). Attaches
    `list_followups` (name + next_call_date per list) to each client dict
    so the UI can show "next <list> Follow Up on <date>" instead of "No
    automatic follow-up" for a list member."""
    if not clients:
        return
    rows = conn.execute("""
        SELECT contact_list_members.client_id, contact_lists.name, contact_lists.next_call_date
        FROM contact_list_members
        JOIN contact_lists ON contact_lists.id = contact_list_members.list_id
        WHERE contact_lists.interval_days IS NOT NULL AND contact_lists.next_call_date IS NOT NULL
    """).fetchall()
    by_client = {}
    for r in rows:
        by_client.setdefault(r["client_id"], []).append({"name": r["name"], "next_call_date": r["next_call_date"]})
    for c in clients:
        c["list_followups"] = by_client.get(c["id"], [])
    # Which county's Property Appraiser applies to each client: any list they
    # are on that isn't Miami-Dade wins (a Keys building list), else Miami-Dade.
    county_rows = conn.execute("""
        SELECT contact_list_members.client_id, contact_lists.county
        FROM contact_list_members
        JOIN contact_lists ON contact_lists.id = contact_list_members.list_id
    """).fetchall()
    county_by_client = {}
    for r in county_rows:
        k = _clean_county(r["county"])
        if k != "miami_dade" or r["client_id"] not in county_by_client:
            county_by_client[r["client_id"]] = k
    for c in clients:
        c["county"] = county_by_client.get(c["id"], "miami_dade")


def list_clients() -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM clients ORDER BY name COLLATE NOCASE").fetchall()
    dicts = [dict(r) for r in rows]
    # A plain generator passed to any() short-circuits on the first True and
    # would silently skip repairing every client after the first stale one --
    # each call here is a real DB write with a side effect, so every row must
    # actually run, hence the list comprehension instead of a lazy generator.
    repaired = any([_repair_stale_followup_schedule(conn, d) for d in dicts])
    conn.commit()
    clients = [client_to_dict(d) for d in dicts]
    _attach_list_followups(conn, clients)
    counts = _note_counts(conn)
    for c in clients:
        c["note_count"] = counts.get(c["id"], 0)
    conn.close()
    if repaired:
        on_data_changed("follow-up schedule self-healed")
    return clients


def _note_counts(conn) -> dict:
    """How many notes each client has (client id -> count), for sorting the
    Dialer and Lead Tiers by notes (build order #267)."""
    return {r[0]: r[1] for r in conn.execute(
        "SELECT client_id, COUNT(*) FROM notes GROUP BY client_id").fetchall()}


def get_client(client_id) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        conn.close()
        return None
    d = dict(row)
    repaired = _repair_stale_followup_schedule(conn, d)
    conn.commit()
    client = client_to_dict(d)
    _attach_list_followups(conn, [client])
    client["note_count"] = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE client_id = ?", (client_id,)).fetchone()[0]
    conn.close()
    if repaired:
        on_data_changed("follow-up schedule self-healed")
    return client


def update_client(client_id, name, phone, contact_info, address, frequency_key, custom_amount, custom_unit, list_ids=None, email=None) -> dict:
    dup = find_client_by_phone(phone, exclude_id=client_id)
    if dup:
        raise DuplicatePhoneError(dup["name"], dup["id"])
    label, interval_days = resolve_interval_days(frequency_key, custom_amount, custom_unit)

    conn = get_conn()
    existing = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not existing:
        conn.close()
        return None

    # Only reset the schedule anchor if the frequency actually changed.
    if existing["interval_days"] == interval_days and existing["frequency_label"] == label:
        next_followup_date = existing["next_followup_date"]
    elif interval_days:
        next_followup_date = (_today() + timedelta(days=interval_days)).isoformat()
    else:
        next_followup_date = None

    conn.execute(
        """UPDATE clients SET name=?, phone=?, contact_info=?, address=?,
           frequency_label=?, interval_days=?, next_followup_date=?, email=? WHERE id=?""",
        (name, phone, contact_info, address, label, interval_days, next_followup_date, email or None, client_id),
    )
    if list_ids is not None:
        conn.execute("DELETE FROM contact_list_members WHERE client_id = ?", (client_id,))
        for list_id in list_ids:
            conn.execute(
                "INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)",
                (list_id, client_id),
            )
    _link_orphan_calls(conn, client_id)
    conn.commit()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("client updated", row["name"] if row else "")
    return client_to_dict(row)


def _rows_of(conn, sql, args=()):
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    except sqlite3.Error:
        return []


def _trash_put(conn, kind, label, payload):
    conn.execute(
        "INSERT INTO trash (kind, label, payload, deleted_at) VALUES (?, ?, ?, ?)",
        (kind, label or "", json.dumps(payload), _now().isoformat(timespec="seconds")),
    )


def _client_bundle(conn, client_id):
    """Everything that disappears (or gets unlinked) when a client is
    deleted, so it can be put back exactly: the client, notes, call
    history, list memberships, calendar events, chessboard pieces, and the
    ids of Dialer calls / text sends that only get unlinked."""
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not client:
        return None
    return {
        "client": dict(client),
        "notes": _rows_of(conn, "SELECT * FROM notes WHERE client_id = ?", (client_id,)),
        "call_log": _rows_of(conn, "SELECT * FROM call_log WHERE client_id = ?", (client_id,)),
        "list_ids": [r["list_id"] for r in _rows_of(conn, "SELECT list_id FROM contact_list_members WHERE client_id = ?", (client_id,))],
        "events": _rows_of(conn, "SELECT * FROM events WHERE client_id = ?", (client_id,)),
        "chess_pieces": _rows_of(conn, "SELECT * FROM chess_pieces WHERE client_id = ?", (client_id,)),
        "dialer_call_ids": [r["id"] for r in _rows_of(conn, "SELECT id FROM dialer_calls WHERE client_id = ?", (client_id,))],
        "send_ids": [r["id"] for r in _rows_of(conn, "SELECT id FROM text_sequence_sends WHERE client_id = ?", (client_id,))],
    }


def _reinsert_row(conn, table, row, force_cols=None):
    """Inserts a saved row back into `table`, keeping its id when that id is
    free (otherwise letting SQLite pick one) and ignoring columns the table
    no longer has. Returns the new row id, or None if it couldn't be put back."""
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    data = {k: v for k, v in row.items() if k in cols}
    data.update(force_cols or {})
    if "id" in data and conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (data["id"],)).fetchone():
        del data["id"]
    if not data:
        return None
    try:
        cur = conn.execute(
            f"INSERT INTO {table} ({','.join(data)}) VALUES ({','.join('?' * len(data))})",
            list(data.values()),
        )
        return cur.lastrowid
    except sqlite3.Error:
        return None


def delete_client(client_id):
    conn = get_conn()
    gone = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if gone:
        bundle = _client_bundle(conn, client_id)
        if bundle:
            _trash_put(conn, "client", gone["name"], bundle)
        conn.execute(
            """INSERT INTO deleted_clients (client_id, name, phone, phone_key, address, email, deleted_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (client_id, gone["name"], gone["phone"], _normalize_phone_key(gone["phone"]),
             gone["address"], gone["email"], _now().isoformat(timespec="seconds")),
        )
    conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))
    conn.commit()
    conn.close()
    # Refresh the OneDrive mirror right away so the deleted contact is gone
    # from the backup too, not just the local DB.
    on_data_changed("client deleted", gone["name"] if gone else f"client #{client_id}")


def _name_key(name) -> str:
    return " ".join((name or "").lower().split())


def find_deleted_client_matches(people) -> list:
    """For each {name, phone} in `people`, the most recent deleted client
    with the same phone number (ignoring formatting) or the same full name
    (2+ words, case-insensitive). Returns [{index, name, phone, address,
    deleted_at, matched_on}] for the ones that match; a person who's back
    in the CRM right now is skipped (the duplicate-phone check covers that).
    merge_clients() never records here — merging isn't a delete."""
    conn = get_conn()
    gone = conn.execute("SELECT * FROM deleted_clients ORDER BY deleted_at DESC, id DESC").fetchall()
    live_keys = {_normalize_phone_key(r["phone"]) for r in conn.execute("SELECT phone FROM clients").fetchall()}
    conn.close()
    by_phone, by_name = {}, {}
    for g in gone:
        if g["phone_key"] and g["phone_key"] not in live_keys:
            by_phone.setdefault(g["phone_key"], g)
        nk = _name_key(g["name"])
        if len(nk.split()) >= 2:
            by_name.setdefault(nk, g)
    out = []
    for i, p in enumerate(people or []):
        p = p or {}
        key = _normalize_phone_key(p.get("phone"))
        hit, how = (by_phone.get(key), "phone") if key else (None, None)
        if not hit:
            nk = _name_key(p.get("name"))
            if len(nk.split()) >= 2 and nk in by_name:
                hit, how = by_name[nk], "name"
        if hit:
            out.append({
                "index": i, "name": hit["name"], "phone": hit["phone"], "address": hit["address"],
                "deleted_at": hit["deleted_at"], "matched_on": how,
            })
    return out


def list_deleted_clients(limit=5000) -> list:
    """Every deleted client, newest deletion first, one row per phone number
    (the most recent deletion wins) — for the Dialer's quick caller lookup
    (build order #200), so a callback from someone Mario deleted still says
    who it is. `back_in_crm` is true when that number belongs to a current
    client again (the live client is shown instead in that case)."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM deleted_clients ORDER BY deleted_at DESC, id DESC LIMIT ?", (int(limit),)
    ).fetchall()
    live_keys = {_normalize_phone_key(r["phone"]) for r in conn.execute("SELECT phone FROM clients").fetchall()}
    conn.close()
    out, seen = [], set()
    for r in rows:
        key = r["phone_key"] or ""
        dedup = key or ("name:" + _name_key(r["name"]))
        if dedup in seen:
            continue
        seen.add(dedup)
        out.append({
            "client_id": r["client_id"], "name": r["name"], "phone": r["phone"],
            "address": r["address"], "email": r["email"], "deleted_at": r["deleted_at"],
            "back_in_crm": bool(key) and key in live_keys,
        })
    return out


def find_duplicate_clients() -> list:
    """Groups clients that share the exact same name (case/whitespace-
    insensitive) — the shape of duplicate a phone-less CSV import row
    produces when it's run before it can match anything yet (see build
    order #62/#63: a phone-less row that finds no match creates a fresh
    client every time, so re-importing before that matching existed left
    real duplicate rows behind). Only returns groups with 2+ members, so
    a normal single "Eduardo" with no duplicates never shows up. Each
    member includes its note/call-log counts so the UI (and the default
    keep-pick below) can tell a fleshed-out record from a bare one."""
    conn = get_conn()
    rows = conn.execute("SELECT * FROM clients").fetchall()
    groups = {}
    for r in rows:
        key = (r["name"] or "").strip().lower()
        if not key:
            continue
        groups.setdefault(key, []).append(dict(r))

    result = []
    for members in groups.values():
        if len(members) < 2:
            continue
        for m in members:
            m["note_count"] = conn.execute(
                "SELECT COUNT(*) FROM notes WHERE client_id = ?", (m["id"],)
            ).fetchone()[0]
            m["call_count"] = conn.execute(
                "SELECT COUNT(*) FROM call_log WHERE client_id = ?", (m["id"],)
            ).fetchone()[0]
        # Default "keep" pick: whichever member actually has a phone number
        # wins first (it's the more complete record), then more notes, then
        # whichever was created first.
        members.sort(key=lambda m: (m["phone"] is None or m["phone"] == "", -m["note_count"], m["created_at"]))
        result.append({
            "name": members[0]["name"],
            "members": [
                {
                    "id": m["id"], "phone": m["phone"], "address": m["address"],
                    "created_at": m["created_at"], "note_count": m["note_count"],
                    "call_count": m["call_count"], "frequency_label": m["frequency_label"],
                }
                for m in members
            ],
        })
    conn.close()
    result.sort(key=lambda g: g["name"].lower())
    return result


def merge_clients(keep_id, remove_ids) -> dict:
    """Merges each client in remove_ids into keep_id: reassigns their
    notes, call log, calendar events, and Contact List memberships onto
    keep_id (never lost, just relocated), fills in keep_id's phone/
    address/schedule only where keep_id doesn't already have one (a
    duplicate's data never overwrites a real value keep_id already has),
    then deletes the now-merged-away duplicate rows. Wrapped in
    _deferred_backup since a big cleanup pass can touch many clients at
    once, same reasoning as the bulk CSV imports."""
    with _deferred_backup():
        conn = get_conn()
        keep = conn.execute("SELECT * FROM clients WHERE id = ?", (keep_id,)).fetchone()
        if not keep:
            conn.close()
            return None
        for rid in remove_ids:
            if rid == keep_id:
                continue
            dup = conn.execute("SELECT * FROM clients WHERE id = ?", (rid,)).fetchone()
            if not dup:
                continue
            # Keep a copy of the merged-away person (without the history,
            # which moves onto the kept client) in the recycle bin.
            _trash_put(conn, "merged", dup["name"], {"client": dict(dup), "merged_into": keep_id})
            conn.execute("UPDATE notes SET client_id = ? WHERE client_id = ?", (keep_id, rid))
            conn.execute("UPDATE call_log SET client_id = ? WHERE client_id = ?", (keep_id, rid))
            conn.execute("UPDATE dialer_calls SET client_id = ? WHERE client_id = ?", (keep_id, rid))
            conn.execute("UPDATE text_sequence_sends SET client_id = ? WHERE client_id = ?", (keep_id, rid))
            conn.execute("UPDATE events SET client_id = ? WHERE client_id = ?", (keep_id, rid))
            conn.execute(
                """INSERT OR IGNORE INTO contact_list_members (list_id, client_id)
                   SELECT list_id, ? FROM contact_list_members WHERE client_id = ?""",
                (keep_id, rid),
            )
            conn.execute("DELETE FROM contact_list_members WHERE client_id = ?", (rid,))
            if not keep["phone"] and dup["phone"]:
                conn.execute("UPDATE clients SET phone = ? WHERE id = ?", (dup["phone"], keep_id))
            if not keep["address"] and dup["address"]:
                conn.execute("UPDATE clients SET address = ? WHERE id = ?", (dup["address"], keep_id))
            conn.execute("UPDATE lead_tier_moves SET client_id = ? WHERE client_id = ?", (keep_id, rid))
            if (dup["lead_tier"] or 5) < (keep["lead_tier"] or 5):
                conn.execute(
                    "UPDATE clients SET lead_tier = ?, lead_tier_changed_at = ? WHERE id = ?",
                    (dup["lead_tier"], dup["lead_tier_changed_at"], keep_id),
                )
            if keep["interval_days"] is None and dup["interval_days"] is not None:
                conn.execute(
                    "UPDATE clients SET frequency_label = ?, interval_days = ?, next_followup_date = ? WHERE id = ?",
                    (dup["frequency_label"], dup["interval_days"], dup["next_followup_date"], keep_id),
                )
            conn.execute("DELETE FROM clients WHERE id = ?", (rid,))
            keep = conn.execute("SELECT * FROM clients WHERE id = ?", (keep_id,)).fetchone()
        conn.commit()
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (keep_id,)).fetchone()
        conn.close()
    return client_to_dict(row)


def _reset_followup_schedule(conn, row) -> None:
    """Pushes a client's next_followup_date to exactly one interval from
    TODAY, whatever it currently is -- shared by log_call()/skip_followup()
    (see build order #130). Deliberately unconditional: an earlier version
    only did this when the existing due date was already overdue/due-today,
    which meant a client called (or skipped) EARLY -- before their
    scheduled date -- kept their original, now-stale due date untouched and
    could still show back up as "today's follow-up" days later even though
    Mario had genuinely just followed up with them. Always landing on
    today+interval both fixes that and still satisfies the original
    "stacked missed follow-ups fully clear in one action" guarantee from
    build order #65, since today+interval can never itself be in the past."""
    if not row["interval_days"]:
        return
    new_due = _today() + timedelta(days=row["interval_days"])
    conn.execute("UPDATE clients SET next_followup_date = ? WHERE id = ?", (new_due.isoformat(), row["id"]))


def log_call(client_id) -> dict:
    """Stamps a client as called just now — fired whenever Mario actually
    places a call from the Dialer (there's no reliable way to detect a
    tel: link's call was answered/completed, so 'clicked to call' is the
    same approximation the rest of the Dialer already uses). Every call is
    also appended to call_log (full history, kind='call'), not just the
    latest timestamp — see list_call_history().

    Also always advances next_followup_date to today+interval (see
    _reset_followup_schedule) — this is what makes a client drop off the
    Dialer's "Missed Follow-ups"/"Today's Follow-ups" sources the instant
    Mario actually calls them, instead of staying listed until he separately
    opens the client card and hits "Mark Follow-up Complete"."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        conn.close()
        return None
    now = _now().isoformat(timespec="seconds")
    conn.execute("UPDATE clients SET last_called_at = ? WHERE id = ?", (now, client_id))
    conn.execute("INSERT INTO call_log (client_id, called_at, kind) VALUES (?, ?, 'call')", (client_id, now))
    _reset_followup_schedule(conn, row)
    _clear_rolling_followups(conn, client_id, now)
    conn.commit()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("call logged", row["name"] if row else "")
    return client_to_dict(row)


def skip_followup(client_id) -> dict:
    """Mario, going down a Dialer list, deliberately choosing NOT to call
    someone this round rather than actually calling them (see build order
    #130) -- a manual, explicitly-clicked action, never automatic. Advances
    the schedule exactly the same way log_call() does (so a skipped client
    also drops off Missed/Today's Follow-ups instead of nagging again
    tomorrow), but deliberately does NOT touch last_called_at -- that field
    means "the last time Mario actually spoke to/dialed this person," which
    a skip explicitly isn't. Logged into the same call_log table as a real
    call (kind='skip') so it shows up in the same Call History Mario already
    knows to check, distinguished from a real call there."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        conn.close()
        return None
    now = _now().isoformat(timespec="seconds")
    conn.execute("INSERT INTO call_log (client_id, called_at, kind) VALUES (?, ?, 'skip')", (client_id, now))
    _reset_followup_schedule(conn, row)
    _clear_rolling_followups(conn, client_id, now)
    conn.commit()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("follow-up skipped", row["name"] if row else "")
    return client_to_dict(row)


LOW_IMPORTANCE_LIST_NAME = "Low Importance Leads"
LOW_IMPORTANCE_FREQUENCY = "6_months"


def _low_importance_list_id(conn):
    """The id of the "Low Importance Leads" Contact List, created the first
    time anyone is marked low importance (see build order #199). Found by
    the id saved in app_settings first (so a rename keeps working), then by
    name, then created with no shared schedule — each client keeps their
    own 6-month follow-up from the day they were moved."""
    saved = conn.execute("SELECT value FROM app_settings WHERE key = 'low_importance_list_id'").fetchone()
    if saved:
        row = conn.execute("SELECT id FROM contact_lists WHERE id = ?", (saved["value"],)).fetchone()
        if row:
            return row["id"], False
    row = conn.execute(
        "SELECT id FROM contact_lists WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
        (LOW_IMPORTANCE_LIST_NAME,),
    ).fetchone()
    created = False
    if row:
        list_id = row["id"]
    else:
        cur = conn.execute(
            "INSERT INTO contact_lists (name, frequency_label, interval_days, next_call_date, created_at) VALUES (?, NULL, NULL, NULL, ?)",
            (LOW_IMPORTANCE_LIST_NAME, _today().isoformat()),
        )
        list_id = cur.lastrowid
        created = True
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('low_importance_list_id', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(list_id),),
    )
    return list_id, created


def mark_low_importance(client_id) -> dict:
    """Moves a client to the "Low Importance Leads" Contact List (see build
    order #199): takes them off every other Contact List, puts them on that
    one (creating it the first time), and sets their own follow-up to every
    6 months starting today. They stay in the CRM with their notes and call
    history; a note records the move."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        conn.close()
        return None
    list_id, created = _low_importance_list_id(conn)
    removed = [r["name"] for r in conn.execute(
        """SELECT contact_lists.name FROM contact_list_members
           JOIN contact_lists ON contact_lists.id = contact_list_members.list_id
           WHERE contact_list_members.client_id = ? AND contact_list_members.list_id != ?
           ORDER BY contact_lists.name COLLATE NOCASE""",
        (client_id, list_id),
    ).fetchall()]
    conn.execute("DELETE FROM contact_list_members WHERE client_id = ? AND list_id != ?", (client_id, list_id))
    conn.execute(
        "INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)", (list_id, client_id)
    )
    label, interval_days = resolve_interval_days(LOW_IMPORTANCE_FREQUENCY, None, None)
    next_due = (_today() + timedelta(days=interval_days)).isoformat()
    conn.execute(
        "UPDATE clients SET frequency_label = ?, interval_days = ?, next_followup_date = ? WHERE id = ?",
        (label, interval_days, next_due, client_id),
    )
    note = "⬇ Marked as a low importance lead — moved to the Low Importance Leads list"
    if removed:
        note += " (taken off: " + ", ".join(removed) + ")"
    note += f". Follow-up every 6 months, next on {date.fromisoformat(next_due).strftime('%b %d, %Y').replace(' 0', ' ')}."
    conn.execute(
        "INSERT INTO notes (client_id, text, created_at) VALUES (?, ?, ?)",
        (client_id, note, _today().isoformat() + " " + _now_time()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("low importance lead", row["name"])
    result = client_to_dict(row)
    result["low_importance_list_id"] = list_id
    result["low_importance_list_created"] = created
    result["removed_from_lists"] = removed
    return result


# ---------------------------------------------------------------------------
# Lead Tiers (build order #234): every client sits in one of five tiers, from
# 1 (an active listing) down to 5 (cold -- everyone not placed higher, which
# is what NULL means). Mario can rename/re-describe each tier; the text lives
# in app_settings, so an edit never touches a client row.
# ---------------------------------------------------------------------------
LEAD_TIER_DEFAULTS = [
    {"tier": 1, "name": "Active Listing", "description": "Listed and on the market right now."},
    {"tier": 2, "name": "Appointment Done", "description": "We've had the listing appointment, but it isn't listed yet."},
    {"tier": 3, "name": "Warm Lead", "description": "Talking about setting a listing appointment."},
    {"tier": 4, "name": "Someday Seller", "description": "Open to selling one day — one step above cold."},
    {"tier": 5, "name": "Cold Lead", "description": "Everyone else."},
]


def _lead_tier_texts() -> list:
    try:
        saved = json.loads(_get_setting("lead_tier_texts") or "{}")
    except ValueError:
        saved = {}
    out = []
    for d in LEAD_TIER_DEFAULTS:
        s = saved.get(str(d["tier"])) or {}
        out.append({
            "tier": d["tier"],
            "name": (s.get("name") or "").strip() or d["name"],
            "description": s["description"] if isinstance(s.get("description"), str) else d["description"],
        })
    return out


def _clean_tier(tier):
    try:
        t = int(tier)
    except (TypeError, ValueError):
        raise ValueError("Pick a tier from 1 to 5.")
    if t < 1 or t > 5:
        raise ValueError("Pick a tier from 1 to 5.")
    return t


def get_lead_tiers() -> dict:
    """The five tiers (name, description, how many clients are in each), plus
    the last 30 days of movement between tiers and the most recent moves."""
    conn = get_conn()
    counts = {t: 0 for t in range(1, 6)}
    for r in conn.execute("SELECT COALESCE(lead_tier, 5) AS t, COUNT(*) AS n FROM clients GROUP BY COALESCE(lead_tier, 5)"):
        if 1 <= r["t"] <= 5:
            counts[r["t"]] += r["n"]
    since = (_now() - timedelta(days=30)).isoformat(timespec="seconds")
    up = down = 0
    for r in conn.execute("SELECT from_tier, to_tier FROM lead_tier_moves WHERE moved_at >= ?", (since,)):
        if r["to_tier"] < r["from_tier"]:
            up += 1
        elif r["to_tier"] > r["from_tier"]:
            down += 1
    recent = [dict(r) for r in conn.execute(
        "SELECT id, client_id, client_name, from_tier, to_tier, moved_at FROM lead_tier_moves ORDER BY id DESC LIMIT 12"
    ).fetchall()]
    conn.close()
    tiers = _lead_tier_texts()
    for t in tiers:
        t["count"] = counts[t["tier"]]
    return {"tiers": tiers, "moved_up_30d": up, "moved_down_30d": down, "recent_moves": recent,
            "now": _now().isoformat(timespec="seconds")}


def set_lead_tier_text(tier, name=None, description=None) -> dict:
    t = _clean_tier(tier)
    try:
        saved = json.loads(_get_setting("lead_tier_texts") or "{}")
    except ValueError:
        saved = {}
    cur = next(x for x in _lead_tier_texts() if x["tier"] == t)
    entry = {"name": cur["name"], "description": cur["description"]}
    if name is not None:
        name = str(name).strip()
        if not name:
            raise ValueError("A tier needs a name.")
        entry["name"] = name[:60]
    if description is not None:
        entry["description"] = str(description).strip()[:600]
    saved[str(t)] = entry
    _set_setting("lead_tier_texts", json.dumps(saved))
    on_data_changed("lead tier renamed", f"Tier {t}: {entry['name']}")
    return {"tier": t, **entry}


def _lead_tier_apply(conn, row, t, undo=False):
    """Moves one client row to tier t inside an open connection (no commit,
    no backup). Returns a short description of what changed, or None.
    With undo=True, the client's newest move is removed instead of a new one
    being recorded, but only if it was a recent move from tier t to where
    they are now."""
    client_id = row["id"]
    old = row["lead_tier"] or 5
    if old == t:
        return None
    now = _now().isoformat(timespec="seconds")
    if undo:
        last = conn.execute(
            "SELECT * FROM lead_tier_moves WHERE client_id = ? ORDER BY id DESC LIMIT 1", (client_id,)
        ).fetchone()
        recent = (_now() - timedelta(minutes=15)).isoformat(timespec="seconds")
        if last and last["to_tier"] == old and last["from_tier"] == t and last["moved_at"] >= recent:
            conn.execute("DELETE FROM lead_tier_moves WHERE id = ?", (last["id"],))
            prev = conn.execute(
                "SELECT moved_at FROM lead_tier_moves WHERE client_id = ? ORDER BY id DESC LIMIT 1", (client_id,)
            ).fetchone()
            conn.execute(
                "UPDATE clients SET lead_tier = ?, lead_tier_changed_at = ? WHERE id = ?",
                (None if t == 5 else t, prev["moved_at"] if prev else None, client_id),
            )
            return f"{row['name']}: undid move, back to tier {t}"
    conn.execute(
        "UPDATE clients SET lead_tier = ?, lead_tier_changed_at = ? WHERE id = ?",
        (None if t == 5 else t, now, client_id),
    )
    conn.execute(
        "INSERT INTO lead_tier_moves (client_id, client_name, from_tier, to_tier, moved_at) VALUES (?, ?, ?, ?, ?)",
        (client_id, row["name"], old, t, now),
    )
    return f"{row['name']}: tier {old} → tier {t}"


def set_client_lead_tier(client_id, tier, undo=False) -> dict:
    """Moves a client to a tier. Records the move (lead_tier_moves) and the
    activity log; never writes into the client's notes. With undo=True (the
    Undo button right after a move), the move just made is removed instead of
    a second, opposite move being recorded, so the up/down counts stay true."""
    t = _clean_tier(tier)
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        conn.close()
        return None
    desc = _lead_tier_apply(conn, row, t, undo)
    if desc:
        conn.commit()
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    if desc:
        on_data_changed("lead tier", desc)
    return client_to_dict(row)


def add_clients_to_lead_tier(tier, client_ids, undo=False) -> dict:
    """Puts many clients into one tier in one go (the tier panel's "Add people"
    picker). Each one gets its own recorded move, exactly like moving them one
    at a time, but there's a single save/backup. With undo=True (the Undo on
    that batch's message), each listed client whose newest recent move was
    INTO this tier is put back where they came from."""
    t = _clean_tier(tier)
    ids = []
    for v in client_ids or []:
        try:
            i = int(v)
        except (TypeError, ValueError):
            continue
        if i not in ids:
            ids.append(i)
    conn = get_conn()
    moved, changes = [], []
    recent = (_now() - timedelta(minutes=15)).isoformat(timespec="seconds")
    for cid in ids:
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone()
        if not row:
            continue
        if undo:
            if (row["lead_tier"] or 5) != t:
                continue
            last = conn.execute(
                "SELECT * FROM lead_tier_moves WHERE client_id = ? ORDER BY id DESC LIMIT 1", (cid,)
            ).fetchone()
            if not (last and last["to_tier"] == t and last["moved_at"] >= recent):
                continue
            back = last["from_tier"] or 5
            desc = _lead_tier_apply(conn, row, back, undo=True)
            if desc:
                moved.append({"id": cid, "name": row["name"], "from_tier": t, "to_tier": back})
                changes.append(desc)
        else:
            old = row["lead_tier"] or 5
            desc = _lead_tier_apply(conn, row, t)
            if desc:
                moved.append({"id": cid, "name": row["name"], "from_tier": old, "to_tier": t})
                changes.append(desc)
    if changes:
        conn.commit()
    clients = [client_to_dict(r) for r in conn.execute(
        f"SELECT * FROM clients WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})", ids
    ).fetchall()] if ids else []
    conn.close()
    if changes:
        if undo:
            detail = f"Undid adding {len(changes)} to tier {t}"
        else:
            detail = f"{len(changes)} added to tier {t}: " + ", ".join(m["name"] for m in moved[:20])
            if len(moved) > 20:
                detail += f" and {len(moved) - 20} more"
        on_data_changed("lead tier", detail)
    return {"tier": t, "moved": moved, "clients": clients}


def get_missed_followups() -> list:
    """Automatic follow-ups that are past their due date and still haven't
    been called — the Dialer's "Missed Follow-ups" source. A client stays
    listed here, showing the ORIGINAL date it was due, for every day it goes
    uncalled (next_followup_date only ever moves once log_call() actually
    fires — see above), sorted oldest-missed-first. Calling a client via the
    Dialer removes them from this list automatically (log_call() advances
    their schedule); it is never a separate step."""
    by_client = {}
    clients = list_clients()
    for c in clients:
        if c["followup_status"] == "overdue":
            by_client[c["id"]] = {
                "client_id": c["id"], "client_name": c["name"],
                "phone": c["phone"], "address": c["address"],
                "missed_date": c["next_followup_date"],
            }
    # Pinned follow-ups that were missed and moved forward (build order
    # #242) count as missed too, dated the day they were first due.
    _roll_followup_events()
    conn = get_conn()
    rows = conn.execute(
        """SELECT events.client_id, events.original_date, events.title, clients.name, clients.phone,
                  clients.address FROM events JOIN clients ON clients.id = events.client_id
           WHERE events.rolls = 1 AND events.done_at IS NULL AND events.original_date IS NOT NULL
             AND events.original_date < ?""",
        (_today().isoformat(),),
    ).fetchall()
    conn.close()
    for r in rows:
        cur = by_client.get(r["client_id"])
        if cur and cur["missed_date"] <= r["original_date"]:
            continue
        by_client[r["client_id"]] = {
            "client_id": r["client_id"], "client_name": r["name"],
            "phone": r["phone"], "address": r["address"],
            "missed_date": r["original_date"], "title": r["title"],
        }
    results = list(by_client.values())
    results.sort(key=lambda i: i["missed_date"])
    return results


def list_call_history(client_id) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, called_at, kind FROM call_log WHERE client_id = ? ORDER BY called_at DESC, id DESC",
        (client_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def complete_followup(client_id) -> dict:
    """Advance the client's next follow-up date forward by one interval,
    from whichever due date is currently on the books (handles overdue
    follow-ups correctly instead of drifting off today's date)."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row or not row["interval_days"] or not row["next_followup_date"]:
        conn.close()
        return None

    current_due = date.fromisoformat(row["next_followup_date"])
    new_due = current_due + timedelta(days=row["interval_days"])
    conn.execute("UPDATE clients SET next_followup_date = ? WHERE id = ?", (new_due.isoformat(), client_id))
    conn.commit()
    updated = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("follow-up completed", updated["name"] if updated else "")
    return client_to_dict(updated)


def _list_call_status(next_call_date) -> str:
    if not next_call_date:
        return None
    due = date.fromisoformat(next_call_date)
    today = _today()
    return "overdue" if due < today else ("due_today" if due == today else "upcoming")


def list_contact_lists() -> list:
    """A Contact List is a saved group of CRM clients (e.g. every unit in a
    building) with ONE shared recurring call schedule for the whole group —
    distinct from each client's own individual follow-up schedule."""
    conn = get_conn()
    rows = conn.execute("SELECT * FROM contact_lists ORDER BY name COLLATE NOCASE").fetchall()
    result = []
    for row in rows:
        d = dict(row)
        d["call_status"] = _list_call_status(d["next_call_date"])
        d["member_count"] = conn.execute(
            "SELECT COUNT(*) AS n FROM contact_list_members WHERE list_id = ?", (row["id"],)
        ).fetchone()["n"]
        # First few member names, drawn as a small floating cluster of orbs
        # on the list's card (build order #252).
        d["member_preview"] = [r["name"] for r in conn.execute(
            "SELECT c.name FROM contact_list_members m JOIN clients c ON c.id = m.client_id "
            "WHERE m.list_id = ? ORDER BY c.name COLLATE NOCASE LIMIT 8", (row["id"],)
        ).fetchall()]
        result.append(d)
    conn.close()
    return result


# Counties a Contact List can be set to (build order #226). The page maps each
# key to its own Property Appraiser site (COUNTY_SITES in templates/index.html).
COUNTIES = {"miami_dade": "Miami-Dade", "monroe": "Monroe County (Florida Keys)"}


def _clean_county(value) -> str:
    v = (value or "").strip().lower()
    return v if v in COUNTIES else "miami_dade"


def create_contact_list(name, frequency_key, custom_amount, custom_unit, description="", county="miami_dade",
                        is_community=False) -> dict:
    label, interval_days = resolve_interval_days(frequency_key, custom_amount, custom_unit)
    next_call_date = (_today() + timedelta(days=interval_days)).isoformat() if interval_days else None
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO contact_lists (name, frequency_label, interval_days, next_call_date, created_at, description, county, is_community) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (name, label, interval_days, next_call_date, _today().isoformat(), (description or "").strip(), _clean_county(county),
         1 if is_community else 0),
    )
    conn.commit()
    list_id = cur.lastrowid
    conn.close()
    on_data_changed("contact list created")
    return get_contact_list(list_id)


def get_contact_list(list_id) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if not row:
        conn.close()
        return None
    d = dict(row)
    d["call_status"] = _list_call_status(d["next_call_date"])
    members = conn.execute(
        """SELECT clients.* FROM clients
           JOIN contact_list_members ON contact_list_members.client_id = clients.id
           WHERE contact_list_members.list_id = ?
           ORDER BY clients.name COLLATE NOCASE""",
        (list_id,),
    ).fetchall()
    conn.close()
    d["members"] = [client_to_dict(m) for m in members]
    d["member_count"] = len(d["members"])
    return d


def export_contact_list_members(list_id) -> dict:
    """Everything the Manage Members "Download CSV" button needs in one
    request (build order #224): the list plus each member's client fields and
    full notes (newest first), so the page doesn't make one request per
    person for a big building."""
    contact_list = get_contact_list(list_id)
    if not contact_list:
        return None
    conn = get_conn()
    out = []
    for m in contact_list["members"]:
        notes = conn.execute(
            "SELECT text, created_at FROM notes WHERE client_id = ? ORDER BY id DESC",
            (m["id"],),
        ).fetchall()
        row = {k: m.get(k) for k in (
            "id", "name", "phone", "email", "address", "contact_info",
            "frequency_label", "next_followup_date", "last_called_at", "created_at",
        )}
        row["notes"] = [dict(n) for n in notes]
        row["property_info"] = m.get("property_info") or ""
        try:
            pf = json.loads(m.get("property_facts") or "{}")
        except ValueError:
            pf = {}
        row["property"] = {k: pf.get(k) for k in (
            "use_label", "beds", "baths", "half_baths", "sqft", "year_built", "units", "lot_sqft", "folio")}
        out.append(row)
    conn.close()
    return {
        "name": contact_list["name"],
        "description": contact_list.get("description") or "",
        "frequency_label": contact_list.get("frequency_label"),
        "next_call_date": contact_list.get("next_call_date"),
        "members": out,
    }


def update_contact_list(list_id, name, frequency_key, custom_amount, custom_unit, description=None, county=None,
                        is_community=None) -> dict:
    """description=None leaves the list's description as it is (the Dialer's
    schedule editor saves without it); "" clears it."""
    label, interval_days = resolve_interval_days(frequency_key, custom_amount, custom_unit)
    conn = get_conn()
    existing = conn.execute("SELECT * FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if not existing:
        conn.close()
        return None
    if existing["interval_days"] == interval_days and existing["frequency_label"] == label:
        next_call_date = existing["next_call_date"]
    elif interval_days:
        next_call_date = (_today() + timedelta(days=interval_days)).isoformat()
    else:
        next_call_date = None
    if description is None:
        description = existing["description"] if "description" in existing.keys() else ""
    # county=None keeps what the list already has (the Dialer's schedule editor saves without it).
    county = _clean_county(county) if county is not None else _clean_county(
        existing["county"] if "county" in existing.keys() else None)
    # is_community=None keeps what the list already has.
    community = (1 if is_community else 0) if is_community is not None else (
        existing["is_community"] if "is_community" in existing.keys() else 0)
    conn.execute(
        "UPDATE contact_lists SET name=?, frequency_label=?, interval_days=?, next_call_date=?, description=?, county=?, "
        "is_community=? WHERE id=?",
        (name, label, interval_days, next_call_date, (description or "").strip(), county, community, list_id),
    )
    conn.commit()
    conn.close()
    on_data_changed("contact list updated")
    return get_contact_list(list_id)


def set_contact_list_description(list_id, description) -> dict:
    """Saves just the description (the box in Manage Members)."""
    conn = get_conn()
    row = conn.execute("SELECT name FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if not row:
        conn.close()
        return None
    conn.execute("UPDATE contact_lists SET description = ? WHERE id = ?", ((description or "").strip(), list_id))
    conn.commit()
    conn.close()
    on_data_changed("contact list description", row["name"])
    return get_contact_list(list_id)


def delete_contact_list(list_id):
    conn = get_conn()
    lst = conn.execute("SELECT * FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if lst:
        _trash_put(conn, "list", lst["name"], {
            "list": dict(lst),
            "client_ids": [r["client_id"] for r in _rows_of(conn, "SELECT client_id FROM contact_list_members WHERE list_id = ?", (list_id,))],
            "events": _rows_of(conn, "SELECT * FROM events WHERE list_id = ?", (list_id,)),
        })
    conn.execute("DELETE FROM contact_lists WHERE id = ?", (list_id,))
    conn.commit()
    conn.close()
    on_data_changed("contact list deleted")


def set_list_members(list_id, client_ids) -> dict:
    """Replaces a list's entire membership with the given client ids —
    simpler for a checkbox-style membership editor than incremental
    add/remove calls."""
    conn = get_conn()
    conn.execute("DELETE FROM contact_list_members WHERE list_id = ?", (list_id,))
    for client_id in client_ids:
        conn.execute(
            "INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)",
            (list_id, client_id),
        )
    conn.commit()
    conn.close()
    on_data_changed("contact list membership updated")
    return get_contact_list(list_id)


def add_list_members(list_id, client_ids) -> dict:
    """Adds client_ids to a list's membership WITHOUT touching anyone
    already there — unlike set_list_members (a full replace, built for the
    checkbox-style Manage Members editor which always sends the FULL
    desired set), this is for merging a batch in without disturbing
    existing members. Used by the Dialer's 'Save This List to a Contact
    List' feature — saving a dial list into an EXISTING list must never
    wipe out members who simply weren't on that particular dial list."""
    conn = get_conn()
    row = conn.execute("SELECT id FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if not row:
        conn.close()
        return None
    for client_id in client_ids:
        conn.execute(
            "INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)",
            (list_id, client_id),
        )
    conn.commit()
    conn.close()
    on_data_changed("contact list membership updated")
    return get_contact_list(list_id)


def remove_list_member(list_id, client_id) -> dict:
    """Removes a single client from a list without touching anyone else —
    the counterpart to add_list_members(), for the Manage Members view's
    per-row Remove button (which shows only current members, not a
    full-membership checkbox editor — see build order #64)."""
    conn = get_conn()
    row = conn.execute("SELECT id FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if not row:
        conn.close()
        return None
    conn.execute(
        "DELETE FROM contact_list_members WHERE list_id = ? AND client_id = ?", (list_id, client_id)
    )
    conn.commit()
    conn.close()
    on_data_changed("contact list member removed")
    return get_contact_list(list_id)


def get_client_list_ids(client_id) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT list_id FROM contact_list_members WHERE client_id = ?", (client_id,)
    ).fetchall()
    conn.close()
    return [r["list_id"] for r in rows]


def set_client_lists(client_id, list_ids):
    """Replaces which lists a single client belongs to — used from the
    client add/edit form so list membership can be set from either side."""
    conn = get_conn()
    conn.execute("DELETE FROM contact_list_members WHERE client_id = ?", (client_id,))
    for list_id in list_ids:
        conn.execute(
            "INSERT OR IGNORE INTO contact_list_members (list_id, client_id) VALUES (?, ?)",
            (list_id, client_id),
        )
    conn.commit()
    conn.close()
    on_data_changed("contact list membership updated")


def complete_list_round(list_id) -> dict:
    """Advances the WHOLE list's shared call schedule forward by one
    interval, once you've finished dialing through it this round."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM contact_lists WHERE id = ?", (list_id,)).fetchone()
    if not row or not row["interval_days"] or not row["next_call_date"]:
        conn.close()
        return None
    current_due = date.fromisoformat(row["next_call_date"])
    new_due = current_due + timedelta(days=row["interval_days"])
    conn.execute("UPDATE contact_lists SET next_call_date = ? WHERE id = ?", (new_due.isoformat(), list_id))
    conn.commit()
    conn.close()
    on_data_changed("contact list round completed")
    return get_contact_list(list_id)


def parse_vcard_contacts(vcf_text: str) -> list:
    """Parses (name, phone) pairs out of a phone's exported vCard (.vcf)
    text — the standard format iPhone/Android "Share/Export Contact"
    produces. Skips any card missing a name or a phone number rather than
    guessing."""
    contacts = []
    for card in vcf_text.split("BEGIN:VCARD")[1:]:
        fn_match = re.search(r"^FN:(.+)$", card, re.M)
        tel_match = re.search(r"^TEL[^:]*:(.+)$", card, re.M)
        if fn_match and tel_match:
            contacts.append((fn_match.group(1).strip(), tel_match.group(1).strip()))
    return contacts


CONTACT_NAME_ALIASES = {"name", "full name", "contact name", "client name", "contact"}
CONTACT_PHONE_ALIASES = {"phone", "phone number", "mobile", "cell", "telephone", "tel", "number"}
CONTACT_ADDRESS_ALIASES = {"address", "street address", "home address", "property address"}
_PHONE_RE = re.compile(r"(\+?\d[\d\-.() ]{7,}\d)")


def parse_contact_import(raw_text: str) -> list:
    """Best-effort contact parser accepting whatever format a phone/contacts
    app happens to export — a vCard (.vcf), a CSV (with a recognized header
    row, or a headerless "Name, Phone[, Address]" shape), or plain pasted
    text. Same by-meaning-not-exact-name matching philosophy as
    input_parser.py / the Dialer's paste box: never guesses column order on
    an unrecognized shape, just falls through to the next, simpler format.
    Returns (name, phone, address) tuples; address is "" when not present
    in the source."""
    text = raw_text.strip()
    if "BEGIN:VCARD" in text:
        return [(name, phone, "") for name, phone in parse_vcard_contacts(text)]

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    try:
        rows = list(csv.reader(lines))
    except csv.Error:
        rows = [[ln] for ln in lines]

    # A recognized header row remaps which column is which for every row
    # below it; otherwise each row is judged on its own shape as we go, so
    # one malformed or differently-shaped line never drops the rest of a
    # mixed file — same per-line-fallback principle as the Dialer's paste box.
    name_idx = phone_idx = address_idx = None
    body_rows = rows
    if rows and len(rows[0]) > 1:
        header = [h.strip().lower() for h in rows[0]]
        name_idx = next((i for i, h in enumerate(header) if h in CONTACT_NAME_ALIASES), None)
        phone_idx = next((i for i, h in enumerate(header) if h in CONTACT_PHONE_ALIASES), None)
        address_idx = next((i for i, h in enumerate(header) if h in CONTACT_ADDRESS_ALIASES), None)
        if name_idx is not None and phone_idx is not None:
            body_rows = rows[1:]
        else:
            name_idx = phone_idx = address_idx = None

    contacts = []
    for row, line in zip(body_rows, lines[len(rows) - len(body_rows):]):
        if name_idx is not None and phone_idx is not None and len(row) > max(name_idx, phone_idx):
            name, phone = row[name_idx].strip(), row[phone_idx].strip()
            address = row[address_idx].strip() if address_idx is not None and len(row) > address_idx else ""
            if name and phone:
                contacts.append((name, phone, address))
                continue
        # Headerless shape: Name, Phone[, Address, ...].
        if len(row) >= 2 and row[0].strip() and _PHONE_RE.search(row[1]):
            contacts.append((row[0].strip(), row[1].strip(), row[2].strip() if len(row) > 2 else ""))
            continue
        # Last resort: a bare phone number found anywhere in the raw line
        # (name falls back to the phone number itself).
        m = _PHONE_RE.search(line)
        if m:
            phone = m.group(1).strip()
            name = (line[:m.start()] + line[m.end():]).strip(" ,-\t")
            contacts.append((name or phone, phone, ""))
    return contacts


def import_contact_list_file(name, address, frequency_key, custom_amount, custom_unit, raw_text) -> dict:
    """One drag-and-drop: parses whatever contacts-export format was
    dropped in, creates a CRM client for each named contact with a phone
    number, and files them all under a brand-new Contact List on the given
    recurring schedule. A per-contact address from the source (e.g. a CSV
    with its own address column) wins over the shared address typed in the
    import form. Returns None if the file had no usable contacts, so
    callers can bail out before creating an empty list."""
    contacts = parse_contact_import(raw_text)
    if not contacts:
        return None
    client_ids = []
    with _deferred_backup():
        for contact_name, phone, contact_address in contacts:
            client = create_client(
                name=contact_name, phone=phone, contact_info="", address=contact_address or address or "",
                frequency_key="none", custom_amount=None, custom_unit=None,
            )
            client_ids.append(client["id"])
        contact_list = create_contact_list(name, frequency_key, custom_amount, custom_unit)
        result = set_list_members(contact_list["id"], client_ids)
    return result


RECURRING_IMPORT_FIELDS = {"name", "phone", "address", "notes", "frequency_key", "custom_amount", "custom_unit"}
RECURRING_IMPORT_NOTE_PREFIX = "Imported from Outlook calendar"


def _parse_recurring_import_rows(raw_text: str):
    """Shared row parser for both the preview and the commit step, so the
    row a given index refers to is guaranteed identical between the two
    (the preview's checkbox selections are keyed by this same row index)."""
    reader = csv.DictReader(raw_text.splitlines())
    if not reader.fieldnames or not RECURRING_IMPORT_FIELDS.issubset(set(reader.fieldnames)):
        return None
    rows = []
    for row in reader:
        name = (row.get("name") or "").strip()
        notes = (row.get("notes") or "").strip()
        rows.append({
            "name": name,
            "phone": (row.get("phone") or "").strip(),
            "address": (row.get("address") or "").strip(),
            "notes": notes,
            "frequency_key": (row.get("frequency_key") or "none").strip() or "none",
            "custom_amount": (row.get("custom_amount") or "").strip() or None,
            "custom_unit": (row.get("custom_unit") or "").strip() or None,
            "note_text": f"{RECURRING_IMPORT_NOTE_PREFIX}: {notes}" if notes else f"{RECURRING_IMPORT_NOTE_PREFIX}.",
        })
    return rows


def _find_recurring_import_match(name, phone, address):
    """Finds the existing client this row would be merged into, if any.
    Phone is the primary key (find_client_by_phone, same as everywhere
    else). A phone-less row (most of this export -- Outlook reminders
    rarely have a number in the body) falls back to matching a client
    that was already created by a PRIOR run of this exact import (same
    name + address, and already carries an "Imported from Outlook
    calendar" note) -- narrow enough to never match a client Mario
    entered by hand under a common first name, but catches a re-run of
    the same file so it merges instead of duplicating (see build order
    #62 -- a re-run before this fix created real duplicate clients for
    every phone-less name)."""
    if phone:
        return find_client_by_phone(phone)
    if not name:
        return None
    conn = get_conn()
    rows = conn.execute(
        """SELECT DISTINCT clients.* FROM clients
           JOIN notes ON notes.client_id = clients.id
           WHERE notes.text LIKE ? AND lower(clients.name) = lower(?)
             AND lower(coalesce(clients.address, '')) = lower(?)""",
        (f"{RECURRING_IMPORT_NOTE_PREFIX}%", name, address),
    ).fetchall()
    conn.close()
    return client_to_dict(rows[0]) if rows else None


def preview_recurring_followups_csv(raw_text: str) -> list:
    """Dry run: parses the CSV and reports what each row WOULD do, with no
    writes -- lets the CRM Clients dropzone show a confirm screen (every
    row pre-checked to import/replace, Mario can uncheck any he doesn't
    want touched) before committing anything."""
    rows = _parse_recurring_import_rows(raw_text)
    if rows is None:
        return None
    preview = []
    for i, row in enumerate(rows):
        if not row["name"]:
            action, matched_name = "skip", None
        else:
            match = _find_recurring_import_match(row["name"], row["phone"], row["address"])
            if not match:
                action, matched_name = "create", None
            elif match["interval_days"] is None:
                action, matched_name = "update", match["name"]
            else:
                action, matched_name = "note_only", match["name"]
        preview.append({
            "index": i, "name": row["name"], "phone": row["phone"], "address": row["address"],
            "action": action, "matched_client_name": matched_name,
        })
    return preview


def import_recurring_followups_csv(raw_text: str, selected_indices=None) -> dict:
    """Imports the specific CSV shape produced by the Outlook recurring-
    follow-up export (name/phone/address/notes/frequency_key/custom_amount/
    custom_unit columns) — a one-time backfill, not a general contacts
    import (see import_contact_list_file/parse_contact_import for that).

    `selected_indices`, when given, restricts the import to just those row
    indices (matching preview_recurring_followups_csv's numbering) — the
    confirm screen's per-row checkboxes. None means "import every row",
    same as before that screen existed.

    Dedup tries phone first (find_client_by_phone, same as everywhere else
    in this file), then falls back to matching a client already created by
    a prior run of this same import (see _find_recurring_import_match) —
    so re-running the same file is always safe. To avoid silently
    clobbering data Mario already entered by hand, an existing client's
    schedule/address are only filled in where they're currently
    blank/unset — the imported note is always appended regardless, and
    never overwrites a client's own name."""
    rows = _parse_recurring_import_rows(raw_text)
    if rows is None:
        return {"created": 0, "updated": 0, "skipped": 0, "errors": ["File doesn't match the expected recurring-follow-up export columns."]}

    created = updated = skipped = 0
    errors = []
    with _deferred_backup():
        for i, row in enumerate(rows):
            if selected_indices is not None and i not in selected_indices:
                skipped += 1
                continue
            name = row["name"]
            if not name:
                skipped += 1
                continue
            phone, address, note_text = row["phone"], row["address"], row["note_text"]
            frequency_key, custom_amount, custom_unit = row["frequency_key"], row["custom_amount"], row["custom_unit"]

            existing = _find_recurring_import_match(name, phone, address)
            try:
                if existing:
                    # Only fill in a schedule/address the client doesn't already
                    # have — never clobber a schedule Mario already set by hand,
                    # preset or custom alike. The imported note is added either way.
                    if existing["interval_days"] is None:
                        client = update_client(
                            existing["id"], name=existing["name"], phone=existing["phone"],
                            contact_info=existing["contact_info"], address=existing["address"] or address,
                            frequency_key=frequency_key, custom_amount=custom_amount, custom_unit=custom_unit,
                        )
                    else:
                        client = existing
                    add_note(client["id"], note_text)
                    updated += 1
                else:
                    client = create_client(
                        name=name, phone=phone, contact_info="", address=address,
                        frequency_key=frequency_key, custom_amount=custom_amount, custom_unit=custom_unit,
                    )
                    add_note(client["id"], note_text)
                    created += 1
            except DuplicatePhoneError:
                skipped += 1
            except (ValueError, TypeError) as exc:
                errors.append(f"{name}: {exc}")
                skipped += 1

    return {"created": created, "updated": updated, "skipped": skipped, "errors": errors}


def add_note(client_id, text) -> dict:
    conn = get_conn()
    created_at = _today().isoformat() + " " + _now_time()
    cur = conn.execute(
        "INSERT INTO notes (client_id, text, created_at) VALUES (?, ?, ?)",
        (client_id, text, created_at),
    )
    conn.commit()
    note = conn.execute("SELECT * FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("note added", f"{_client_name(client_id)}: {text}")
    return dict(note)


def list_notes(client_id) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM notes WHERE client_id = ? ORDER BY id DESC", (client_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_note(client_id, note_id) -> bool:
    conn = get_conn()
    saved = conn.execute(
        "SELECT * FROM notes WHERE id = ? AND client_id = ?", (note_id, client_id)
    ).fetchone()
    if saved:
        _trash_put(conn, "note", _client_name(client_id), {"note": dict(saved)})
    cur = conn.execute(
        "DELETE FROM notes WHERE id = ? AND client_id = ?", (note_id, client_id)
    )
    conn.commit()
    conn.close()
    deleted = cur.rowcount > 0
    if deleted:
        on_data_changed("note deleted", _client_name(client_id))
    return deleted


def _now_time():
    return _now().strftime("%H:%M")


EVENT_JOIN_SELECT = """
    SELECT events.*, clients.name AS client_name, clients.phone AS client_phone,
           clients.address AS client_address, clients.email AS client_email,
           contact_lists.name AS list_name
    FROM events
    LEFT JOIN clients ON clients.id = events.client_id
    LEFT JOIN contact_lists ON contact_lists.id = events.list_id
"""


def _event_to_dict(row) -> dict:
    d = dict(row)
    d["kind"] = "manual"
    d["rolls"] = bool(d.get("rolls"))
    d["done"] = bool(d.get("done_at"))
    orig = d.get("original_date")
    d["moved_from"] = orig if orig and orig != d.get("date") else None
    return d


def _next_workday(day: date, off_days: set) -> date:
    """`day` itself if it's a Monday-Friday not marked off on the Calendar,
    else the next one that is."""
    for _ in range(60):
        if day.weekday() < 5 and day.isoformat() not in off_days:
            return day
        day += timedelta(days=1)
    return day


def _clear_rolling_followups(conn, client_id, called_at: str):
    """A call (or a skip) clears every pinned follow-up for this client
    that's due today or was missed earlier -- never one still in the
    future, which Mario put on a specific later day on purpose."""
    conn.execute(
        """UPDATE events SET done_at = ? WHERE client_id = ? AND rolls = 1
           AND done_at IS NULL AND date <= ?""",
        (called_at, client_id, _today().isoformat()),
    )


def _roll_followup_events():
    """Brings pinned follow-ups up to date (see build order #242). One that
    was due on an earlier day (or today) is done if the client was called
    or skipped since it was due and since it was created; otherwise one
    from an earlier day moves to the next weekday from today (skipping
    days marked off), keeping the day it was first due in original_date.
    Run before anything reads events, so it needs no background job and
    works the same on the PC's offline copy."""
    today = _today()
    today_s = today.isoformat()
    conn = get_conn()
    try:
        rows = conn.execute(
            """SELECT id, client_id, date, original_date, created_at FROM events
               WHERE rolls = 1 AND done_at IS NULL AND client_id IS NOT NULL
                 AND (date <= ? OR original_date IS NOT NULL)""",
            (today_s,),
        ).fetchall()
        if not rows:
            return False
        try:
            off_days = {r["day"] for r in conn.execute(
                "SELECT day FROM no_work_days WHERE COALESCE(kind, 'off') = 'off' AND day >= ?", (today_s,)
            ).fetchall()}
        except sqlite3.OperationalError:
            off_days = set()
        target = _next_workday(today, off_days).isoformat()
        changed = False
        for r in rows:
            orig = r["original_date"] or r["date"]
            if r["date"] > today_s:
                # Already moved forward: keep it on the next open weekday
                # (a day marked off since then pushes it on again).
                if r["date"] != target:
                    conn.execute("UPDATE events SET date = ? WHERE id = ?", (target, r["id"]))
                    changed = True
                continue
            since = max(orig, (r["created_at"] or "")[:19])
            call = conn.execute(
                """SELECT MIN(called_at) AS at FROM call_log WHERE client_id = ?
                   AND kind IN ('call', 'skip') AND called_at >= ?""",
                (r["client_id"], since),
            ).fetchone()
            if call and call["at"]:
                conn.execute("UPDATE events SET done_at = ? WHERE id = ?", (call["at"], r["id"]))
                changed = True
            elif r["date"] < today_s and r["date"] != target:
                conn.execute(
                    "UPDATE events SET date = ?, original_date = ? WHERE id = ?", (target, orig, r["id"])
                )
                changed = True
        if changed:
            conn.commit()
        return changed
    finally:
        conn.close()


def create_event(client_id, title, date_str, time_str, notes, list_id=None, address=None,
                  meeting_type="physical", meeting_provider=None, attendee_email=None, rolls=None) -> dict:
    # Create the REAL meeting first (see build order #89) -- if this
    # raises (not connected, a real API failure), nothing gets written at
    # all, rather than saving a "virtual" event with no actual link.
    meeting_link = None
    if meeting_type == "virtual":
        meeting_link = create_virtual_meeting(meeting_provider, title, date_str, time_str, attendee_email, notes)
    else:
        meeting_provider = None

    if rolls is None:
        rolls = bool(client_id) and meeting_type != "virtual"
    rolls = 1 if (rolls and client_id) else 0
    conn = get_conn()
    cur = conn.execute(
        """INSERT INTO events (client_id, list_id, title, date, time, notes, address, created_at,
           meeting_type, meeting_provider, meeting_link, rolls) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (client_id or None, list_id or None, title, date_str, time_str or None, notes or "", address or None,
         _now().isoformat(timespec="seconds"), meeting_type, meeting_provider, meeting_link, rolls),
    )
    conn.commit()
    row = conn.execute(EVENT_JOIN_SELECT + " WHERE events.id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("event added", f"{title} ({date_str}{' ' + time_str if time_str else ''})")
    return _event_to_dict(row)


def update_event(event_id, client_id, title, date_str, time_str, notes, list_id=None, address=None,
                  meeting_type="physical", meeting_provider=None, attendee_email=None, rolls=None) -> dict:
    conn = get_conn()
    existing = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    conn.close()
    if not existing:
        return None

    # Only actually create a new real meeting if something meeting-
    # relevant changed -- re-editing an already-virtual event's notes
    # shouldn't spam a duplicate Meet/Teams event onto Mario's real
    # calendar every single save.
    meeting_link = existing["meeting_link"]
    if meeting_type == "virtual":
        needs_new_meeting = (
            existing["meeting_type"] != "virtual"
            or existing["meeting_provider"] != meeting_provider
            or existing["date"] != date_str
            or existing["time"] != time_str
            or not existing["meeting_link"]
        )
        if needs_new_meeting:
            meeting_link = create_virtual_meeting(meeting_provider, title, date_str, time_str, attendee_email, notes)
    else:
        meeting_provider = None
        meeting_link = None

    if rolls is None:
        rolls = existing["rolls"] if "rolls" in existing.keys() else 0
    rolls = 1 if (rolls and client_id) else 0
    # Picking a new day (or a different client) starts the follow-up over.
    original_date = existing["original_date"] if "original_date" in existing.keys() else None
    done_at = existing["done_at"] if "done_at" in existing.keys() else None
    if existing["date"] != date_str or (existing["client_id"] or None) != (client_id or None):
        original_date, done_at = None, None
    conn = get_conn()
    conn.execute(
        """UPDATE events SET client_id=?, list_id=?, title=?, date=?, time=?, notes=?, address=?,
           meeting_type=?, meeting_provider=?, meeting_link=?, rolls=?, original_date=?, done_at=? WHERE id=?""",
        (client_id or None, list_id or None, title, date_str, time_str or None, notes or "", address or None,
         meeting_type, meeting_provider, meeting_link, rolls, original_date, done_at, event_id),
    )
    conn.commit()
    row = conn.execute(EVENT_JOIN_SELECT + " WHERE events.id = ?", (event_id,)).fetchone()
    conn.close()
    on_data_changed("event updated", f"{title} ({date_str}{' ' + time_str if time_str else ''})")
    return _event_to_dict(row)


def delete_event(event_id):
    conn = get_conn()
    conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    conn.commit()
    conn.close()
    on_data_changed("event deleted")


def list_events_for_month(year: int, month: int) -> list:
    _roll_followup_events()
    month_start = date(year, month, 1)
    last_day = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day)
    conn = get_conn()
    rows = conn.execute(
        EVENT_JOIN_SELECT + " WHERE events.date >= ? AND events.date <= ? ORDER BY events.date, events.time",
        (month_start.isoformat(), month_end.isoformat()),
    ).fetchall()
    conn.close()
    return [_event_to_dict(r) for r in rows]


def list_events_for_date(date_str: str) -> list:
    _roll_followup_events()
    conn = get_conn()
    rows = conn.execute(
        EVENT_JOIN_SELECT + " WHERE events.date = ? ORDER BY events.time", (date_str,)
    ).fetchall()
    conn.close()
    return [_event_to_dict(r) for r in rows]


def get_today_followups() -> list:
    """Everything due for a call today: any client whose automatic follow-up
    schedule has them overdue or due today, plus any manually-added event
    dated today (whether or not it's linked to a client) — deduped so a
    client showing up both ways (e.g. a manual reminder added for a client
    who's also automatically due) only appears once, with the manual
    event's title/time/notes taking precedence since it's the more specific
    entry."""
    today_str = _today().isoformat()

    items_by_client = {}
    standalone = []

    for c in list_clients():
        if c["followup_status"] in ("overdue", "due_today"):
            items_by_client[c["id"]] = {
                "kind": "auto", "client_id": c["id"], "client_name": c["name"],
                "phone": c["phone"], "address": c["address"],
                "title": f"Follow up with {c['name']}", "time": None,
                "status": c["followup_status"], "notes": "", "event_id": None,
            }

    for e in list_events_for_date(today_str):
        if e["rolls"] and e["done"]:
            continue   # already called today
        item = {
            "kind": "manual", "client_id": e["client_id"], "client_name": e.get("client_name"),
            "phone": e.get("client_phone"), "address": e.get("address") or e.get("client_address"),
            "list_id": e["list_id"], "list_name": e.get("list_name"),
            "title": e["title"], "time": e["time"],
            "status": "manual", "notes": e.get("notes") or "", "event_id": e["id"],
            "moved_from": e.get("moved_from"),
        }
        if e["client_id"]:
            items_by_client[e["client_id"]] = item
        else:
            standalone.append(item)

    results = list(items_by_client.values()) + standalone
    results.sort(key=lambda i: (i["time"] or "99:99"))
    return results


def _format_time_spoken(hhmm: str) -> str:
    """"14:30" -> "2:30 PM" -- spoken-friendly, matches the 12-hour
    convention every other timestamp in this app already uses (see build
    order #57's formatTime12/formatNoteTime for the JS-side equivalent)."""
    h, m = (int(x) for x in hhmm.split(":"))
    period = "PM" if h >= 12 else "AM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {period}" if m else f"{h12} {period}"


def _ordinal(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def get_morning_briefing_text() -> str:
    """Composes the spoken morning briefing (see build order #75) -- read
    aloud client-side via the browser's own text-to-speech the instant
    Mario opens the app from the morning push notification. Plain English,
    first name only ("Mario," not "Mr. Bengochea") -- both the hyphenated
    phonetic respelling (build order #75) and routing the surname through
    a real Spanish voice (build order #79) were tried and neither reliably
    pronounced it right across Mario's actual devices/voices, so per his
    explicit ask this drops the surname entirely rather than keep guessing.
    States time, then day, then month/date, then the follow-up/meeting
    counts, in that exact order (Mario's explicit ordering request)."""
    todays = get_today_followups()
    count = len(todays)

    meetings = [i for i in todays if i["kind"] == "manual" and i.get("time") and i.get("address")]
    meetings.sort(key=lambda i: i["time"])

    now = _now()
    time_part = _format_time_spoken(now.strftime("%H:%M"))
    date_part = f"{now.strftime('%A')}, {now.strftime('%B')} {_ordinal(now.day)}"

    if count == 0:
        followup_part = "you have no follow-ups"
    elif count == 1:
        followup_part = "you have 1 follow-up"
    else:
        followup_part = f"you have {count} follow-ups"

    if not meetings:
        meeting_part = ""
    else:
        phrases = []
        for m in meetings:
            who = m.get("client_name") or m.get("list_name") or m["title"]
            phrases.append(f"at {_format_time_spoken(m['time'])} with {who} at {m['address']}")
        if len(phrases) == 1:
            meeting_part = f", and a meeting {phrases[0]}"
        else:
            meeting_part = ", and meetings " + "; and ".join(phrases)

    goal_part = ""
    try:
        goal = get_call_goal_status()
        if goal["today_off"] == "Weekend":
            goal_part = " It's the weekend, so there's no call goal."
        elif goal["today_off"]:
            goal_part = " Today is marked as a day off, so there's no call goal."
        elif goal["started"]:
            goal_part = f" Your call goal today is {goal['required_today']} calls"
            if goal.get("today_half"):
                goal_part += " (it's a half day)"
            goal_part += f", including {goal['backlog']} stacked from earlier days." if goal["backlog"] else "."
        if goal["streak"]["current"] > 0:
            goal_part += f" You're on a {goal['streak']['current']}-day streak."
    except Exception:
        pass
    return f"Good morning, Mario. It's {time_part}, {date_part}. Today, {followup_part}{meeting_part}.{goal_part}"


def get_calendar_events(year: int, month: int) -> list:
    """Computes every follow-up occurrence (past-completed, next-due, and
    indefinitely-recurring future ones) that falls within the given month,
    from each client's stored (next_followup_date, interval_days) anchor —
    no per-occurrence rows are stored, so this works forever without
    unbounded storage."""
    month_start = date(year, month, 1)
    last_day = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day)
    today = _today()

    conn = get_conn()
    clients = conn.execute(
        "SELECT * FROM clients WHERE interval_days IS NOT NULL AND next_followup_date IS NOT NULL"
    ).fetchall()
    contact_lists = conn.execute(
        "SELECT * FROM contact_lists WHERE interval_days IS NOT NULL AND next_call_date IS NOT NULL"
    ).fetchall()
    conn.close()

    events = []
    for c in clients:
        interval = c["interval_days"]
        anchor = date.fromisoformat(c["next_followup_date"])
        created = date.fromisoformat(c["created_at"])

        # Walk backward from the anchor for already-completed occurrences.
        # The creation date itself is excluded unless it happens to *be*
        # the anchor — otherwise a brand-new client shows a phantom
        # "completed" follow-up on the day they were simply added.
        d = anchor
        while d >= created:
            if (d == anchor or d > created) and month_start <= d <= month_end:
                if d == anchor:
                    status = "overdue" if anchor < today else ("due_today" if anchor == today else "next_due")
                else:
                    status = "completed"
                events.append({
                    "kind": "auto", "client_id": c["id"], "client_name": c["name"],
                    "date": d.isoformat(), "status": status,
                    "event_id": None, "title": None, "time": None, "notes": None,
                })
            d -= timedelta(days=interval)

        # Walk forward from the anchor for indefinitely-recurring future ones.
        d = anchor + timedelta(days=interval)
        while d <= month_end:
            events.append({
                "kind": "auto", "client_id": c["id"], "client_name": c["name"],
                "date": d.isoformat(), "status": "upcoming",
                "event_id": None, "title": None, "time": None, "notes": None,
            })
            d += timedelta(days=interval)

    # Contact List call rounds — same walk-backward/forward math as an
    # individual client's follow-up, but anchored on the list's own shared
    # next_call_date/interval_days rather than any one client's schedule.
    for l in contact_lists:
        interval = l["interval_days"]
        anchor = date.fromisoformat(l["next_call_date"])
        created = date.fromisoformat(l["created_at"])

        d = anchor
        while d >= created:
            if (d == anchor or d > created) and month_start <= d <= month_end:
                if d == anchor:
                    status = "overdue" if anchor < today else ("due_today" if anchor == today else "next_due")
                else:
                    status = "completed"
                events.append({
                    "kind": "list", "list_id": l["id"], "list_name": l["name"],
                    "date": d.isoformat(), "status": status,
                    "event_id": None, "title": None, "time": None, "notes": None,
                })
            d -= timedelta(days=interval)

        d = anchor + timedelta(days=interval)
        while d <= month_end:
            events.append({
                "kind": "list", "list_id": l["id"], "list_name": l["name"],
                "date": d.isoformat(), "status": "upcoming",
                "event_id": None, "title": None, "time": None, "notes": None,
            })
            d += timedelta(days=interval)

    # Manually-added events (the "click a day to add an event" feature) are
    # merged in alongside the automatic occurrences above, not stored as
    # part of the recurring schedule math.
    for e in list_events_for_month(year, month):
        events.append({
            "kind": "manual", "event_id": e["id"],
            "client_id": e["client_id"], "client_name": e.get("client_name"),
            "client_email": e.get("client_email"),
            "list_id": e["list_id"], "list_name": e.get("list_name"),
            "date": e["date"], "time": e["time"], "title": e["title"],
            "notes": e.get("notes") or "", "status": "manual",
            "address": e.get("address"),
            "meeting_type": e.get("meeting_type"), "meeting_provider": e.get("meeting_provider"),
            "meeting_link": e.get("meeting_link"),
            "rolls": e["rolls"], "done": e["done"], "moved_from": e.get("moved_from"),
        })

    events.sort(key=lambda e: (e["date"], e.get("time") or ""))
    return events


# ===================== Transaction Manager =====================
# Four fixed transaction types (not a user-editable list — only the
# required-document checklist per type is editable). Kept as a plain tuple
# of (key, label) rather than a DB table since Mario asked to customize the
# document checklist, not add arbitrary new transaction types.
TRANSACTION_TYPES = [
    ("listing", "Listing"),
    ("rental_listing", "Rental Listing"),
    ("buyer_representation", "Buyer Representation"),
    ("rental", "Rental"),
]
TRANSACTION_TYPE_KEYS = {k for k, _ in TRANSACTION_TYPES}
TRANSACTION_STATUSES = {"active", "under_contract", "closed"}

# Who Mario represents is fully determined by which of the four fixed
# transaction types he picks (see build order #117) -- a Listing/Rental
# Listing is always the LISTING side (seller/landlord), a Buyer
# Representation/Rental is always the side being placed (buyer/tenant).
# Kept as its own mapping (not re-derived ad hoc wherever it's needed) so
# a transaction's `represented_as` and its `transaction_type` can never
# silently disagree.
TRANSACTION_TYPE_REPRESENTED_AS = {
    "listing": "seller",
    "rental_listing": "landlord",
    "buyer_representation": "buyer",
    "rental": "tenant",
}


def _store_upload(file_storage, dest_dir: Path) -> tuple:
    """Saves an uploaded file under a collision-safe generated name, keeping
    the original filename separately for display/download. Returns
    (stored_filename, original_name)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    original_name = file_storage.filename or "document"
    safe = secure_filename(original_name) or "document"
    stored = f"{uuid.uuid4().hex[:12]}_{safe}"
    file_storage.save(dest_dir / stored)
    return stored, original_name


def _copy_stored_file(src_dir: Path, src_stored_filename: str, dest_dir: Path) -> str:
    """Copies an already-stored upload (e.g. a transaction's signed
    document) into a different destination dir under a fresh collision-safe
    name -- used to carry the offer contract into a commission entry's own
    attachment (see build order #108) without disturbing the original file
    in its original location. Returns the new stored filename; the caller
    already has the real original_name to keep tracking separately."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(src_stored_filename).suffix
    new_stored = f"{uuid.uuid4().hex[:12]}{ext}"
    shutil.copy2(src_dir / src_stored_filename, dest_dir / new_stored)
    return new_stored


def _delete_stored_file(dest_dir: Path, stored_filename):
    if not stored_filename:
        return
    try:
        (dest_dir / stored_filename).unlink(missing_ok=True)
    except OSError:
        pass


# ---- Document type checklists (shared per transaction type) ----

def list_document_types(transaction_type: str) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM document_types WHERE transaction_type = ? ORDER BY sort_order, id",
        (transaction_type,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_document_type(document_type_id: int) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_transaction_document(transaction_document_id: int) -> dict:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM transaction_documents WHERE id = ?", (transaction_document_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def add_document_type(transaction_type: str, name: str) -> dict:
    conn = get_conn()
    max_order = conn.execute(
        "SELECT COALESCE(MAX(sort_order), -1) AS m FROM document_types WHERE transaction_type = ?",
        (transaction_type,),
    ).fetchone()["m"]
    now = _now().isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO document_types (transaction_type, name, sort_order, created_at) VALUES (?, ?, ?, ?)",
        (transaction_type, name, max_order + 1, now),
    )
    new_doc_type_id = cur.lastrowid
    # A transaction created while this type's checklist was still totally
    # empty (only "Listing" is pre-seeded with any default documents --
    # Buyer Representation/Rental/Rental Listing all start with zero, so
    # this is guaranteed to happen the first time Mario creates one of
    # those before customizing its checklist, see build order #117)
    # snapshotted an empty document list at creation time — the existing
    # "editing a checklist afterward never changes an already-populated
    # transaction" guarantee only makes sense once there's something there
    # to preserve. Backfill this new document onto every transaction of
    # this type that STILL has zero documents (nothing to lose or
    # overwrite there); a transaction that already has at least one row is
    # left completely alone, exactly as before.
    empty_txn_ids = [
        r["id"] for r in conn.execute(
            "SELECT t.id FROM transactions t WHERE t.transaction_type = ? "
            "AND NOT EXISTS (SELECT 1 FROM transaction_documents WHERE transaction_id = t.id)",
            (transaction_type,),
        ).fetchall()
    ]
    for txn_id in empty_txn_ids:
        conn.execute(
            "INSERT INTO transaction_documents (transaction_id, document_type_id, name, sort_order, is_offer_contract) "
            "VALUES (?, ?, ?, 0, 0)",
            (txn_id, new_doc_type_id, name),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM document_types WHERE id = ?", (new_doc_type_id,)).fetchone()
    conn.close()
    on_data_changed("document type added")
    return dict(row)


def reorder_document_types(transaction_type: str, ordered_ids: list) -> list:
    """Persists a new sort_order for a type's checklist from a drag-reorder
    in the UI. Only touches rows that actually belong to transaction_type,
    so a stale/foreign id in the list can't reorder or affect anything
    else. Existing transactions already snapshotted their own row order at
    creation time and are unaffected either way."""
    conn = get_conn()
    valid_ids = {
        r["id"] for r in conn.execute(
            "SELECT id FROM document_types WHERE transaction_type = ?", (transaction_type,)
        ).fetchall()
    }
    for i, doc_id in enumerate(ordered_ids):
        if doc_id in valid_ids:
            conn.execute("UPDATE document_types SET sort_order = ? WHERE id = ?", (i, doc_id))
    conn.commit()
    conn.close()
    on_data_changed("document checklist reordered")
    return list_document_types(transaction_type)


def delete_document_type(document_type_id: int):
    """Removes a document from a type's checklist — only affects NEW
    transactions created after this point. Existing transactions keep their
    own snapshotted row (name + any signed upload) regardless, since
    transaction_documents.document_type_id is ON DELETE SET NULL rather than
    CASCADE — the row just loses its link to a (now-gone) shared template."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    if row:
        _delete_stored_file(TEMPLATES_DIR, row["template_filename"])
    conn.execute("DELETE FROM document_types WHERE id = ?", (document_type_id,))
    conn.commit()
    conn.close()
    on_data_changed("document type removed")
    _instant_document_mirror()


def set_document_type_template(document_type_id: int, file_storage) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    if not row:
        conn.close()
        return None
    _delete_stored_file(TEMPLATES_DIR, row["template_filename"])
    stored, original = _store_upload(file_storage, TEMPLATES_DIR)
    conn.execute(
        "UPDATE document_types SET template_filename = ?, template_original_name = ? WHERE id = ?",
        (stored, original, document_type_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    conn.close()
    on_data_changed("document template uploaded")
    _instant_document_mirror()
    return dict(updated)


def remove_document_type_template(document_type_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    if row:
        _delete_stored_file(TEMPLATES_DIR, row["template_filename"])
        conn.execute(
            "UPDATE document_types SET template_filename = NULL, template_original_name = NULL WHERE id = ?",
            (document_type_id,),
        )
        conn.commit()
    conn.close()
    on_data_changed("document template removed")
    _instant_document_mirror()


def set_document_type_contract_flag(document_type_id: int, is_contract: bool) -> dict:
    """Marks (or clears) which document in a transaction type's checklist is
    the actual offer/purchase contract -- see build order #108. Setting one
    document's flag on always clears every OTHER document of the SAME
    transaction_type first, so at most one is ever flagged per type (Mario
    marks it once in Manage Document Checklists; this is what
    update_transaction()'s auto-close logic later reads to find the signed
    contract to carry into the auto-created commission entry)."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    if not row:
        conn.close()
        return None
    if is_contract:
        conn.execute(
            "UPDATE document_types SET is_offer_contract = 0 WHERE transaction_type = ? AND id != ?",
            (row["transaction_type"], document_type_id),
        )
    conn.execute(
        "UPDATE document_types SET is_offer_contract = ? WHERE id = ?",
        (1 if is_contract else 0, document_type_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM document_types WHERE id = ?", (document_type_id,)).fetchone()
    conn.close()
    on_data_changed("document checklist updated")
    return dict(updated)


# ---- Transactions ----

def _transaction_to_dict(row, documents=None) -> dict:
    d = dict(row)
    if documents is not None:
        d["documents"] = documents
        d["total_docs"] = len(documents)
        d["signed_docs"] = sum(1 for doc in documents if doc["signed_filename"])
    return d


TRANSACTION_FOLDERS = {"active", "closings", "archive"}


def list_transactions(folder: str = "active") -> list:
    """Lists transactions filed in the given folder. 'active' is the default
    working list; 'closings' and 'archive' are two separate, explicit places
    to file a transaction away (see set_transaction_folder())."""
    if folder not in TRANSACTION_FOLDERS:
        folder = "active"
    conn = get_conn()
    txns = conn.execute(
        "SELECT * FROM transactions WHERE folder = ? ORDER BY created_at DESC, id DESC",
        (folder,),
    ).fetchall()
    result = []
    for t in txns:
        docs = conn.execute(
            "SELECT * FROM transaction_documents WHERE transaction_id = ? ORDER BY sort_order, id",
            (t["id"],),
        ).fetchall()
        result.append(_transaction_to_dict(t, [dict(d) for d in docs]))
    conn.close()
    return result


def create_transaction(transaction_type: str, title: str) -> dict:
    """Creates a transaction and snapshots the type's CURRENT document
    checklist into its own independent rows — later edits to the type's
    checklist (add/remove/rename) never retroactively change an already-
    created transaction, so an uploaded signed document is never orphaned
    by someone editing the shared template afterward. `represented_as`
    (seller/buyer/landlord/tenant) used to be its own mandatory field on
    the "+ New Transaction" form, alongside Transaction Type — Mario
    pointed out that was redundant, since URTO's four fixed transaction
    types already map 1:1 onto who's being represented (see build order
    #117), so it's now derived automatically via
    `TRANSACTION_TYPE_REPRESENTED_AS` and carries through the same way as
    before into the commission entry auto-created when this transaction is
    later marked Closed."""
    represented_as = TRANSACTION_TYPE_REPRESENTED_AS.get(transaction_type, "seller")
    conn = get_conn()
    now = _now().isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO transactions (transaction_type, title, status, represented_as, created_at) "
        "VALUES (?, ?, 'active', ?, ?)",
        (transaction_type, title, represented_as, now),
    )
    txn_id = cur.lastrowid

    doc_types = conn.execute(
        "SELECT * FROM document_types WHERE transaction_type = ? ORDER BY sort_order, id",
        (transaction_type,),
    ).fetchall()
    for i, dt in enumerate(doc_types):
        conn.execute(
            "INSERT INTO transaction_documents (transaction_id, document_type_id, name, sort_order, is_offer_contract) "
            "VALUES (?, ?, ?, ?, ?)",
            (txn_id, dt["id"], dt["name"], i, dt["is_offer_contract"]),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    docs = conn.execute(
        "SELECT * FROM transaction_documents WHERE transaction_id = ? ORDER BY sort_order, id", (txn_id,)
    ).fetchall()
    conn.close()
    on_data_changed("transaction created", row["title"] if row else "")
    _instant_document_mirror()
    return _transaction_to_dict(row, [dict(d) for d in docs])


# Joins each transaction_document row with its (possibly still-linked)
# document_type, so the transaction detail view can show the shared
# template's filename without the transaction owning its own copy.
TXN_DOC_JOIN_SELECT = """
    SELECT transaction_documents.*,
           document_types.template_filename AS template_filename,
           document_types.template_original_name AS template_original_name
    FROM transaction_documents
    LEFT JOIN document_types ON document_types.id = transaction_documents.document_type_id
"""


def get_transaction(transaction_id: int) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
    if not row:
        conn.close()
        return None
    docs = conn.execute(
        TXN_DOC_JOIN_SELECT + " WHERE transaction_documents.transaction_id = ? ORDER BY transaction_documents.sort_order, transaction_documents.id",
        (transaction_id,),
    ).fetchall()
    # Self-healing backfill (see build order #117/#119): a transaction
    # created while its type's checklist was still empty has zero rows
    # here, and build order #117's backfill in `add_document_type()` only
    # catches documents added AFTER that fix shipped -- a document that
    # was already sitting in the checklist from before (Mario's real case:
    # "Purchase Contract" already existed on Buyer Representation, so
    # nothing ever called `add_document_type()` again to trigger the old
    # backfill) left an already-empty transaction stuck showing "no
    # required documents defined" forever, with no future event that would
    # ever fix it. Snapshotting here, on every read of a still-empty
    # transaction, closes that gap regardless of when/how the checklist
    # came to have documents -- exactly the same "nothing to lose or
    # overwrite" case #117 already established (a transaction with even
    # one existing document row is still never touched).
    if not docs:
        current_types = conn.execute(
            "SELECT * FROM document_types WHERE transaction_type = ? ORDER BY sort_order, id",
            (row["transaction_type"],),
        ).fetchall()
        if current_types:
            for i, dt in enumerate(current_types):
                conn.execute(
                    "INSERT INTO transaction_documents (transaction_id, document_type_id, name, sort_order, is_offer_contract) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (transaction_id, dt["id"], dt["name"], i, dt["is_offer_contract"]),
                )
            conn.commit()
            docs = conn.execute(
                TXN_DOC_JOIN_SELECT + " WHERE transaction_documents.transaction_id = ? ORDER BY transaction_documents.sort_order, transaction_documents.id",
                (transaction_id,),
            ).fetchall()
            conn.close()
            on_data_changed("document checklist backfilled onto existing transaction")
            return _transaction_to_dict(row, [dict(d) for d in docs])
    conn.close()
    return _transaction_to_dict(row, [dict(d) for d in docs])


def update_transaction(transaction_id: int, title: str, status: str,
                        sale_price: float = None, commission_rate: float = None,
                        represented_as: str = None, closing_date: str = None) -> dict:
    conn = get_conn()
    existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
    if not existing:
        conn.close()
        return None
    if represented_as is not None and represented_as not in _REPRESENTED_AS_VALUES:
        represented_as = existing["represented_as"]
    final_represented_as = represented_as if represented_as is not None else existing["represented_as"]
    # `closing_date` follows the same None-vs-empty-string convention as
    # the optional Commission Tracker deal-detail fields (see
    # `update_commission_entry()`'s docstring): omitting it (None) leaves
    # whatever's already on the row alone -- what `_finalize_closing()`
    # below relies on to flip status without disturbing the date that
    # triggered it -- while an explicit empty string clears it. Unlike
    # sale_price/commission_rate (which can only ever be changed, never
    # cleared, an accepted existing limitation), a cleared closing_date is
    # a real, meaningful state: the whole auto-close/celebration feature
    # (build order #121) is simply off for a transaction with none set.
    if closing_date is None:
        final_closing_date = existing["closing_date"]
    elif closing_date == "":
        final_closing_date = None
    else:
        final_closing_date = closing_date
    # Changing (or clearing) the closing date invalidates any past
    # celebratory push for whatever used to be there -- re-arm
    # closing_notified so a freshly-picked date can still notify. Left
    # untouched when the date isn't actually changing (e.g. a plain status
    # click, or `_finalize_closing()`'s own close-without-touching-date
    # call), so the once-ever guarantee isn't reset by unrelated saves.
    closing_notified = existing["closing_notified"]
    if final_closing_date != existing["closing_date"]:
        closing_notified = 0
    conn.execute(
        "UPDATE transactions SET title = ?, status = ?, sale_price = ?, commission_rate = ?, "
        "represented_as = ?, closing_date = ?, closing_notified = ? WHERE id = ?",
        (
            title,
            status,
            sale_price if sale_price is not None else existing["sale_price"],
            commission_rate if commission_rate is not None else existing["commission_rate"],
            final_represented_as,
            final_closing_date,
            closing_notified,
            transaction_id,
        ),
    )
    conn.commit()
    conn.close()
    on_data_changed("transaction updated")

    # Auto-add to the Commission Tracker the moment a transaction actually
    # BECOMES closed (a real status transition, not just re-saving an
    # already-closed transaction's title) -- and only ever once per
    # transaction, ever, even across a later reopen+re-close, since a
    # second check here confirms no auto-added entry already references
    # this transaction_id. A closed deal always gets added to the lifetime
    # list even if sale price/commission rate were never filled in -- with
    # a $0 amount and a clear note -- rather than silently vanishing from
    # Mario's income history just because a field was left blank.
    if status == "closed" and existing["status"] != "closed":
        conn2 = get_conn()
        already = conn2.execute(
            "SELECT 1 FROM commission_entries WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()
        conn2.close()
        if not already:
            final_sale_price = sale_price if sale_price is not None else existing["sale_price"]
            final_rate = commission_rate if commission_rate is not None else existing["commission_rate"]
            split_pct = get_commission_settings()["default_split_pct"]
            if final_sale_price and final_rate:
                amount = final_sale_price * (final_rate / 100) * (split_pct / 100)
                description = ""
            else:
                amount = 0.0
                description = "Sale price/commission rate weren't set when this closed — edit this entry to add the real amount."
            new_entry = create_commission_entry(
                title=title, description=description, amount=amount, split_pct=split_pct,
                closed_date=_today().isoformat(), transaction_id=transaction_id,
                represented_as=final_represented_as, sale_price=final_sale_price,
            )
            # Carry the offer contract straight into the new commission
            # entry's own attachment, if the transaction has one flagged
            # (Manage Document Checklists' "This is the offer contract"
            # toggle -- see build order #108) AND it actually has a signed
            # copy uploaded. A flagged-but-still-blank contract document is
            # correctly left alone here -- nothing to copy yet.
            conn3 = get_conn()
            contract_doc = conn3.execute(
                "SELECT * FROM transaction_documents WHERE transaction_id = ? "
                "AND is_offer_contract = 1 AND signed_filename IS NOT NULL",
                (transaction_id,),
            ).fetchone()
            if contract_doc:
                new_stored = _copy_stored_file(SIGNED_DIR, contract_doc["signed_filename"], COMMISSION_FILES_DIR)
                conn3.execute(
                    "UPDATE commission_entries SET file_filename = ?, file_original_name = ? WHERE id = ?",
                    (new_stored, contract_doc["signed_original_name"], new_entry["id"]),
                )
                conn3.commit()
            conn3.close()
            if contract_doc:
                on_data_changed("commission entry file updated")
                _instant_document_mirror()
    return get_transaction(transaction_id)


# ===================== Closing-date auto-close + celebration (build order #121) =====================
# Mario: give me a closing date field so a transaction automatically moves
# to Closed and I get a celebratory push, both at 8:30 PM Miami time on the
# actual closing date (not the instant the date starts, i.e. midnight).
# `mark_closing_notified()`/`closing_notified` is what makes the push a true
# once-ever event, persisted rather than in-memory so it survives a Render
# redeploy without either re-firing or silently disappearing.

def mark_closing_notified(transaction_id: int):
    conn = get_conn()
    conn.execute("UPDATE transactions SET closing_notified = 1 WHERE id = ?", (transaction_id,))
    conn.commit()
    conn.close()


def _finalize_closing(transaction_id: int):
    """Closes the transaction if it isn't already (reusing every normal
    closed-transition side effect via update_transaction() -- the auto
    commission entry, the offer-contract copy, etc.) and marks its closing
    notification handled either way. Deliberately does not touch
    closing_date itself (leaves update_transaction()'s closing_date=None
    default alone) -- a manual status change back to Closed later, or a
    reopen/re-close cycle, must never accidentally re-arm or disturb the
    date that drove this."""
    existing = get_transaction(transaction_id)
    if not existing:
        return
    if existing["status"] != "closed":
        update_transaction(transaction_id, existing["title"], "closed")
    mark_closing_notified(transaction_id)


def _ordinal_word(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def get_closing_ordinal(transaction_id: int, closing_date_iso: str) -> int:
    """This transaction's 1-indexed position among EVERY closing Mario has
    on record in the same calendar year, ordered by date.

    A closing can live in two places: the Commission Tracker (every closed
    deal, including ones backfilled by hand that never went through
    Transaction Manager) and Transaction Manager's own closing_date. The
    old version counted only transactions with a closing_date -- which
    ignored every closing recorded in the Commission Tracker, so a real 5th
    closing of the year was announced as the 1st (Mario, from his lock
    screen). Now both sources are merged, de-duplicated so a transaction and
    the commission entry it auto-created count once (keyed by the
    transaction id, dated by the transaction's own closing_date when it has
    one). Other closings on the same day count as before this one."""
    year = closing_date_iso[:4]
    conn = get_conn()
    events = {}
    for r in conn.execute(
        "SELECT id, closed_date, transaction_id FROM commission_entries "
        "WHERE closed_date IS NOT NULL AND substr(closed_date, 1, 4) = ?",
        (year,),
    ).fetchall():
        key = ("t", r["transaction_id"]) if r["transaction_id"] else ("c", r["id"])
        events[key] = r["closed_date"][:10]
    for r in conn.execute(
        "SELECT id, closing_date FROM transactions "
        "WHERE closing_date IS NOT NULL AND substr(closing_date, 1, 4) = ?",
        (year,),
    ).fetchall():
        events[("t", r["id"])] = r["closing_date"][:10]
    conn.close()
    events[("t", transaction_id)] = closing_date_iso[:10]
    me = ("t", transaction_id)
    return 1 + sum(1 for k, d in events.items() if k != me and d <= closing_date_iso[:10])


def get_closing_celebration_message(transaction: dict) -> str:
    closing_date = transaction["closing_date"]
    ordinal = get_closing_ordinal(transaction["id"], closing_date)
    year = closing_date[:4]
    return (
        f"🎉 Congratulations on closing {transaction['title']}! "
        f"This is your {_ordinal_word(ordinal)} closing of {year}."
    )


def process_due_closings() -> list:
    """Runs both halves of the closing-date feature on every watcher tick
    (see hosted_app.py's `_closing_watcher`). Returns a list of
    {"transaction": ..., "message": ...} for anything that should get a
    celebratory push sent for it right now -- crm.py has no push-sending
    capability of its own (that lives in hosted_app.py), so the caller is
    responsible for actually sending each message and nothing else.

    Two categories, deliberately handled differently:
    - A closing_date already BEFORE today that was never processed (e.g.
      entered after the fact, or the server was down straight through its
      own 8:30 PM window on the real day) is closed out silently, with NO
      celebratory push -- there's no honest "closing day at 8:30 PM" moment
      left for it.
    - A closing_date of exactly today is only processed once it's
      actually 8:30 PM Miami time or later (Mario's explicit ask: the
      transaction moves to Closed and celebrates AT 8:30 PM on the day of
      the closing, not at midnight the instant the date starts) -- and
      only these get a celebratory push returned.
    """
    today_iso = _today().isoformat()
    conn = get_conn()
    stale_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE closing_date IS NOT NULL "
        "AND closing_date < ? AND closing_notified = 0", (today_iso,),
    ).fetchall()]
    conn.close()
    for txn_id in stale_ids:
        _finalize_closing(txn_id)

    to_celebrate = []
    _n = _now()
    if (_n.hour, _n.minute) >= (20, 30):
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM transactions WHERE closing_date = ? AND closing_notified = 0",
            (today_iso,),
        ).fetchall()
        conn.close()
        for row in rows:
            txn = dict(row)
            message = get_closing_celebration_message(txn)
            _finalize_closing(txn["id"])
            to_celebrate.append({"transaction": txn, "message": message})
    return to_celebrate


def set_transaction_folder(transaction_id: int, folder: str) -> dict:
    """Files a transaction into 'active', 'closings', or 'archive' — a
    reversible way to put a transaction away (or bring it back) without
    deleting it. Nothing else about the transaction changes."""
    if folder not in TRANSACTION_FOLDERS:
        return None
    conn = get_conn()
    existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
    if not existing:
        conn.close()
        return None
    conn.execute(
        "UPDATE transactions SET folder = ? WHERE id = ?",
        (folder, transaction_id),
    )
    conn.commit()
    conn.close()
    on_data_changed(f"transaction moved to {folder}")
    return get_transaction(transaction_id)


def delete_transaction(transaction_id: int):
    conn = get_conn()
    docs = conn.execute(
        "SELECT * FROM transaction_documents WHERE transaction_id = ?", (transaction_id,)
    ).fetchall()
    for d in docs:
        _delete_stored_file(SIGNED_DIR, d["signed_filename"])
    conn.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))  # cascades transaction_documents
    conn.commit()
    conn.close()
    on_data_changed("transaction deleted")
    _instant_document_mirror()


def upload_signed_document(transaction_document_id: int, file_storage) -> dict:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM transaction_documents WHERE id = ?", (transaction_document_id,)
    ).fetchone()
    if not row:
        conn.close()
        return None
    _delete_stored_file(SIGNED_DIR, row["signed_filename"])
    stored, original = _store_upload(file_storage, SIGNED_DIR)
    now = _now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE transaction_documents SET signed_filename = ?, signed_original_name = ?, signed_at = ? WHERE id = ?",
        (stored, original, now, transaction_document_id),
    )
    conn.commit()
    updated = conn.execute(
        TXN_DOC_JOIN_SELECT + " WHERE transaction_documents.id = ?", (transaction_document_id,)
    ).fetchone()
    conn.close()
    on_data_changed("signed document uploaded")
    _instant_document_mirror()
    return dict(updated)


def remove_signed_document(transaction_document_id: int) -> dict:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM transaction_documents WHERE id = ?", (transaction_document_id,)
    ).fetchone()
    if not row:
        conn.close()
        return None
    _delete_stored_file(SIGNED_DIR, row["signed_filename"])
    conn.execute(
        "UPDATE transaction_documents SET signed_filename = NULL, signed_original_name = NULL, signed_at = NULL WHERE id = ?",
        (transaction_document_id,),
    )
    conn.commit()
    updated = conn.execute(
        TXN_DOC_JOIN_SELECT + " WHERE transaction_documents.id = ?", (transaction_document_id,)
    ).fetchone()
    conn.close()
    on_data_changed("signed document removed")
    _instant_document_mirror()
    return dict(updated)


# ---- Follow-up text presets ----
# Reusable preset messages for the "Follow-up Text" button (client detail
# view + Dialer) — opens an sms: link pre-filled with the chosen client's
# phone number and either a preset or a custom-typed message. No telephony
# account/cost involved: this just hands off to whatever the OS/Phone Link
# already has registered for sms: links (Mario confirmed Phone Link handles
# real sending for his iPhone over Bluetooth).

def list_text_presets() -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM text_presets ORDER BY sort_order, id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_text_preset(text: str) -> dict:
    conn = get_conn()
    max_order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) AS m FROM text_presets").fetchone()["m"]
    now = _now().isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO text_presets (text, sort_order, created_at) VALUES (?, ?, ?)",
        (text, max_order + 1, now),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM text_presets WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("text preset added")
    return dict(row)


def delete_text_preset(preset_id: int):
    conn = get_conn()
    conn.execute("DELETE FROM text_presets WHERE id = ?", (preset_id,))
    conn.commit()
    conn.close()
    on_data_changed("text preset removed")


# ---- Message sequences (build order #194) ----
# Mario: re-sending message 1 to someone who already got it "looks robotic."
# A sequence is an ordered list of texts; the send log remembers, per phone
# number (or CRM client), how far down the sequence each person is, so the
# Dialer's "Send Next Text" picks the next message automatically.

def _clean_steps_es(steps_es, count: int) -> list:
    """Spanish versions, one per English message (blank = not written)."""
    vals = steps_es if isinstance(steps_es, list) else []
    vals = [str(t or "").strip() for t in vals][:count]
    return vals + [""] * (count - len(vals))


def _sequence_dict(row) -> dict:
    d = dict(row)
    for key in ("steps", "steps_es"):
        try:
            d[key] = json.loads(d.get(key) or "[]")
        except ValueError:
            d[key] = []
    d["steps_es"] = _clean_steps_es(d["steps_es"], len(d["steps"]))
    d["has_spanish"] = any(d["steps_es"])
    return d


def list_text_sequences() -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM text_sequences ORDER BY id").fetchall()
    counts = {r["sequence_id"]: r["n"] for r in conn.execute(
        "SELECT sequence_id, COUNT(DISTINCT phone_key) AS n FROM text_sequence_sends GROUP BY sequence_id")}
    conn.close()
    out = []
    for r in rows:
        d = _sequence_dict(r)
        d["people_texted"] = counts.get(d["id"], 0)
        out.append(d)
    return out


def get_text_sequence(sequence_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM text_sequences WHERE id = ?", (sequence_id,)).fetchone()
    conn.close()
    return _sequence_dict(row) if row else None


def _clean_sequence_pairs(steps, steps_es):
    """Drop messages blank in BOTH languages, keeping each English message
    paired with its own Spanish version."""
    if not isinstance(steps, list):
        raise ValueError("Steps must be a list of messages.")
    es = steps_es if isinstance(steps_es, list) else []
    pairs = []
    for i, t in enumerate(steps):
        en = str(t or "").strip()
        sp = str(es[i] if i < len(es) else "").strip()
        if en or sp:
            if not en:
                raise ValueError(f"Message {len(pairs) + 1} has a Spanish version but no English one.")
            pairs.append((en, sp))
    if not pairs:
        raise ValueError("Add at least one message to the sequence.")
    return [p[0] for p in pairs], [p[1] for p in pairs]


def create_text_sequence(name: str, steps, steps_es=None) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the sequence a name.")
    steps, steps_es = _clean_sequence_pairs(steps, steps_es)
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO text_sequences (name, steps, steps_es, created_at) VALUES (?, ?, ?, ?)",
        (name, json.dumps(steps), json.dumps(steps_es), _now().isoformat(timespec="seconds")),
    )
    conn.commit()
    new_id = cur.lastrowid
    conn.close()
    on_data_changed("text sequence added", name)
    return get_text_sequence(new_id)


def update_text_sequence(sequence_id: int, name: str, steps, steps_es=None) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the sequence a name.")
    steps, steps_es = _clean_sequence_pairs(steps, steps_es)
    conn = get_conn()
    cur = conn.execute("UPDATE text_sequences SET name = ?, steps = ?, steps_es = ? WHERE id = ?",
                       (name, json.dumps(steps), json.dumps(steps_es), sequence_id))
    conn.commit()
    conn.close()
    if not cur.rowcount:
        raise LookupError("That sequence no longer exists.")
    on_data_changed("text sequence updated", name)
    return get_text_sequence(sequence_id)


def delete_text_sequence(sequence_id: int):
    seq = get_text_sequence(sequence_id)
    conn = get_conn()
    conn.execute("DELETE FROM text_sequence_sends WHERE sequence_id = ?", (sequence_id,))
    conn.execute("DELETE FROM text_sequences WHERE id = ?", (sequence_id,))
    conn.commit()
    conn.close()
    on_data_changed("text sequence removed", seq["name"] if seq else "")


def _sequence_send_filter(phone, client_id):
    """SQL fragment + params matching this person's sends: the same phone
    number (any formatting) or, when known, the same CRM client."""
    key = _normalize_phone_key(phone)
    clauses, params = [], []
    if key:
        clauses.append("phone_key = ?")
        params.append(key)
    if client_id:
        clauses.append("client_id = ?")
        params.append(int(client_id))
    if not clauses:
        return None, []
    return "(" + " OR ".join(clauses) + ")", params


def get_sequence_progress(sequence_id: int, phone: str, client_id=None) -> dict:
    """Where this person is in the sequence: how many messages they've been
    sent, the next message's index and raw text, and whether every message
    has already gone out (`done` -- the next send would repeat the last one)."""
    seq = get_text_sequence(sequence_id)
    if not seq:
        raise LookupError("That sequence no longer exists.")
    steps = seq["steps"]
    where, params = _sequence_send_filter(phone, client_id)
    sends = []
    if where:
        conn = get_conn()
        sends = [dict(r) for r in conn.execute(
            f"SELECT step_index, language, sent_at FROM text_sequence_sends WHERE sequence_id = ? AND {where} ORDER BY id",
            [sequence_id] + params).fetchall()]
        conn.close()
    sent = (max(s["step_index"] for s in sends) + 1) if sends else 0
    done = sent >= len(steps)
    next_index = min(sent, len(steps) - 1) if steps else 0
    return {
        "sequence_id": sequence_id, "sequence_name": seq["name"], "total": len(steps),
        "sent_count": sent, "next_index": next_index, "done": done,
        "next_text": steps[next_index] if steps else "",
        "next_text_es": seq["steps_es"][next_index] if steps else "",
        "has_spanish": seq["has_spanish"],
        "last_sent_at": sends[-1]["sent_at"] if sends else None,
        "last_language": sends[-1]["language"] if sends else None,
    }


def record_sequence_send(sequence_id: int, phone: str, client_id=None, name: str = "", step_index=None,
                         language: str = "en") -> dict:
    key = _normalize_phone_key(phone)
    if not key:
        raise ValueError("No phone number on file for this contact.")
    progress = get_sequence_progress(sequence_id, phone, client_id)
    if step_index is None:
        step_index = progress["next_index"]
    step_index = max(0, min(int(step_index), max(progress["total"] - 1, 0)))
    conn = get_conn()
    if client_id and not conn.execute("SELECT 1 FROM clients WHERE id = ?", (int(client_id),)).fetchone():
        client_id = None
    conn.execute(
        "INSERT INTO text_sequence_sends (sequence_id, phone_key, client_id, name, step_index, language, sent_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sequence_id, key, int(client_id) if client_id else None, (name or "").strip(), step_index,
         "es" if language == "es" else "en", _now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()
    on_data_changed("sequence text sent", f"{(name or '').strip() or key}: {progress['sequence_name']} message {step_index + 1}")
    return get_sequence_progress(sequence_id, phone, client_id)


def undo_sequence_send(sequence_id: int, phone: str, client_id=None) -> dict:
    """Forget this person's most recent send in the sequence (the text was
    never actually sent), moving them back one message."""
    where, params = _sequence_send_filter(phone, client_id)
    if where:
        conn = get_conn()
        row = conn.execute(
            f"SELECT id FROM text_sequence_sends WHERE sequence_id = ? AND {where} ORDER BY id DESC LIMIT 1",
            [sequence_id] + params).fetchone()
        if row:
            conn.execute("DELETE FROM text_sequence_sends WHERE id = ?", (row["id"],))
            conn.commit()
        conn.close()
        if row:
            on_data_changed("sequence text undone")
    return get_sequence_progress(sequence_id, phone, client_id)


# ---------------------------------------------------------------------------
# Last Skiptraced clients (build order #182)
# ---------------------------------------------------------------------------

SKIPTRACE_FIELDS = ("owner", "address", "city", "state", "zip", "phone", "status", "notes", "input_owner_name", "property")


def add_skiptrace_rows(batch_id: str, batch_name: str, batch_started_at: str, rows: list) -> dict:
    """Stores Owner Lookup result rows. `rows` items carry `row_index` plus the
    OUTPUT_FIELDS columns. Idempotent: a (batch_id, row_index) already stored
    -- pending, saved or deleted -- is left exactly as it is."""
    batch_id = (batch_id or "").strip()
    if not batch_id:
        raise ValueError("batch_id is required")
    now = _now().isoformat(timespec="seconds")
    conn = get_conn()
    added = 0
    for r in rows or []:
        try:
            idx = int(r.get("row_index"))
        except (TypeError, ValueError):
            continue
        vals = [str(r.get(f) or "").strip() for f in SKIPTRACE_FIELDS]
        cur = conn.execute(
            "INSERT OR IGNORE INTO skiptrace_results (batch_id, batch_name, batch_started_at, row_index, "
            + ", ".join(SKIPTRACE_FIELDS) + ", state_flag, created_at) VALUES (?, ?, ?, ?, "
            + ", ".join("?" for _ in SKIPTRACE_FIELDS) + ", 'pending', ?)",
            [batch_id, batch_name or "", batch_started_at or "", idx] + vals + [now],
        )
        added += cur.rowcount
    conn.commit()
    conn.close()
    if added:
        on_data_changed("skip trace results saved", f"{added} row(s) from {batch_name or batch_id}")
    return {"added": added}


def list_skiptrace_results(include_all: bool = False) -> dict:
    """Pending rows grouped by batch, newest batch first. include_all=False
    (the default) leaves out SKIPPED rows, which never cost a lookup."""
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM skiptrace_results WHERE state_flag = 'pending' ORDER BY batch_started_at DESC, batch_id, row_index"
    ).fetchall()]
    conn.close()
    batches = {}
    order = []
    counts = {"pending": 0, "with_phone": 0}
    for r in rows:
        if not include_all and r["status"] == "SKIPPED":
            continue
        counts["pending"] += 1
        if r["phone"]:
            counts["with_phone"] += 1
        b = batches.get(r["batch_id"])
        if not b:
            b = {"batch_id": r["batch_id"], "batch_name": r["batch_name"], "started_at": r["batch_started_at"], "rows": []}
            batches[r["batch_id"]] = b
            order.append(r["batch_id"])
        b["rows"].append(r)
    return {"batches": [batches[k] for k in order], **counts}


def resolve_skiptrace_results(ids: list, action: str) -> dict:
    """Marks rows 'saved' or 'deleted' -- both take them out of the folder.
    Rows stay as tombstones so a later re-push from desktop can't revive them."""
    if action not in ("saved", "deleted"):
        raise ValueError("action must be 'saved' or 'deleted'")
    clean = []
    for i in ids or []:
        try:
            clean.append(int(i))
        except (TypeError, ValueError):
            pass
    if not clean:
        return {"updated": 0}
    now = _now().isoformat(timespec="seconds")
    conn = get_conn()
    q = ",".join("?" for _ in clean)
    cur = conn.execute(
        f"UPDATE skiptrace_results SET state_flag = ?, resolved_at = ? WHERE state_flag = 'pending' AND id IN ({q})",
        [action, now] + clean,
    )
    updated = cur.rowcount
    conn.commit()
    conn.close()
    if updated:
        on_data_changed(f"skip trace results {action}", f"{updated} row(s)")
    return {"updated": updated}


def resolve_skiptrace_batch_rows(batch_id: str, row_indices: list, action: str) -> dict:
    """Same as resolve_skiptrace_results, but addressed by (batch_id,
    row_index) -- used by Owner Lookup's own "Retain Found Numbers" button,
    which only knows the live job's id and row positions. Writes a tombstone
    for any row desktop hasn't pushed up yet, so that later push is ignored
    instead of landing in the folder as if it were never saved."""
    if action not in ("saved", "deleted"):
        raise ValueError("action must be 'saved' or 'deleted'")
    batch_id = (batch_id or "").strip()
    idxs = []
    for i in row_indices or []:
        try:
            idxs.append(int(i))
        except (TypeError, ValueError):
            pass
    if not batch_id or not idxs:
        return {"updated": 0}
    now = _now().isoformat(timespec="seconds")
    conn = get_conn()
    updated = 0
    for idx in idxs:
        conn.execute(
            "INSERT OR IGNORE INTO skiptrace_results (batch_id, row_index, state_flag, created_at, resolved_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (batch_id, idx, action, now, now),
        )
        cur = conn.execute(
            "UPDATE skiptrace_results SET state_flag = ?, resolved_at = ? "
            "WHERE batch_id = ? AND row_index = ? AND state_flag = 'pending'",
            (action, now, batch_id, idx),
        )
        updated += cur.rowcount
    conn.commit()
    conn.close()
    on_data_changed(f"skip trace results {action}", f"{len(idxs)} row(s)")
    return {"updated": updated}


def save_push_subscription(endpoint: str, p256dh: str, auth: str):
    """INSERT OR REPLACE on endpoint (unique) -- re-subscribing the same
    device (e.g. after the browser rotates its push endpoint) just updates
    the existing row instead of accumulating stale duplicates."""
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO push_subscriptions (endpoint, p256dh, auth, created_at) VALUES (?, ?, ?, ?)",
        (endpoint, p256dh, auth, _now().isoformat()),
    )
    conn.commit()
    conn.close()


def list_push_subscriptions() -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM push_subscriptions").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def remove_push_subscription(endpoint: str):
    conn = get_conn()
    conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
    conn.commit()
    conn.close()


# ===================== ShowingDay (GPS route optimization) =====================
# A real driving-route optimizer for a day of showings, via OpenRouteService
# (ors_routing.py) -- Mario adds stops by address, optionally pins a lunch
# break (his own preferred time + length), picks a starting point (his live
# GPS or a typed address) fresh each time he optimizes, and gets back a
# real optimized visit order with arrival-time estimates. This lives in the
# shared crm.py/crm_routes.py layer (not app.py/hosted_app.py directly), so
# it works on both desktop and phone automatically the same way every other
# CRM feature does -- desktop proxies every /api/crm call to the hosted
# server (see hosted_sync.py), so the actual OpenRouteService call always
# runs from Render regardless of which device Mario is using.

def get_ors_status() -> dict:
    return {"configured": ors_routing.is_configured()}


def _showing_day_to_dict(day_row: sqlite3.Row) -> dict:
    conn = get_conn()
    stop_rows = conn.execute(
        "SELECT showing_stops.*, clients.name AS client_name FROM showing_stops "
        "LEFT JOIN clients ON clients.id = showing_stops.client_id "
        "WHERE showing_day_id = ? "
        "ORDER BY CASE WHEN sort_order IS NULL THEN 1 ELSE 0 END, sort_order, showing_stops.id",
        (day_row["id"],),
    ).fetchall()
    conn.close()
    d = dict(day_row)
    d["stops"] = [dict(r) for r in stop_rows]
    return d


def create_showing_day(date_str: str, lunch_enabled: bool = True,
                        lunch_start_time: str = "12:30", lunch_minutes: int = 30) -> dict:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO showing_days (date, lunch_enabled, lunch_start_time, lunch_minutes, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (date_str, 1 if lunch_enabled else 0, lunch_start_time, int(lunch_minutes), _now().isoformat()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM showing_days WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("showing day created")
    return _showing_day_to_dict(row)


def list_showing_days(date_str: str = None) -> list:
    conn = get_conn()
    if date_str:
        rows = conn.execute(
            "SELECT * FROM showing_days WHERE date = ? ORDER BY created_at DESC", (date_str,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM showing_days ORDER BY date DESC, created_at DESC").fetchall()
    conn.close()
    return [_showing_day_to_dict(r) for r in rows]


def get_showing_day(showing_day_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM showing_days WHERE id = ?", (showing_day_id,)).fetchone()
    conn.close()
    return _showing_day_to_dict(row) if row else None


def update_showing_day_settings(showing_day_id: int, lunch_enabled: bool,
                                 lunch_start_time: str, lunch_minutes: int):
    """Changing the lunch settings invalidates any previously-optimized
    schedule -- an old order/ETA computed under the OLD lunch time would be
    actively misleading once Mario changes it, so this clears optimized_at
    and every stop's sort_order/eta rather than leaving a stale schedule
    displayed as if it still reflected the current settings."""
    conn = get_conn()
    conn.execute(
        "UPDATE showing_days SET lunch_enabled = ?, lunch_start_time = ?, lunch_minutes = ?, "
        "optimized_at = NULL, lunch_eta = NULL, total_drive_minutes = NULL WHERE id = ?",
        (1 if lunch_enabled else 0, lunch_start_time, int(lunch_minutes), showing_day_id),
    )
    conn.execute("UPDATE showing_stops SET sort_order = NULL, eta = NULL WHERE showing_day_id = ?",
                 (showing_day_id,))
    conn.commit()
    conn.close()
    on_data_changed("showing day settings updated")
    return get_showing_day(showing_day_id)


def delete_showing_day(showing_day_id: int):
    conn = get_conn()
    conn.execute("DELETE FROM showing_days WHERE id = ?", (showing_day_id,))
    conn.commit()
    conn.close()
    on_data_changed("showing day deleted")


def add_showing_stop(showing_day_id: int, address: str, client_id: int = None,
                      visit_minutes: int = 30, notes: str = "") -> dict:
    """Geocodes the address BEFORE ever writing a row -- a stop with no
    real coordinates would be useless to the optimizer and worse, silently
    wrong if it were ever allowed to default to (0, 0) or similar. Raises
    RuntimeError (not connected / no match / a real API failure) with
    nothing written on any failure, same fail-safe pattern as
    create_virtual_meeting()."""
    geo = ors_routing.geocode(address)
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO showing_stops (showing_day_id, client_id, address, lat, lng, visit_minutes, notes, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (showing_day_id, client_id, geo["label"], geo["lat"], geo["lng"],
         max(1, int(visit_minutes or 30)), notes or "", _now().isoformat()),
    )
    # Adding a stop invalidates any existing optimized order for this day --
    # the new stop has no place in it yet.
    conn.execute(
        "UPDATE showing_days SET optimized_at = NULL, lunch_eta = NULL, total_drive_minutes = NULL WHERE id = ?",
        (showing_day_id,),
    )
    conn.execute("UPDATE showing_stops SET sort_order = NULL, eta = NULL WHERE showing_day_id = ?",
                 (showing_day_id,))
    conn.commit()
    row = conn.execute(
        "SELECT showing_stops.*, clients.name AS client_name FROM showing_stops "
        "LEFT JOIN clients ON clients.id = showing_stops.client_id WHERE showing_stops.id = ?",
        (cur.lastrowid,),
    ).fetchone()
    conn.close()
    on_data_changed("showing stop added")
    return dict(row)


def remove_showing_stop(stop_id: int):
    conn = get_conn()
    row = conn.execute("SELECT showing_day_id FROM showing_stops WHERE id = ?", (stop_id,)).fetchone()
    if not row:
        conn.close()
        return
    showing_day_id = row["showing_day_id"]
    conn.execute("DELETE FROM showing_stops WHERE id = ?", (stop_id,))
    conn.execute(
        "UPDATE showing_days SET optimized_at = NULL, lunch_eta = NULL, total_drive_minutes = NULL WHERE id = ?",
        (showing_day_id,),
    )
    conn.execute("UPDATE showing_stops SET sort_order = NULL, eta = NULL WHERE showing_day_id = ?",
                 (showing_day_id,))
    conn.commit()
    conn.close()
    on_data_changed("showing stop removed")


def optimize_showing_day(showing_day_id: int, start_type: str,
                          start_address: str = None, start_lat: float = None,
                          start_lng: float = None) -> dict:
    """Resolves the chosen starting point (geocoding a typed address if
    that's what was picked -- GPS coordinates from the browser are already
    real numbers and skip that step), calls the real optimizer, and writes
    the result back onto the day + its stops. Raises RuntimeError with a
    clear reason on any failure (nothing not connected/no stops/ORS
    rejected the request) -- never silently leaves a stale or partial
    schedule looking like a fresh one."""
    day = get_showing_day(showing_day_id)
    if not day:
        raise RuntimeError("That showing day no longer exists.")
    if not day["stops"]:
        raise RuntimeError("Add at least one stop before optimizing a route.")

    if start_type == "gps":
        if start_lat is None or start_lng is None:
            raise RuntimeError("Couldn't get your current location — check location permission and try again.")
        resolved_label = None
    else:
        if not start_address or not start_address.strip():
            raise RuntimeError("Enter a starting address, or switch to using your current location.")
        geo = ors_routing.geocode(start_address.strip())
        start_lat, start_lng = geo["lat"], geo["lng"]
        resolved_label = geo["label"]

    lunch_start = day["lunch_start_time"] if day["lunch_enabled"] else None
    lunch_minutes = day["lunch_minutes"] if day["lunch_enabled"] else 0

    result = ors_routing.optimize_route(
        start_lat=start_lat, start_lng=start_lng,
        stops=[{"id": s["id"], "lat": s["lat"], "lng": s["lng"], "visit_minutes": s["visit_minutes"]}
               for s in day["stops"]],
        lunch_start_time=lunch_start, lunch_minutes=lunch_minutes,
    )

    conn = get_conn()
    conn.execute(
        "UPDATE showing_days SET start_type = ?, start_address = ?, start_lat = ?, start_lng = ?, "
        "optimized_at = ?, lunch_eta = ?, total_drive_minutes = ? WHERE id = ?",
        (start_type, resolved_label or start_address, start_lat, start_lng,
         _now().isoformat(), result["lunch_eta"], result["total_drive_minutes"], showing_day_id),
    )
    for order_index, stop_id in enumerate(result["order"]):
        conn.execute(
            "UPDATE showing_stops SET sort_order = ?, eta = ? WHERE id = ?",
            (order_index, result["etas"].get(stop_id), stop_id),
        )
    conn.commit()
    conn.close()
    on_data_changed("showing day optimized")
    return get_showing_day(showing_day_id)


# ===================== EOS & Rocks =====================

def get_eos_rocks() -> list:
    """The 'by' date is always computed fresh from start_date + the rock's
    own fixed day count, never stored -- so it's structurally impossible
    for the shown end date to drift out of sync with the start date."""
    conn = get_conn()
    rows = conn.execute("SELECT * FROM eos_rocks ORDER BY days").fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        if d["start_date"]:
            start = datetime.strptime(d["start_date"], "%Y-%m-%d").date()
            d["end_date"] = (start + timedelta(days=d["days"])).isoformat()
        else:
            d["end_date"] = None
        result.append(d)
    return result


_ROCK_KEYS = {"rock_30", "rock_60", "rock_90"}


def update_eos_rock(rock_key: str, title: str, description: str, start_date: str = None) -> dict:
    if rock_key not in _ROCK_KEYS:
        raise RuntimeError("Unknown rock.")
    conn = get_conn()
    conn.execute(
        "UPDATE eos_rocks SET title = ?, description = ?, start_date = ? WHERE rock_key = ?",
        (title or "", description or "", start_date or None, rock_key),
    )
    conn.commit()
    conn.close()
    on_data_changed("EOS rock updated")
    return next(r for r in get_eos_rocks() if r["rock_key"] == rock_key)


# ===================== Waterfall to-do =====================

def list_waterfall_items() -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM waterfall_items ORDER BY sort_order, id").fetchall()
    conn.close()
    items = [dict(r) for r in rows]
    # An item is only "unlocked" once every item before it (lower
    # sort_order) is already completed -- this is computed here, on read,
    # rather than stored, so it's never possible for it to go stale.
    unlocked = True
    for item in items:
        item["unlocked"] = unlocked
        if not item["completed_at"]:
            unlocked = False
    return items


def add_waterfall_item(title: str) -> dict:
    conn = get_conn()
    max_order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) AS m FROM waterfall_items").fetchone()["m"]
    cur = conn.execute(
        "INSERT INTO waterfall_items (title, sort_order, created_at) VALUES (?, ?, ?)",
        (title, max_order + 1, _now().isoformat()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM waterfall_items WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("waterfall item added")
    return dict(row)


def update_waterfall_item(item_id: int, title: str):
    conn = get_conn()
    conn.execute("UPDATE waterfall_items SET title = ? WHERE id = ?", (title, item_id))
    conn.commit()
    row = conn.execute("SELECT * FROM waterfall_items WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    on_data_changed("waterfall item updated")
    return dict(row) if row else None


def delete_waterfall_item(item_id: int):
    conn = get_conn()
    row = conn.execute("SELECT sort_order FROM waterfall_items WHERE id = ?", (item_id,)).fetchone()
    if row:
        conn.execute("DELETE FROM waterfall_items WHERE id = ?", (item_id,))
        # Close the gap so sort_order stays contiguous (0,1,2,...) -- the
        # unlock check above depends on a clean, gapless ordering.
        conn.execute("UPDATE waterfall_items SET sort_order = sort_order - 1 WHERE sort_order > ?",
                     (row["sort_order"],))
    conn.commit()
    conn.close()
    on_data_changed("waterfall item deleted")


def set_waterfall_item_completed(item_id: int, completed: bool) -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM waterfall_items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        conn.close()
        raise RuntimeError("That to-do item no longer exists.")
    if completed:
        blocking = conn.execute(
            "SELECT COUNT(*) AS c FROM waterfall_items WHERE sort_order < ? AND completed_at IS NULL",
            (row["sort_order"],),
        ).fetchone()["c"]
        if blocking:
            conn.close()
            raise RuntimeError("Complete the earlier steps first — this one is still locked.")
        conn.execute("UPDATE waterfall_items SET completed_at = ? WHERE id = ?", (_now().isoformat(), item_id))
    else:
        # Un-completing an earlier step re-locks everything after it too --
        # otherwise a later step could stay "done" while a step it
        # depended on goes back to incomplete, breaking the whole premise
        # of a waterfall (each step only makes sense once the one before
        # it is real).
        conn.execute("UPDATE waterfall_items SET completed_at = NULL WHERE sort_order >= ?", (row["sort_order"],))
    conn.commit()
    conn.close()
    on_data_changed("waterfall item completion changed")
    return next((i for i in list_waterfall_items() if i["id"] == item_id), None)


# ===================== Whiteboard =====================

WHITEBOARD_COLORS = ("black", "blue", "red", "green")


def _wb_clean_color(color):
    return color if color in WHITEBOARD_COLORS else "black"


def _wb_clamp(v, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(0.92, v))


def _wb_free_spot(conn):
    """A spot on the board not already written on: the first open cell of a
    3-column grid, top to bottom, else somewhere random."""
    taken = [(r["x"], r["y"]) for r in conn.execute(
        "SELECT x, y FROM whiteboard_notes WHERE erased_at IS NULL").fetchall()]
    for row in range(7):
        for col in range(3):
            x, y = 0.04 + col * 0.32, 0.05 + row * 0.13
            if all(abs(x - tx) > 0.24 or abs(y - ty) > 0.1 for tx, ty in taken):
                return x, y
    import random
    return round(random.uniform(0.04, 0.68), 3), round(random.uniform(0.05, 0.82), 3)


def list_whiteboard_notes() -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM whiteboard_notes WHERE erased_at IS NULL ORDER BY y, x, id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_whiteboard_note(text, color="black", x=None, y=None) -> dict:
    import random
    text = (text or "").strip()
    if not text:
        raise ValueError("Write something first.")
    now = _now().isoformat(timespec="seconds")
    conn = get_conn()
    if x is None or y is None:
        x, y = _wb_free_spot(conn)
    cur = conn.execute(
        """INSERT INTO whiteboard_notes (text, color, x, y, rot, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (text[:600], _wb_clean_color(color), _wb_clamp(x, 0.05), _wb_clamp(y, 0.05),
         round(random.uniform(-2.5, 2.5), 2), now, now),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM whiteboard_notes WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("whiteboard note written", text[:80])
    return dict(row)


def update_whiteboard_note(note_id, text=None, color=None, x=None, y=None, done=None) -> dict:
    """Changes only what's given. done=True checks it off, False un-checks."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM whiteboard_notes WHERE id = ?", (note_id,)).fetchone()
    if not row:
        conn.close()
        return None
    sets, vals = [], []
    if text is not None:
        text = text.strip()
        if not text:
            conn.close()
            raise ValueError("Write something first.")
        sets.append("text = ?"); vals.append(text[:600])
    if color is not None:
        sets.append("color = ?"); vals.append(_wb_clean_color(color))
    if x is not None:
        sets.append("x = ?"); vals.append(_wb_clamp(x, row["x"]))
    if y is not None:
        sets.append("y = ?"); vals.append(_wb_clamp(y, row["y"]))
    if done is not None:
        sets.append("done_at = ?")
        vals.append((row["done_at"] or _now().isoformat(timespec="seconds")) if done else None)
    if sets:
        sets.append("updated_at = ?"); vals.append(_now().isoformat(timespec="seconds"))
        conn.execute(f"UPDATE whiteboard_notes SET {', '.join(sets)} WHERE id = ?", (*vals, note_id))
        conn.commit()
    row = conn.execute("SELECT * FROM whiteboard_notes WHERE id = ?", (note_id,)).fetchone()
    conn.close()
    if sets:
        what = "checked off" if done else ("un-checked" if done is False else "edited")
        if text is None and color is None and done is None:
            what = "moved"
        on_data_changed(f"whiteboard note {what}", row["text"][:80])
    return dict(row)


def erase_whiteboard_notes(note_ids=None, done_only=False) -> list:
    """Erases the given notes (or every checked-off one). Returns the ids
    erased, for Undo. Rows are kept (erased_at), never deleted."""
    conn = get_conn()
    if done_only:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM whiteboard_notes WHERE erased_at IS NULL AND done_at IS NOT NULL").fetchall()]
    else:
        ids = [int(i) for i in (note_ids or [])]
    if ids:
        now = _now().isoformat(timespec="seconds")
        conn.executemany("UPDATE whiteboard_notes SET erased_at = ? WHERE id = ? AND erased_at IS NULL",
                         [(now, i) for i in ids])
        conn.commit()
    conn.close()
    if ids:
        on_data_changed("whiteboard erased", f"{len(ids)} note{'s' if len(ids) != 1 else ''}")
    return ids


def unerase_whiteboard_notes(note_ids) -> int:
    ids = [int(i) for i in (note_ids or [])]
    if not ids:
        return 0
    conn = get_conn()
    conn.executemany("UPDATE whiteboard_notes SET erased_at = NULL WHERE id = ?", [(i,) for i in ids])
    conn.commit()
    conn.close()
    on_data_changed("whiteboard erase undone", f"{len(ids)} note{'s' if len(ids) != 1 else ''}")
    return len(ids)


# ===================== Year goals (EOS tab) =====================
# Mario: "the idea of a GOAL for a year and a progress tracker. Like i can make
# my 2027 year goal something and there will be a progress bar." Each goal is a
# target for one calendar year. Every metric except 'manual' is counted live
# from URTO's own data, so the bar moves by itself as he closes deals and makes
# calls; a 'manual' goal is anything else, and he moves it himself.

YEAR_GOAL_METRICS = {
    "commission":   {"label": "Commission earned", "money": True},
    "volume":       {"label": "Sales volume", "money": True},
    "closings":     {"label": "Closings"},
    "calls":        {"label": "Calls made"},
    "appointments": {"label": "Appointments set"},
    "new_clients":  {"label": "New clients added"},
    "manual":       {"label": "My own goal"},
}


def _year_goal_actuals(conn, year: int) -> dict:
    """What URTO has counted toward each automatic metric in `year`. Uses the
    same rules as the weekly scorecard (closings de-duplicated across the
    Commission Tracker and Transaction Manager, calls only from the day the
    call tracker started)."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    sv = _scorecard_values(conn, start, end)
    s, e = start.isoformat(), end.isoformat()
    calls_from = max(s, CALL_TRACKER_INCEPTION)
    calls = conn.execute(
        "SELECT outcome FROM dialer_calls WHERE call_date BETWEEN ? AND ?", (calls_from, e)).fetchall()
    f = _funnel([dict(r) for r in calls])
    volume = conn.execute(
        "SELECT COALESCE(SUM(sale_price), 0) FROM commission_entries "
        "WHERE closed_date IS NOT NULL AND substr(closed_date, 1, 10) BETWEEN ? AND ?", (s, e)
    ).fetchone()[0]
    return {
        "commission": round(float(sv["commission"] or 0), 2),
        "volume": round(float(volume or 0), 2),
        "closings": sv["closings"],
        "calls": f["dials"],
        "appointments": f["appointments"],
        "new_clients": sv["new_clients"],
    }


def _workdays_between(start, end) -> int:
    """Mon-Fri days from start to end, both included."""
    if end < start:
        return 0
    n, day = 0, start
    while day <= end:
        if day.weekday() < 5:
            n += 1
        day += timedelta(days=1)
    return n


def _year_goal_view(row, actuals: dict, year: int, today) -> dict:
    g = dict(row)
    metric = g["metric"] if g["metric"] in YEAR_GOAL_METRICS else "manual"
    info = YEAR_GOAL_METRICS[metric]
    target = float(g["target"] or 0)
    actual = float(g["progress"] or 0) if metric == "manual" else float(actuals.get(metric, 0) or 0)
    start, end = date(year, 1, 1), date(year, 12, 31)
    total_days = (end - start).days + 1
    if year < today.year:
        phase, elapsed = "past", 1.0
    elif year > today.year:
        phase, elapsed = "future", 0.0
    else:
        phase, elapsed = "current", ((today - start).days + 1) / total_days
    expected = target * elapsed
    remaining = max(0.0, target - actual)
    from_day = start if phase == "future" else today
    days_left = 0 if phase == "past" else (end - from_day).days + 1
    months_left = max(days_left / (total_days / 12.0), 1.0) if days_left else 0
    workdays_left = 0 if phase == "past" else _workdays_between(from_day, end)
    if target > 0 and actual >= target:
        status = "hit"
    elif phase == "future":
        status = "not_started"
    elif phase == "past":
        status = "missed"
    elif actual >= expected:
        status = "ahead"
    else:
        status = "behind"
    g.update({
        "metric": metric,
        "metric_label": info["label"],
        "auto": metric != "manual",
        "money": bool(info.get("money")) or (metric == "manual" and (g.get("unit") or "").strip() == "$"),
        "actual": round(actual, 2),
        "pct": round(actual / target * 100, 1) if target > 0 else 0.0,
        "expected": round(expected, 2),
        "expected_pct": round(elapsed * 100, 1),
        "remaining": round(remaining, 2),
        "ahead_by": round(actual - expected, 2),
        "per_month": round(remaining / months_left, 2) if months_left else None,
        "per_workday": round(remaining / workdays_left, 2) if workdays_left else None,
        "days_left": days_left,
        "workdays_left": workdays_left,
        "status": status,
        "phase": phase,
    })
    return g


def _default_goal_year(conn, today) -> int:
    """This year -- except in December with no goals set for it yet, when
    it's next year (that's when a new year's goals get written)."""
    has_this = conn.execute("SELECT 1 FROM year_goals WHERE year = ? LIMIT 1", (today.year,)).fetchone()
    if today.month == 12 and not has_this:
        return today.year + 1
    return today.year


def list_year_goals(year=None) -> dict:
    today = _today()
    conn = get_conn()
    try:
        year = int(year) if year not in (None, "") else _default_goal_year(conn, today)
    except (TypeError, ValueError):
        year = _default_goal_year(conn, today)
    rows = conn.execute(
        "SELECT * FROM year_goals WHERE year = ? ORDER BY sort_order, id", (year,)).fetchall()
    actuals = _year_goal_actuals(conn, year) if rows else {}
    years = sorted({r[0] for r in conn.execute("SELECT DISTINCT year FROM year_goals").fetchall()}
                   | {today.year, today.year + 1, year})
    conn.close()
    start = date(year, 1, 1)
    total_days = (date(year, 12, 31) - start).days + 1
    return {
        "year": year,
        "today": today.isoformat(),
        "years": years,
        "day_of_year": (today - start).days + 1 if year == today.year else None,
        "days_in_year": total_days,
        "days_until_start": (start - today).days if year > today.year else None,
        "metrics": [{"key": k, "label": v["label"], "money": bool(v.get("money"))} for k, v in YEAR_GOAL_METRICS.items()],
        "goals": [_year_goal_view(r, actuals, year, today) for r in rows],
    }


def _clean_goal_number(v, what: str, allow_zero=False) -> float:
    try:
        n = float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"Enter a number for the {what}.")
    if n != n or n < 0 or (n == 0 and not allow_zero):
        raise ValueError(f"The {what} has to be more than 0." if not allow_zero else f"The {what} can't be negative.")
    if n > 1e12:
        raise ValueError(f"That {what} is too big.")
    return round(n, 2)


def _year_goal_row(goal_id) -> dict:
    today = _today()
    conn = get_conn()
    row = conn.execute("SELECT * FROM year_goals WHERE id = ?", (goal_id,)).fetchone()
    if not row:
        conn.close()
        return None
    view = _year_goal_view(row, _year_goal_actuals(conn, row["year"]), row["year"], today)
    conn.close()
    return view


def create_year_goal(year, metric, target, title="", unit="", progress=0) -> dict:
    try:
        year = int(year)
    except (TypeError, ValueError):
        raise ValueError("Pick a year for this goal.")
    if not 2000 <= year <= 2100:
        raise ValueError("Pick a year between 2000 and 2100.")
    metric = (metric or "manual").strip()
    if metric not in YEAR_GOAL_METRICS:
        raise ValueError("Pick what this goal tracks.")
    target = _clean_goal_number(target, "goal")
    title = (title or "").strip()[:120]
    if metric == "manual" and not title:
        raise ValueError("Give your goal a name.")
    unit = (unit or "").strip()[:30] if metric == "manual" else ""
    progress = _clean_goal_number(progress or 0, "progress", allow_zero=True) if metric == "manual" else 0
    now = _now().isoformat(timespec="seconds")
    conn = get_conn()
    order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM year_goals WHERE year = ?", (year,)).fetchone()[0]
    cur = conn.execute(
        """INSERT INTO year_goals (year, title, metric, target, progress, unit, sort_order, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (year, title, metric, target, progress, unit, order, now, now))
    conn.commit()
    goal_id = cur.lastrowid
    conn.close()
    on_data_changed("year goal set", f"{year}: {title or YEAR_GOAL_METRICS[metric]['label']} ({target:,.0f})")
    return _year_goal_row(goal_id)


def update_year_goal(goal_id, title=None, metric=None, target=None, unit=None, progress=None) -> dict:
    """Changes only what's given."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM year_goals WHERE id = ?", (goal_id,)).fetchone()
    if not row:
        conn.close()
        return None
    new_metric = row["metric"]
    sets, vals = [], []
    if metric is not None:
        metric = metric.strip()
        if metric not in YEAR_GOAL_METRICS:
            conn.close()
            raise ValueError("Pick what this goal tracks.")
        new_metric = metric
        sets.append("metric = ?"); vals.append(metric)
    if title is not None:
        title = title.strip()[:120]
        if new_metric == "manual" and not title:
            conn.close()
            raise ValueError("Give your goal a name.")
        sets.append("title = ?"); vals.append(title)
    elif new_metric == "manual" and not (row["title"] or "").strip():
        conn.close()
        raise ValueError("Give your goal a name.")
    if target is not None:
        try:
            t = _clean_goal_number(target, "goal")
        except ValueError:
            conn.close()
            raise
        sets.append("target = ?"); vals.append(t)
    if unit is not None:
        sets.append("unit = ?"); vals.append(unit.strip()[:30] if new_metric == "manual" else "")
    if progress is not None:
        try:
            p = _clean_goal_number(progress, "progress", allow_zero=True)
        except ValueError:
            conn.close()
            raise
        sets.append("progress = ?"); vals.append(p)
    if sets:
        sets.append("updated_at = ?"); vals.append(_now().isoformat(timespec="seconds"))
        conn.execute(f"UPDATE year_goals SET {', '.join(sets)} WHERE id = ?", (*vals, goal_id))
        conn.commit()
    row = conn.execute("SELECT * FROM year_goals WHERE id = ?", (goal_id,)).fetchone()
    conn.close()
    if sets:
        name = row["title"] or YEAR_GOAL_METRICS.get(row["metric"], {}).get("label", "goal")
        what = "year goal progress" if (progress is not None and title is None and target is None and metric is None) else "year goal edited"
        on_data_changed(what, f"{row['year']}: {name}")
    return _year_goal_row(goal_id)


def delete_year_goal(goal_id) -> bool:
    conn = get_conn()
    row = conn.execute("SELECT * FROM year_goals WHERE id = ?", (goal_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute("DELETE FROM year_goals WHERE id = ?", (goal_id,))
    conn.commit()
    conn.close()
    name = row["title"] or YEAR_GOAL_METRICS.get(row["metric"], {}).get("label", "goal")
    on_data_changed("year goal removed", f"{row['year']}: {name}")
    return True


# ===================== Daily call goal =====================
# Mario's rule: 75 calls from the Dialer every day. A day that falls short
# carries its shortfall to the next day, and the next, until it's made up --
# the EOS checklist grows one row per short day. Calls pay off the OLDEST
# open day first. Calls beyond what's owed are never banked for later days.

DAILY_CALL_GOAL_DEFAULT = 75
DIALER_CALL_DEDUP_SECONDS = 20   # a double-click on Call shouldn't count twice
# The tracker went live Wednesday, Oct 28, 2026 (Mario's call: Monday and
# Tuesday of that week weren't tracked, so nothing before it counts or owes).
CALL_TRACKER_INCEPTION = "2026-10-28"


def _call_goal_history() -> list:
    """[{"from": "YYYY-MM-DD", "goal": n}, ...] oldest first. The first
    entry's date is the day tracking started -- days before it never owe
    anything. Always CALL_TRACKER_INCEPTION (Wed, Oct 28, 2026)."""
    try:
        hist = json.loads(_get_setting("daily_call_goal_history") or "[]")
    except ValueError:
        hist = []
    hist = sorted([h for h in hist if isinstance(h, dict) and h.get("from") and int(h.get("goal") or 0) >= 0],
                  key=lambda h: h["from"])
    floor = CALL_TRACKER_INCEPTION
    if not hist:
        hist = [{"from": floor, "goal": DAILY_CALL_GOAL_DEFAULT}]
        _set_setting("daily_call_goal_history", json.dumps(hist))
    elif hist[0]["from"] < floor:
        # Entries before the start collapse into one starting on it, keeping
        # whatever goal was in effect by then.
        before = [h for h in hist if h["from"] <= floor]
        after = [h for h in hist if h["from"] > floor]
        hist = [{"from": floor, "goal": int(before[-1]["goal"])}] + after
        _set_setting("daily_call_goal_history", json.dumps(hist))
    return hist


def list_no_work_days(start=None, end=None) -> list:
    conn = get_conn()
    sql, args = ("SELECT day, label, kind, proof_filename, proof_original_name, note FROM no_work_days"), []
    if start and end:
        sql += " WHERE day BETWEEN ? AND ?"
        args = [str(start), str(end)]
    rows = []
    for r in conn.execute(sql + " ORDER BY day", args).fetchall():
        d = dict(r)
        d["has_proof"] = bool(d.pop("proof_filename"))
        d["proof_name"] = d.pop("proof_original_name")
        d["note"] = d.get("note") or ""
        rows.append(d)
    conn.close()
    return rows


def get_no_work_day_proof(day: str):
    """(stored filename, original name) of a half day's proof file, or None."""
    conn = get_conn()
    r = conn.execute("SELECT proof_filename, proof_original_name FROM no_work_days WHERE day = ?",
                     ((day or "").strip(),)).fetchone()
    conn.close()
    if not r or not r["proof_filename"]:
        return None
    return r["proof_filename"], r["proof_original_name"]


def set_no_work_day(day: str, label: str = "", kind: str = "off", file_storage=None, note=None) -> dict:
    """Marks a holiday / day off (kind 'off': its call goal becomes 0 and
    nothing stacks) or a half day (kind 'half': it owes half the usual goal,
    rounded up). Either one never breaks a streak by itself, and cuts that
    week's scorecard targets (20% for a day off, 10% for a half day).

    Both a half day and a full day off need PROOF of what Mario was doing: a
    photo, PDF or any file (file_storage), OR a written description (note) --
    either one is enough, both are allowed (build order #228). Opened later
    from the Calendar. Marking the same day again without a new file keeps the
    existing proof; note=None keeps the existing description, "" clears it."""
    try:
        d = datetime.strptime((day or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise RuntimeError("Pick a valid date.")
    kind = "half" if (kind or "").strip().lower() == "half" else "off"
    label = (label or "").strip()[:80] or ("Half day" if kind == "half" else "No work")
    has_file = bool(file_storage is not None and (file_storage.filename or "").strip())
    conn = get_conn()
    existing = conn.execute("SELECT * FROM no_work_days WHERE day = ?", (d.isoformat(),)).fetchone()
    old_proof = existing["proof_filename"] if existing else None
    old_note = ((existing["note"] if existing else None) or "").strip()
    new_note = old_note if note is None else (str(note).strip()[:2000])
    if not has_file and not old_proof and not new_note:
        conn.close()
        what = "A half day" if kind == "half" else "A day off"
        raise RuntimeError(f"{what} needs a reason — write a short description of what you were doing, "
                           "or attach a photo, PDF or other file.")
    if has_file:
        stored, original = _store_upload(file_storage, HALF_DAY_PROOF_DIR)
    else:
        stored, original = old_proof, (existing["proof_original_name"] if existing else None)
    conn.execute(
        "INSERT INTO no_work_days (day, label, kind, proof_filename, proof_original_name, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(day) DO UPDATE SET label = excluded.label, kind = excluded.kind, "
        "proof_filename = excluded.proof_filename, proof_original_name = excluded.proof_original_name, note = excluded.note",
        (d.isoformat(), label, kind, stored, original, new_note or None, _now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()
    if old_proof and old_proof != stored:
        _delete_stored_file(HALF_DAY_PROOF_DIR, old_proof)
    on_data_changed("half day marked" if kind == "half" else "no-work day marked", f"{d.isoformat()} ({label})")
    if stored or old_proof:
        _instant_document_mirror()
    return {"day": d.isoformat(), "label": label, "kind": kind,
            "has_proof": bool(stored), "proof_name": original, "note": new_note}


def remove_no_work_day(day: str) -> bool:
    day = (day or "").strip()
    conn = get_conn()
    r = conn.execute("SELECT proof_filename FROM no_work_days WHERE day = ?", (day,)).fetchone()
    cur = conn.execute("DELETE FROM no_work_days WHERE day = ?", (day,))
    conn.commit()
    conn.close()
    if r and r["proof_filename"]:
        _delete_stored_file(HALF_DAY_PROOF_DIR, r["proof_filename"])
    if cur.rowcount:
        on_data_changed("no-work day removed", day)
        if r and r["proof_filename"]:
            _instant_document_mirror()
    return bool(cur.rowcount)


def _goal_plan() -> dict:
    """Everything the goal math needs: goal history, tracking start, days off."""
    hist = _call_goal_history()
    rows = list_no_work_days()
    return {"hist": hist, "start": hist[0]["from"],
            "off": {r["day"]: r["label"] for r in rows if r.get("kind") != "half"},
            "half": {r["day"]: r["label"] for r in rows if r.get("kind") == "half"}}


def _off_label(plan: dict, day: str):
    """Why a day owes nothing: a day marked off on the Calendar, or a weekend
    (Saturday and Sunday are always no-work days). None for a workday."""
    if day in plan["off"]:
        return plan["off"][day]
    if datetime.strptime(day, "%Y-%m-%d").weekday() >= 5:
        return "Weekend"
    return None


def _goal_for_day(plan: dict, day: str) -> int:
    """What a day owes: 0 before tracking started, on a weekend, or on a
    no-work day; half the usual goal (rounded up) on a half day."""
    if day < plan["start"] or _off_label(plan, day):
        return 0
    hist = plan["hist"]
    goal = int(hist[0]["goal"])
    for h in hist:
        if h["from"] <= day:
            goal = int(h["goal"])
    if day in plan.get("half", {}):
        goal = (goal + 1) // 2   # a half day owes half the goal, rounded up
    return goal


def set_daily_call_goal(goal: int) -> dict:
    """Changes the goal from today on (or from the start, if tracking hasn't
    started yet); days already gone keep what they owed."""
    goal = int(goal)
    if goal < 0 or goal > 1000:
        raise RuntimeError("Pick a daily goal between 0 and 1000 calls.")
    hist = _call_goal_history()
    eff = max(_today().isoformat(), hist[0]["from"])
    hist = [h for h in hist if h["from"] != eff]
    hist.append({"from": eff, "goal": goal})
    _set_setting("daily_call_goal_history", json.dumps(sorted(hist, key=lambda h: h["from"])))
    on_data_changed("daily call goal changed", f"{goal} calls a day")
    return get_call_goal_status()


def _tracked_counts(conn, start_s, end_s=None, outcome=None) -> dict:
    sql = "SELECT call_date, COUNT(*) AS n FROM dialer_calls WHERE call_date >= ?"
    args = [start_s]
    if end_s:
        sql += " AND call_date <= ?"
        args.append(end_s)
    if outcome:
        sql += " AND outcome = ?"
        args.append(outcome)
    return {r["call_date"]: r["n"] for r in conn.execute(sql + " GROUP BY call_date", args).fetchall()}


def get_call_goal_status() -> dict:
    plan = _goal_plan()
    today = _today()
    today_s = today.isoformat()
    start_s = plan["start"]
    started = today_s >= start_s
    conn = get_conn()
    counts = _tracked_counts(conn, start_s)

    def count_since(day):
        lo = max(day.isoformat(), start_s)
        return sum(n for d, n in counts.items() if lo <= d <= today_s)

    week_start = today - timedelta(days=today.weekday())
    stats = {
        "today": counts.get(today_s, 0),
        "week": count_since(week_start),
        "month": count_since(today.replace(day=1)),
        "year": count_since(today.replace(month=1, day=1)),
        "all_time": sum(counts.values()),
        "week_start": week_start.isoformat(),
    }
    feed = [dict(r) for r in conn.execute(
        "SELECT id, called_at, name, phone, client_id, outcome FROM dialer_calls WHERE call_date = ? "
        "ORDER BY called_at DESC, id DESC LIMIT 500",
        (today_s,),
    ).fetchall()]
    appointments_total = conn.execute(
        "SELECT COUNT(*) FROM dialer_calls WHERE outcome = 'appointment' AND call_date >= ?", (start_s,)
    ).fetchone()[0]
    conn.close()

    # Walk every tracked day before today: each adds what it owes, then that
    # day's calls pay off the oldest open days first. What's left is the backlog.
    open_days = []   # [date, owed, remaining]
    rows = []
    if started:
        day = datetime.strptime(start_s, "%Y-%m-%d").date()
        while day < today:
            d = day.isoformat()
            owed = _goal_for_day(plan, d)
            if owed:
                open_days.append([d, owed, owed])
            left = counts.get(d, 0)
            for od in open_days:
                if left <= 0:
                    break
                pay = min(od[2], left)
                od[2] -= pay
                left -= pay
            open_days = [od for od in open_days if od[2] > 0]
            day += timedelta(days=1)
        goal_today = _goal_for_day(plan, today_s)
        open_days.append([today_s, goal_today, goal_today])
        left = counts.get(today_s, 0)
        for d, owed, remaining in open_days:
            pay = min(remaining, max(left, 0))
            left -= pay
            rows.append({
                "date": d, "owed": owed, "is_today": d == today_s,
                "short_at_start": remaining,     # what this row needed when today began
                "made_today": pay,
                "remaining": remaining - pay,
                "done": remaining - pay == 0,
            })
    else:
        goal_today = 0
    backlog = sum(r["short_at_start"] for r in rows if not r["is_today"])
    required = sum(r["short_at_start"] for r in rows)
    first_year = int(start_s[:4])
    return {
        "goal": goal_today,
        "daily_goal": int(plan["hist"][-1]["goal"]),
        "start_date": start_s,
        "started": started,
        "today_off": _off_label(plan, today_s),
        "today_half": (plan["half"].get(today_s) if not _off_label(plan, today_s) else None),
        "today": today_s,
        "made_today": stats["today"],
        "backlog": backlog,
        "required_today": required,
        "remaining_today": sum(r["remaining"] for r in rows),
        "rows": rows,
        "stats": stats,
        "feed": feed,
        "funnel": _funnel(feed),
        "streak": _call_streak(plan, counts, today),
        "heatmap": _call_heatmap(plan, counts, today),
        "badges": _call_badges(plan, counts, today, stats["all_time"], appointments_total),
        "years": list(range(max(first_year, 2000), today.year + 1))[::-1] or [today.year],
        "alerts_enabled": call_goal_alerts_enabled(),
    }


def get_call_year(year: int) -> dict:
    """One calendar year of the call tracker: totals, a month-by-month table
    and a full-year calendar. Only days since tracking started count."""
    year = int(year)
    plan = _goal_plan()
    today = _today()
    y0, y1 = date(year, 1, 1), date(year, 12, 31)
    lo = max(y0.isoformat(), plan["start"])
    conn = get_conn()
    calls = [dict(r) for r in conn.execute(
        "SELECT call_date, outcome FROM dialer_calls WHERE call_date BETWEEN ? AND ?", (lo, y1.isoformat())
    ).fetchall()] if lo <= y1.isoformat() else []
    conn.close()
    counts = {}
    for c in calls:
        counts[c["call_date"]] = counts.get(c["call_date"], 0) + 1
    months = []
    for m in range(1, 13):
        prefix = f"{year}-{m:02d}"
        mc = [c for c in calls if c["call_date"].startswith(prefix)]
        f = _funnel(mc)
        days_hit = days_goal = 0
        d = date(year, m, 1)
        while d.month == m and d <= today:
            ds = d.isoformat()
            g = _goal_for_day(plan, ds)
            if g:
                days_goal += 1
                if counts.get(ds, 0) >= g:
                    days_hit += 1
            d += timedelta(days=1)
        months.append({"month": m, "calls": f["dials"], "conversations": f["conversations"],
                       "appointments": f["appointments"], "goal_days": days_goal, "days_hit": days_hit})
    f = _funnel(calls)
    return {
        "year": year,
        "start_date": plan["start"],
        "totals": {"calls": f["dials"], "conversations": f["conversations"], "appointments": f["appointments"],
                   "goal_days": sum(m["goal_days"] for m in months), "days_hit": sum(m["days_hit"] for m in months),
                   "best_day": max(counts.values()) if counts else 0},
        "months": months,
        "heatmap": _call_heatmap(plan, counts, today, year=year),
    }


def get_last_called_map() -> dict:
    """When each number / CRM client was last called, and how many times, for
    sorting a Dialer list by "last called" or "times called". by_phone is
    keyed by _normalize_phone_key() and covers every Dialer call (CRM client
    or not); by_client is each client's own last_called_at. Values are ISO
    "YYYY-MM-DDTHH:MM:SS" Miami times. count_by_phone / count_by_client are
    call counts (skips never count): a client's count is every Dialer call
    tied to them plus unlinked calls to their number, or their own call
    history if that's larger (build order #251)."""
    conn = get_conn()
    by_phone, by_client = {}, {}
    count_by_phone, count_by_client = {}, {}
    unlinked_by_phone = {}
    for r in conn.execute("SELECT phone, client_id, COUNT(*) AS n FROM dialer_calls "
                          "GROUP BY phone, client_id").fetchall():
        k = _normalize_phone_key(r["phone"])
        if k:
            count_by_phone[k] = count_by_phone.get(k, 0) + r["n"]
        if r["client_id"]:
            ck = str(r["client_id"])
            count_by_client[ck] = count_by_client.get(ck, 0) + r["n"]
        elif k:
            unlinked_by_phone[k] = unlinked_by_phone.get(k, 0) + r["n"]
    for r in conn.execute("SELECT id, phone FROM clients WHERE phone IS NOT NULL AND phone != ''").fetchall():
        k = _normalize_phone_key(r["phone"])
        if k and unlinked_by_phone.get(k):
            ck = str(r["id"])
            count_by_client[ck] = count_by_client.get(ck, 0) + unlinked_by_phone[k]
    for r in conn.execute("SELECT client_id, COUNT(*) AS n FROM call_log "
                          "WHERE COALESCE(kind, 'call') = 'call' GROUP BY client_id").fetchall():
        if r["client_id"]:
            ck = str(r["client_id"])
            count_by_client[ck] = max(count_by_client.get(ck, 0), r["n"])

    def keep(d, k, at):
        if k and at and (k not in d or at > d[k]):
            d[k] = at

    for r in conn.execute("SELECT phone, client_id, MAX(called_at) AS at FROM dialer_calls "
                          "GROUP BY phone, client_id").fetchall():
        keep(by_phone, _normalize_phone_key(r["phone"]), r["at"])
        if r["client_id"]:
            keep(by_client, str(r["client_id"]), r["at"])
    for r in conn.execute("SELECT id, phone, last_called_at FROM clients "
                          "WHERE last_called_at IS NOT NULL AND last_called_at != ''").fetchall():
        keep(by_client, str(r["id"]), r["last_called_at"])
        keep(by_phone, _normalize_phone_key(r["phone"]), r["last_called_at"])
    # Notes per CRM client, and the same count keyed by that client's phone
    # number, so a dial entry the list hasn't matched to the CRM yet still
    # sorts by its notes (build order #267).
    notes_by_client, notes_by_phone = {}, {}
    note_counts = _note_counts(conn)
    for r in conn.execute("SELECT id, phone FROM clients").fetchall():
        n = note_counts.get(r["id"], 0)
        if not n:
            continue
        notes_by_client[str(r["id"])] = n
        k = _normalize_phone_key(r["phone"])
        if k:
            notes_by_phone[k] = max(notes_by_phone.get(k, 0), n)
    conn.close()
    return {"by_phone": by_phone, "by_client": by_client,
            "count_by_phone": count_by_phone, "count_by_client": count_by_client,
            "notes_by_client": notes_by_client, "notes_by_phone": notes_by_phone}


def log_dialer_call(name: str = "", phone: str = "", client_id=None) -> dict:
    """One call placed from the Dialer, for any entry. If it's a CRM client
    it's also logged on that client (log_call: last called, call history,
    follow-up schedule), so the Dialer only has to make this one request."""
    name = (name or "").strip()[:200]
    phone = (phone or "").strip()[:60]
    now = _now()
    key = _normalize_phone_key(phone)
    conn = get_conn()
    try:
        cid = int(client_id) if client_id not in (None, "") else None
    except (TypeError, ValueError):
        cid = None
    if cid is not None and not conn.execute("SELECT 1 FROM clients WHERE id = ?", (cid,)).fetchone():
        cid = None
    if cid is None and key:
        # The Dialer may not have matched this number to a CRM client yet (or
        # the entry came from a lookup list): find them by phone ourselves so
        # the call still counts as theirs (build order #215).
        for r in conn.execute("SELECT id, phone FROM clients WHERE phone IS NOT NULL AND phone != ''").fetchall():
            if _normalize_phone_key(r["phone"]) == key:
                cid = r["id"]
                break
    duplicate_of = None
    if key:
        cutoff = (now - timedelta(seconds=DIALER_CALL_DEDUP_SECONDS)).isoformat(timespec="seconds")
        for r in conn.execute("SELECT id, phone FROM dialer_calls WHERE called_at >= ? ORDER BY id DESC",
                              (cutoff,)).fetchall():
            if _normalize_phone_key(r["phone"]) == key:
                duplicate_of = r["id"]
                break
    if duplicate_of:
        conn.close()
        return {"id": duplicate_of, "duplicate": True, "client": get_client(cid) if cid else None,
                "goal": get_call_goal_status()}
    cur = conn.execute(
        "INSERT INTO dialer_calls (called_at, call_date, name, phone, client_id) VALUES (?, ?, ?, ?, ?)",
        (now.isoformat(timespec="seconds"), now.date().isoformat(), name, phone, cid),
    )
    call_id = cur.lastrowid
    conn.commit()
    conn.close()
    client = log_call(cid) if cid else None
    if not cid:
        on_data_changed("dialer call logged", name or phone)
    return {"id": call_id, "duplicate": False, "client": client, "goal": get_call_goal_status(),
            "called_at": now.isoformat(timespec="seconds")}


DIALER_OUTCOMES = {
    "no_answer": "No answer",
    "voicemail": "Voicemail",
    "talked": "Talked",
    "appointment": "Appointment set",
    "bad_number": "Bad number",
}
CONVERSATION_OUTCOMES = ("talked", "appointment")


def _funnel(calls) -> dict:
    out = {"dials": len(calls), "conversations": 0, "appointments": 0, "unmarked": 0}
    for key in DIALER_OUTCOMES:
        out[key] = 0
    for c in calls:
        o = c.get("outcome")
        if o in DIALER_OUTCOMES:
            out[o] += 1
            if o in CONVERSATION_OUTCOMES:
                out["conversations"] += 1
            if o == "appointment":
                out["appointments"] += 1
        else:
            out["unmarked"] += 1
    return out


def set_dialer_call_outcome(call_id: int, outcome) -> dict:
    """How a Dialer call went. 'bad_number' on a CRM client's call also takes
    that number off the client (it's kept in a note, so nothing is lost)."""
    outcome = (outcome or "").strip() or None
    if outcome is not None and outcome not in DIALER_OUTCOMES:
        raise RuntimeError("Unknown call outcome.")
    conn = get_conn()
    row = conn.execute("SELECT * FROM dialer_calls WHERE id = ?", (call_id,)).fetchone()
    if not row:
        conn.close()
        return None
    conn.execute("UPDATE dialer_calls SET outcome = ? WHERE id = ?", (outcome, call_id))
    phone_removed = False
    client = None
    if outcome == "bad_number" and row["client_id"]:
        c = conn.execute("SELECT * FROM clients WHERE id = ?", (row["client_id"],)).fetchone()
        if c and c["phone"] and _normalize_phone_key(c["phone"]) == _normalize_phone_key(row["phone"]):
            conn.execute("UPDATE clients SET phone = NULL WHERE id = ?", (c["id"],))
            phone_removed = True
    conn.commit()
    conn.close()
    if phone_removed:
        add_note(row["client_id"], f"❌ Bad number removed: {row['phone']} (marked from the Dialer)")
    else:
        on_data_changed("call outcome", f"{row['name'] or row['phone']}: {DIALER_OUTCOMES.get(outcome, 'cleared')}")
    if row["client_id"]:
        client = get_client(row["client_id"])
    return {"id": call_id, "outcome": outcome, "phone_removed": phone_removed,
            "client": client, "goal": get_call_goal_status()}


# ---- streaks + badges ----

def _day_hit(plan, counts, day_s) -> bool:
    goal = _goal_for_day(plan, day_s)
    return goal > 0 and counts.get(day_s, 0) >= goal


def _call_streak(plan, counts, today) -> dict:
    """A day counts when its own calls reach that day's goal (stacked
    calls don't make a day harder to count). Today only adds to the streak
    once it's hit -- not having hit it yet doesn't break anything. No-work
    days are skipped: they never add to a streak or break one."""
    today_s = today.isoformat()
    start = plan["start"]
    today_hit = _day_hit(plan, counts, today_s)
    cur = 0
    day = today - timedelta(days=1)
    while day.isoformat() >= start:
        d = day.isoformat()
        if _off_label(plan, d):
            day -= timedelta(days=1)
            continue
        if not _day_hit(plan, counts, d):
            break
        cur += 1
        day -= timedelta(days=1)
    if today_hit:
        cur += 1
    longest = run = 0
    if today_s >= start:
        day = datetime.strptime(start, "%Y-%m-%d").date()
        while day <= today:
            d = day.isoformat()
            if _off_label(plan, d):
                pass
            elif _day_hit(plan, counts, d):
                run += 1
                longest = max(longest, run)
            elif d != today_s:
                run = 0
            day += timedelta(days=1)
    return {"current": cur, "longest": max(longest, cur), "today_hit": today_hit}


def _call_heatmap(plan, counts, today, months=3, year=None) -> list:
    """Every day of whole calendar months, oldest first (the page draws one
    month calendar per month): this month and up to `months - 1` before it,
    never earlier than the month tracking started -- or, with `year`, all of
    that calendar year. Days before tracking started are marked `before`
    (drawn blank); Saturdays/Sundays are marked `weekend` (greyed out)."""
    if year:
        start, end = date(year, 1, 1), date(year, 12, 31)
    else:
        y, m = today.year, today.month - (months - 1)
        while m < 1:
            y, m = y - 1, m + 12
        tracking = datetime.strptime(plan["start"], "%Y-%m-%d").date()
        start = max(date(y, m, 1), tracking.replace(day=1))
        nxt = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        end = nxt - timedelta(days=1)
    out = []
    day = start
    while day <= end:
        d = day.isoformat()
        goal = _goal_for_day(plan, d)
        n = counts.get(d, 0) if d >= plan["start"] else 0
        out.append({"date": d, "count": n, "goal": goal, "future": day > today,
                    "before": d < plan["start"], "off": _off_label(plan, d),
                    "half": plan["half"].get(d) if not _off_label(plan, d) else None,
                    "weekend": day.weekday() >= 5,
                    "hit": goal > 0 and n >= goal})
        day += timedelta(days=1)
    return out


CALL_BADGES = [
    ("first_day", "🎯", "First goal day", "Hit your daily call goal once"),
    ("hundred_day", "💯", "100-call day", "Make 100 calls in a single day"),
    ("streak_7", "🔥", "7-day streak", "Hit your goal 7 days in a row"),
    ("streak_30", "🏆", "30-day streak", "Hit your goal 30 days in a row"),
    ("streak_100", "👑", "100-day streak", "Hit your goal 100 days in a row"),
    ("calls_1000", "📞", "1,000 calls", "Make 1,000 calls from the Dialer"),
    ("calls_5000", "🚀", "5,000 calls", "Make 5,000 calls from the Dialer"),
    ("calls_10000", "🌟", "10,000 calls", "Make 10,000 calls from the Dialer"),
    ("first_appt", "📅", "First appointment", "Set an appointment from a Dialer call"),
    ("appts_25", "🗓", "25 appointments", "Set 25 appointments from Dialer calls"),
]


def _call_badges(plan, counts, today, all_time, appointments_total) -> list:
    streak = _call_streak(plan, counts, today)
    best_day = max(counts.values()) if counts else 0
    any_hit = any(_day_hit(plan, counts, d) for d in counts)
    earned = {
        "first_day": any_hit,
        "hundred_day": best_day >= 100,
        "streak_7": streak["longest"] >= 7,
        "streak_30": streak["longest"] >= 30,
        "streak_100": streak["longest"] >= 100,
        "calls_1000": all_time >= 1000,
        "calls_5000": all_time >= 5000,
        "calls_10000": all_time >= 10000,
        "first_appt": appointments_total >= 1,
        "appts_25": appointments_total >= 25,
    }
    return [{"key": k, "emoji": e, "label": label, "how": how, "earned": bool(earned[k])}
            for k, e, label, how in CALL_BADGES]


def new_badges_to_announce() -> list:
    """Badges earned since the last check (for a push). The first check ever
    just records what's already earned, so updating doesn't send a pile."""
    earned = [b for b in get_call_goal_status()["badges"] if b["earned"]]
    raw = _get_setting("announced_badges")
    if raw is None:
        _set_setting("announced_badges", json.dumps([b["key"] for b in earned]))
        return []
    try:
        known = set(json.loads(raw))
    except ValueError:
        known = set()
    fresh = [b for b in earned if b["key"] not in known]
    if fresh:
        _set_setting("announced_badges", json.dumps(sorted(known | {b["key"] for b in fresh})))
    return fresh


# ---- phone alerts for the call goal ----

def call_goal_alerts_enabled() -> bool:
    return (_get_setting("call_goal_alerts_enabled") or "1") == "1"


def set_call_goal_alerts_enabled(enabled: bool):
    _set_setting("call_goal_alerts_enabled", "1" if enabled else "0")


def _claim_once(token: str) -> bool:
    """True the first time a token is seen (saved, so a redeploy can't send
    the same alert twice). Keeps the last 200 tokens."""
    try:
        seen = json.loads(_get_setting("sent_alert_tokens") or "[]")
    except ValueError:
        seen = []
    if token in seen:
        return False
    seen.append(token)
    _set_setting("sent_alert_tokens", json.dumps(seen[-200:]))
    return True


CALL_GOAL_ALERT_TIMES = (("noon", 12, 0), ("evening", 17, 0), ("night", 21, 0))
ALERT_GRACE_MINUTES = 60


def due_call_goal_alerts(now=None) -> list:
    """(title, body) pushes due right now: noon / 5 PM / 9 PM progress
    checks while the goal isn't met, and one 🔥 the moment it is (before
    9 PM). Each fires at most once per day."""
    if not call_goal_alerts_enabled():
        return []
    now = now or _now()
    st = get_call_goal_status()
    today_s = st["today"]
    out = []
    remaining, made, req = st["remaining_today"], st["made_today"], st["required_today"]
    if req <= 0 or not st["started"] or st["today_off"]:
        return out
    if remaining == 0:
        if (now.hour, now.minute) < (21, 0) and _claim_once(f"{today_s}:goal_hit"):
            streak = st["streak"]["current"]
            body = f"Goal hit — {made} calls by {_format_time_spoken(now.strftime('%H:%M'))}."
            if streak > 1:
                body += f" {streak}-day streak, keep it going."
            out.append(("URTO — 🔥 Goal hit", body))
        return out
    for key, h, m in CALL_GOAL_ALERT_TIMES:
        slot = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if not (slot <= now < slot + timedelta(minutes=ALERT_GRACE_MINUTES)):
            continue
        if not _claim_once(f"{today_s}:{key}"):
            continue
        if key == "noon":
            body = f"You're at {made}/{req}. {remaining} to go."
        elif key == "evening":
            body = f"{remaining} call{'s' if remaining != 1 else ''} left before tonight ({made}/{req} so far)."
        else:
            tomorrow = (_today() + timedelta(days=1)).isoformat()
            body = (f"You're {remaining} short today — they stack onto tomorrow "
                    f"({remaining + _goal_for_day(_goal_plan(), tomorrow)} total).")
        out.append(("URTO — Daily Calls", body))
    return out


# ---- weekly scorecard ----

SCORECARD_METRICS = [
    # key, label, default target, lower_is_better
    ("calls", "Calls made", None, False),
    ("conversations", "Conversations", 50, False),
    ("appointments", "Appointments set", 3, False),
    ("followups_done", "CRM follow-ups called", 25, False),
    ("followups_overdue", "Follow-ups overdue", 0, True),
    ("new_clients", "New clients added", 10, False),
    ("notes", "Notes logged", 20, False),
    ("deals_advanced", "Deals moved on the Chessboard", 2, False),
    ("closings", "Closings", 0, False),
    ("commission", "Commission earned", 0, False),
]


def get_scorecard_targets() -> dict:
    try:
        saved = json.loads(_get_setting("scorecard_targets") or "{}")
    except ValueError:
        saved = {}
    out = {}
    for key, _label, default, _lower in SCORECARD_METRICS:
        v = saved.get(key, default)
        out[key] = None if v in (None, "") else float(v)
    return out


def set_scorecard_targets(targets: dict) -> dict:
    clean = {}
    keys = {m[0] for m in SCORECARD_METRICS}
    for key, value in (targets or {}).items():
        if key not in keys:
            continue
        if value in (None, ""):
            clean[key] = None
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise RuntimeError("Targets have to be numbers.")
        if v < 0:
            raise RuntimeError("Targets can't be negative.")
        clean[key] = v
    current = get_scorecard_targets()
    current.update(clean)
    _set_setting("scorecard_targets", json.dumps(current))
    on_data_changed("scorecard targets changed")
    return current


def _week_bounds(week_start):
    if isinstance(week_start, str) and week_start:
        d = datetime.strptime(week_start, "%Y-%m-%d").date()
    else:
        d = _today()
    start = d - timedelta(days=d.weekday())
    return start, start + timedelta(days=4)   # the scorecard week is Mon-Fri


def _scorecard_values(conn, start, end) -> dict:
    s, e = start.isoformat(), end.isoformat()
    calls = conn.execute("SELECT outcome FROM dialer_calls WHERE call_date BETWEEN ? AND ?", (s, e)).fetchall()
    f = _funnel([dict(r) for r in calls])
    followups_done = conn.execute(
        "SELECT COUNT(*) FROM call_log WHERE kind = 'call' AND substr(called_at, 1, 10) BETWEEN ? AND ?", (s, e)
    ).fetchone()[0]
    new_clients = conn.execute(
        "SELECT COUNT(*) FROM clients WHERE substr(created_at, 1, 10) BETWEEN ? AND ?", (s, e)
    ).fetchone()[0]
    notes = conn.execute(
        "SELECT COUNT(*) FROM notes WHERE substr(created_at, 1, 10) BETWEEN ? AND ? "
        "AND text NOT LIKE '%Chessboard:%' AND text NOT LIKE '❌ Bad number removed%'", (s, e)
    ).fetchone()[0]
    _adv = ("(detail LIKE '%advanced to%' OR detail LIKE '%Promoted from pawn%' OR detail LIKE '%promoted to Queen%' "
            "OR detail LIKE '%Placed on the board%' OR detail LIKE '%captured off the board%')")
    deals_advanced = conn.execute(
        "SELECT COUNT(*) FROM activity_log WHERE action = 'chessboard move' "
        "AND substr(at, 1, 10) BETWEEN ? AND ? AND " + _adv, (s, e)
    ).fetchone()[0]
    # Moves made before Chessboard stopped writing notes were counted from those notes.
    deals_advanced += conn.execute(
        "SELECT COUNT(*) FROM notes WHERE substr(created_at, 1, 10) BETWEEN ? AND ? AND text LIKE '%Chessboard:%' "
        "AND (text LIKE '%advanced to%' OR text LIKE '%Promoted from pawn%' OR text LIKE '%promoted to Queen%' "
        "OR text LIKE '%Placed on the board%' OR text LIKE '%captured off the board%')", (s, e)
    ).fetchone()[0]
    closing_days = {}
    commission = 0.0
    for r in conn.execute(
        "SELECT id, closed_date, transaction_id, amount FROM commission_entries "
        "WHERE closed_date IS NOT NULL AND substr(closed_date, 1, 10) BETWEEN ? AND ?", (s, e)
    ).fetchall():
        closing_days[("t", r["transaction_id"]) if r["transaction_id"] else ("c", r["id"])] = 1
        commission += float(r["amount"] or 0)
    today_s = _today().isoformat()
    for r in conn.execute(
        "SELECT id FROM transactions WHERE closing_date IS NOT NULL "
        "AND substr(closing_date, 1, 10) BETWEEN ? AND ? AND substr(closing_date, 1, 10) <= ?", (s, e, today_s)
    ).fetchall():
        closing_days[("t", r["id"])] = 1
    return {
        "calls": f["dials"], "conversations": f["conversations"], "appointments": f["appointments"],
        "followups_done": followups_done, "new_clients": new_clients, "notes": notes,
        "deals_advanced": deals_advanced, "closings": len(closing_days), "commission": round(commission, 2),
        "_funnel": f,
    }


NO_WORK_TARGET_CUT = 0.20   # each missed weekday takes 20% off that week's 5-day targets


def _week_missed_days(plan, start, end) -> list:
    """Weekdays that cut the week's targets: every weekday marked off (a full
    20% cut), every half day (half of that), plus the weekdays before
    tracking started (the inception week's Mon/Tue). Weekends never count --
    the week's targets are already a 5-day week."""
    out = []
    day = start
    while day <= end:
        d = day.isoformat()
        if day.weekday() >= 5:
            pass
        elif d in plan["off"]:
            out.append({"date": d, "label": plan["off"][d], "cut": 1.0})
        elif d < plan["start"]:
            out.append({"date": d, "label": "Before tracking started", "cut": 1.0})
        elif d in plan.get("half", {}):
            out.append({"date": d, "label": plan["half"][d], "cut": 0.5, "half": True})
        day += timedelta(days=1)
    return out


def _overdue_now() -> int:
    return len([c for c in list_clients() if c["followup_status"] == "overdue"])


def get_weekly_scorecard(week_start=None) -> dict:
    start, end = _week_bounds(week_start)
    today = _today()
    if start > today:
        raise RuntimeError("That week hasn't started yet.")
    plan = _goal_plan()
    tracking_start = datetime.strptime(plan["start"], "%Y-%m-%d").date()
    first_week = tracking_start - timedelta(days=tracking_start.weekday())
    is_current = start <= today <= start + timedelta(days=6)   # still "this week" over the weekend
    prev = start - timedelta(days=7)
    nav = {
        "week_start": start.isoformat(), "week_end": end.isoformat(), "is_current": is_current,
        "tracking_start": plan["start"],
        "prev_week": prev.isoformat() if prev >= first_week else None,
        "next_week": (start + timedelta(days=7)).isoformat() if start + timedelta(days=7) <= today else None,
    }
    if end < tracking_start:
        return {**nav, "before_tracking": True, "metrics": [], "green": 0, "colored": 0,
                "funnel": _funnel([]), "missed_days": [], "target_factor": 1.0}
    counted_from = max(start, tracking_start)
    conn = get_conn()
    vals = _scorecard_values(conn, counted_from, end)
    snap = conn.execute("SELECT data FROM weekly_scorecards WHERE week_start = ?", (start.isoformat(),)).fetchone()
    conn.close()
    if is_current:
        vals["followups_overdue"] = _overdue_now()
    elif snap:
        try:
            vals["followups_overdue"] = json.loads(snap["data"]).get("followups_overdue")
        except ValueError:
            vals["followups_overdue"] = None
    else:
        vals["followups_overdue"] = None
    missed = _week_missed_days(plan, start, end)
    factor = max(0.0, 1.0 - NO_WORK_TARGET_CUT * min(sum(m.get("cut", 1.0) for m in missed), 5))
    full_week_calls = 0   # Mon-Fri goals; weekends are off
    for i in range(5):
        d = (start + timedelta(days=i)).isoformat()
        g = int(plan["hist"][0]["goal"])
        for h in plan["hist"]:
            if h["from"] <= d:
                g = int(h["goal"])
        full_week_calls += g
    targets = get_scorecard_targets()
    metrics = []
    green = colored = 0
    for key, label, _default, lower in SCORECARD_METRICS:
        value = vals.get(key)
        base = targets.get(key)
        if key == "calls" and base is None:
            base = full_week_calls
        target = base
        if base is not None and not lower and factor < 1:
            target = round(base * factor, 2) if key == "commission" else round(base * factor)
        good = None
        if value is not None and target is not None:
            if lower:
                good = value <= target
            elif target > 0:
                good = value >= target
        if good is not None:
            colored += 1
            green += 1 if good else 0
        metrics.append({"key": key, "label": label, "value": value, "target": target, "base_target": base,
                        "lower_is_better": lower, "good": good})
    return {**nav, "before_tracking": False, "counted_from": counted_from.isoformat(),
            "metrics": metrics, "green": green, "colored": colored, "funnel": vals["_funnel"],
            "missed_days": missed, "target_factor": factor}


def get_scorecard_history(weeks=8) -> list:
    start, _ = _week_bounds(None)
    out = []
    for i in range(weeks):
        sc = get_weekly_scorecard((start - timedelta(days=7 * i)).isoformat())
        if sc["before_tracking"]:
            break
        out.append({"week_start": sc["week_start"], "green": sc["green"], "colored": sc["colored"],
                    "values": {m["key"]: m["value"] for m in sc["metrics"]},
                    "good": {m["key"]: m["good"] for m in sc["metrics"]}})
    return out


def save_weekly_scorecard_snapshot(week_start=None) -> dict:
    sc = get_weekly_scorecard(week_start)
    if sc["before_tracking"]:
        return sc
    data = {m["key"]: m["value"] for m in sc["metrics"]}
    conn = get_conn()
    conn.execute(
        "INSERT INTO weekly_scorecards (week_start, data, saved_at) VALUES (?, ?, ?) "
        "ON CONFLICT(week_start) DO UPDATE SET data = excluded.data, saved_at = excluded.saved_at",
        (sc["week_start"], json.dumps(data), _now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()
    return sc


SCORECARD_PUSH_DOW, SCORECARD_PUSH_AT = 4, (21, 30)   # Friday, 9:30 PM Miami


def due_weekly_scorecard_push(now=None):
    """(title, body) once on Friday between 9:30 and 11 PM, when the Mon-Fri
    week is done: saves the week's snapshot and sums it up. None any other
    time."""
    now = now or _now()
    if now.weekday() != SCORECARD_PUSH_DOW or not (SCORECARD_PUSH_AT <= (now.hour, now.minute) < (23, 0)):
        return None
    start, _ = _week_bounds(None)
    if not _claim_once(f"scorecard:{start.isoformat()}"):
        return None
    sc = save_weekly_scorecard_snapshot(start.isoformat())
    if sc["before_tracking"]:
        return None
    vals = {m["key"]: m for m in sc["metrics"]}
    calls = vals["calls"]
    body = (f"{calls['value']}/{int(calls['target'] or 0)} calls, {vals['conversations']['value']} conversations, "
            f"{vals['appointments']['value']} appointments. {sc['green']} of {sc['colored']} green. Tap for your scorecard.")
    return ("URTO — 📋 Your week", body)


def delete_dialer_call(call_id: int) -> bool:
    """Takes a mis-click back off the count. Only the daily count -- a CRM
    client's own call history isn't touched."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM dialer_calls WHERE id = ?", (call_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute("DELETE FROM dialer_calls WHERE id = ?", (call_id,))
    conn.commit()
    conn.close()
    on_data_changed("dialer call removed", row["name"] or row["phone"])
    return True


# ===================== Commission Tracker =====================

_COMMISSION_AUTO_BUMP_THRESHOLD = 6
_COMMISSION_AUTO_BUMP_SPLIT = 90.0
_DEFAULT_BROKERAGE = "LUXE Properties"


def get_commission_settings() -> dict:
    default_split_pct = float(_get_setting("commission_split_pct") or 80)
    current_brokerage = _get_setting("commission_current_brokerage") or _DEFAULT_BROKERAGE
    # Same count _maybe_auto_bump_commission_split() checks -- exposed here
    # so the Commission Tracker's brokerage card can render a real "N of 6
    # deals" progress tracker instead of Mario having to intuit it (see
    # build order #109). Capped at the threshold for display purposes; the
    # real count can keep growing past it once already unlocked, but the
    # tracker should show "6 of 6 (unlocked)," not "11 of 6."
    conn = get_conn()
    deals_closed = conn.execute(
        "SELECT COUNT(*) AS c FROM commission_entries WHERE brokerage = ?",
        (current_brokerage,),
    ).fetchone()["c"]
    conn.close()
    return {
        "default_split_pct": default_split_pct,
        "current_brokerage": current_brokerage,
        "deals_closed_at_brokerage": deals_closed,
        "auto_bump_threshold": _COMMISSION_AUTO_BUMP_THRESHOLD,
        "auto_bump_split_pct": _COMMISSION_AUTO_BUMP_SPLIT,
        "split_unlocked": default_split_pct >= _COMMISSION_AUTO_BUMP_SPLIT,
    }


def set_commission_default_split(pct: float):
    _set_setting("commission_split_pct", str(pct))


def set_commission_current_brokerage(name: str):
    _set_setting("commission_current_brokerage", name or _DEFAULT_BROKERAGE)


def _maybe_auto_bump_commission_split():
    """Mario: once 6 closings under his CURRENT brokerage exist, his split
    automatically moves to 90% for every deal from then on (a real
    brokerage-tenure milestone he described). Deliberately counts every
    commission entry tagged with the current brokerage, whether it was
    auto-added from closing a Transaction Manager deal or backfilled by
    hand -- either way it's a real closing under that brokerage. Only ever
    moves the default UP, never back down automatically; a downward
    correction (e.g. a mistaken entry) is something Mario would do himself
    via the Save Split button, not something this should ever undo on its
    own. Already-recorded entries are never touched -- split_pct is
    captured per-entry at creation time, so this can't retroactively
    change history."""
    settings = get_commission_settings()
    if settings["default_split_pct"] >= _COMMISSION_AUTO_BUMP_SPLIT:
        return
    conn = get_conn()
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM commission_entries WHERE brokerage = ?",
        (settings["current_brokerage"],),
    ).fetchone()["c"]
    conn.close()
    if count >= _COMMISSION_AUTO_BUMP_THRESHOLD:
        set_commission_default_split(_COMMISSION_AUTO_BUMP_SPLIT)


_COMMISSION_SORTS = {
    "date_desc": "closed_date DESC, id DESC",
    "date_asc": "closed_date ASC, id ASC",
    "amount_desc": "amount DESC, id DESC",
    "amount_asc": "amount ASC, id ASC",
}


def get_commission_entry(entry_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def list_commission_entries(sort: str = "date_desc", limit: int = 20, offset: int = 0, year=None) -> dict:
    """`year` (e.g. 2026) limits everything -- the list, the totals and the
    breakdown -- to entries that closed in that calendar year. None/"all"
    is all time."""
    order_sql = _COMMISSION_SORTS.get(sort, _COMMISSION_SORTS["date_desc"])
    where, args = "", []
    if year not in (None, "", "all"):
        try:
            where, args = " WHERE substr(closed_date, 1, 4) = ?", [f"{int(year):04d}"]
        except (TypeError, ValueError):
            pass
    conn = get_conn()
    total = conn.execute("SELECT COUNT(*) AS c FROM commission_entries" + where, args).fetchone()["c"]
    lifetime_total = conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM commission_entries" + where, args).fetchone()["s"]
    # Gross sales/rent total across every entry that actually has a
    # sale_price on record -- NULL entries (created before build order #104
    # added this field) are simply excluded from the sum via SUM()'s own
    # NULL-skipping behavior, not counted as $0.
    lifetime_sale_total = conn.execute(
        "SELECT COALESCE(SUM(sale_price), 0) AS s FROM commission_entries" + where, args).fetchone()["s"]
    # Income + deal-count breakdown by who Mario represented, for the whole
    # selected period -- independent of the current page/sort, so the
    # percentages never depend on which page happens to be loaded.
    by_representation = {k: {"count": 0, "amount": 0.0, "sale_amount": 0.0} for k in _REPRESENTED_AS_VALUES}
    for row in conn.execute(
        "SELECT represented_as, COUNT(*) AS c, COALESCE(SUM(amount), 0) AS s, "
        "COALESCE(SUM(sale_price), 0) AS sale_s FROM commission_entries" + where + " GROUP BY represented_as", args
    ).fetchall():
        key = row["represented_as"] if row["represented_as"] in by_representation else "seller"
        by_representation[key]["count"] += row["c"]
        by_representation[key]["amount"] += row["s"]
        by_representation[key]["sale_amount"] += row["sale_s"]
    rows = conn.execute(
        f"SELECT * FROM commission_entries{where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
        args + [limit, offset],
    ).fetchall()
    years = sorted({int(r["y"]) for r in conn.execute(
        "SELECT DISTINCT substr(closed_date, 1, 4) AS y FROM commission_entries WHERE closed_date IS NOT NULL"
    ).fetchall() if (r["y"] or "").isdigit()} | {_today().year}, reverse=True)
    conn.close()
    return {
        "entries": [dict(r) for r in rows],
        "total": total,
        "lifetime_total": lifetime_total,
        "lifetime_sale_total": lifetime_sale_total,
        "by_representation": by_representation,
        "has_more": offset + len(rows) < total,
        "year": None if not where else int(args[0]),
        "years": years,
    }


_REPRESENTED_AS_VALUES = ("seller", "buyer", "landlord", "tenant")


def create_commission_entry(title: str, description: str = "", amount: float = 0.0, split_pct: float = None,
                             closed_date: str = None, transaction_id: int = None, brokerage: str = None,
                             seller_names: str = None, buyers_agent: str = None, co_listing_agent: str = None,
                             deal_type: str = "sale", represented_as: str = "seller", file_storage=None,
                             sale_price: float = None) -> dict:
    settings = get_commission_settings()
    if split_pct is None:
        split_pct = settings["default_split_pct"]
    if not brokerage:
        brokerage = settings["current_brokerage"]
    closed_date = closed_date or _today().isoformat()
    if deal_type not in ("sale", "rental"):
        deal_type = "sale"
    if represented_as not in _REPRESENTED_AS_VALUES:
        represented_as = "seller"
    file_filename = file_original_name = None
    if file_storage and getattr(file_storage, "filename", None):
        file_filename, file_original_name = _store_upload(file_storage, COMMISSION_FILES_DIR)
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO commission_entries (transaction_id, title, description, amount, split_pct, brokerage, "
        "closed_date, seller_names, buyers_agent, co_listing_agent, deal_type, represented_as, file_filename, "
        "file_original_name, created_at, sale_price) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (transaction_id, title, description or "", amount, split_pct, brokerage, closed_date,
         seller_names or None, buyers_agent or None, co_listing_agent or None, deal_type, represented_as,
         file_filename, file_original_name, _now().isoformat(), sale_price),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("commission entry added", row["title"] if row else "")
    _maybe_auto_bump_commission_split()
    if file_filename:
        _instant_document_mirror()
    return dict(row)


def update_commission_entry(entry_id: int, title: str = None, description: str = None, amount: float = None,
                             split_pct: float = None, closed_date: str = None, brokerage: str = None,
                             seller_names: str = None, buyers_agent: str = None, co_listing_agent: str = None,
                             deal_type: str = None, represented_as: str = None, sale_price: float = None):
    """Every param defaults to None meaning "leave unchanged" -- EXCEPT the
    three optional deal-detail fields (seller_names/buyers_agent/
    co_listing_agent), where an explicit empty string IS a real value
    (Mario clearing a field he'd previously filled in) and must be told
    apart from None ("this field wasn't part of the request at all"). The
    route layer always sends the current form value (blank or not) for
    these three on every edit save, so this distinction works correctly.
    sale_price is a plain "None means unchanged" optional number, like
    amount/closed_date -- it's mandatory on the Add/Edit forms themselves,
    so the route layer never has a legitimate reason to omit it."""
    conn = get_conn()
    existing = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    if not existing:
        conn.close()
        return None
    if deal_type is not None and deal_type not in ("sale", "rental"):
        deal_type = existing["deal_type"]
    if represented_as is not None and represented_as not in _REPRESENTED_AS_VALUES:
        represented_as = existing["represented_as"]
    conn.execute(
        "UPDATE commission_entries SET title = ?, description = ?, amount = ?, split_pct = ?, closed_date = ?, "
        "brokerage = ?, seller_names = ?, buyers_agent = ?, co_listing_agent = ?, deal_type = ?, "
        "represented_as = ?, sale_price = ? WHERE id = ?",
        (
            title if title is not None else existing["title"],
            description if description is not None else existing["description"],
            amount if amount is not None else existing["amount"],
            split_pct if split_pct is not None else existing["split_pct"],
            closed_date if closed_date is not None else existing["closed_date"],
            brokerage if brokerage is not None else existing["brokerage"],
            seller_names if seller_names is not None else existing["seller_names"],
            buyers_agent if buyers_agent is not None else existing["buyers_agent"],
            co_listing_agent if co_listing_agent is not None else existing["co_listing_agent"],
            deal_type if deal_type is not None else existing["deal_type"],
            represented_as if represented_as is not None else existing["represented_as"],
            sale_price if sale_price is not None else existing["sale_price"],
            entry_id,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    conn.close()
    _maybe_auto_bump_commission_split()
    on_data_changed("commission entry updated")
    return dict(row)


def delete_commission_entry(entry_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    had_file = bool(row and row["file_filename"])
    if row and row["file_filename"]:
        _delete_stored_file(COMMISSION_FILES_DIR, row["file_filename"])
    conn.execute("DELETE FROM commission_entries WHERE id = ?", (entry_id,))
    conn.commit()
    conn.close()
    on_data_changed("commission entry deleted")
    if had_file:
        _instant_document_mirror()


def set_commission_entry_file(entry_id: int, file_storage):
    conn = get_conn()
    existing = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    if not existing:
        conn.close()
        return None
    if existing["file_filename"]:
        _delete_stored_file(COMMISSION_FILES_DIR, existing["file_filename"])
    stored, original = _store_upload(file_storage, COMMISSION_FILES_DIR)
    conn.execute("UPDATE commission_entries SET file_filename = ?, file_original_name = ? WHERE id = ?",
                 (stored, original, entry_id))
    conn.commit()
    row = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    conn.close()
    on_data_changed("commission entry file updated")
    _instant_document_mirror()
    return dict(row)


def remove_commission_entry_file(entry_id: int):
    conn = get_conn()
    existing = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    if not existing:
        conn.close()
        return None
    had_file = bool(existing["file_filename"])
    if existing["file_filename"]:
        _delete_stored_file(COMMISSION_FILES_DIR, existing["file_filename"])
    conn.execute("UPDATE commission_entries SET file_filename = NULL, file_original_name = NULL WHERE id = ?",
                 (entry_id,))
    conn.commit()
    row = conn.execute("SELECT * FROM commission_entries WHERE id = ?", (entry_id,)).fetchone()
    conn.close()
    on_data_changed("commission entry file removed")
    if had_file:
        _instant_document_mirror()
    return dict(row)


# ===================== Map tab (build order #173) =====================
# Mario: a real map of his market (Miami-Dade, Broward, the Keys) where every
# CRM client's house shows up in color, every Contact List he's traced as a
# community/building shows as an outlined area, and clicking a community
# shows its follow-up picture (+ commercial lease units for a CRE asset).
# Market stats (sales/listings) were deliberately left out for now -- see
# the build order for why (needs an MLS/IDX data license).

import map_geo  # noqa: E402  (kept beside the feature it serves)

ASSET_CLASSES = ["Retail", "Office", "Industrial / Flex", "Medical", "Multifamily", "Mixed-use", "Land", "Other"]
_geocode_lock = threading.Lock()


def _parse_boundary(text):
    if not text:
        return None
    try:
        pts = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(pts, list) or len(pts) < 3:
        return None
    return pts


def _point_in_polygon(lat, lng, poly) -> bool:
    """Plain ray-casting test. Treats lng as x and lat as y -- fine at the
    scale of one community (a few city blocks), where Earth's curvature is
    irrelevant."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i][0], poly[i][1]
        yj, xj = poly[j][0], poly[j][1]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
            if lng < x_cross:
                inside = not inside
        j = i
    return inside


# Everything the map places on its own. (table, address column, row filter,
# kind label). Closed transactions and BACKFILLED commission entries (ones
# not tied to a transaction -- a tied one is already represented by its
# transaction) become "closed deal" pins; the title is the address in both.
# A commission entry means a deal closed, so it gets a pin unless its own
# transaction is already a closed one (that pin is the transaction's). Closed
# deals come FIRST so a long queue of clients can never keep them waiting
# (build order #221).
_COMMISSION_PIN_WHERE = ("(transaction_id IS NULL OR transaction_id NOT IN "
                         "(SELECT id FROM transactions WHERE status = 'closed'))")
_GEO_TARGETS = [
    ("transactions", "title", "status = 'closed'", "transaction"),
    ("commission_entries", "title", _COMMISSION_PIN_WHERE, "commission"),
    ("clients", "address", "1=1", "client"),
]
_GEO_TABLE_BY_KIND = {kind: (table, col) for table, col, _, kind in _GEO_TARGETS}


def _needs_geo_sql(col, where):
    return (f"{col} IS NOT NULL AND TRIM({col}) != '' AND ({where}) "
            f"AND (geo_address IS NULL OR geo_address != {col})")


def _pending_geocode_count(conn) -> int:
    return sum(conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {_needs_geo_sql(c, w)}").fetchone()[0]
               for t, c, w, _ in _GEO_TARGETS)


def geocode_pending(time_budget: float = 8.0, max_items: int = 40) -> dict:
    """Places a small batch of not-yet-located clients/closed deals on the
    map, then returns -- the hosted server's background watcher calls this
    on a loop (so pins keep appearing with the map closed), and the Map tab
    calls it too while open for live progress. Only ever touches the
    lat/lng/geo_* columns, never anything Mario typed.

    Outcomes per address: placed ('ok'); a genuine no-match ('failed', shown
    for hand-placement); explicitly another state ('out_of_market', never
    looked up or shown); or deferred untouched when a provider hiccups.
    Every provider asking to slow down ends the batch with rate_limited."""
    if not _geocode_lock.acquire(blocking=False):
        return {"busy": True, "processed": 0, "remaining": None}
    processed = failed = deferred = rechecked = 0
    error = None
    rate_limited = False
    retry_after = None
    try:
        start = time.time()
        conn = get_conn()
        todo = []
        for table, col, where, _ in _GEO_TARGETS:
            todo += [(table, r["id"], r["addr"]) for r in conn.execute(
                f"SELECT id, {col} AS addr FROM {table} WHERE {_needs_geo_sql(col, where)} ORDER BY id LIMIT ?",
                (max_items,)).fetchall()]
        for table, row_id, addr in todo[:max_items]:
            if (processed or deferred) and time.time() - start > time_budget:
                break
            if map_geo.names_other_state(addr):
                conn.execute(f"UPDATE {table} SET lat=NULL, lng=NULL, geo_address=?, geo_status='out_of_market', geo_city='', geo_zip='', geo_source=NULL WHERE id=?",
                             (addr, row_id))
                conn.commit()
                processed += 1
                continue
            try:
                hit = map_geo.geocode_address(addr)
            except map_geo.RateLimited as e:
                rate_limited, retry_after, error = True, e.retry_after, str(e)
                break
            except RuntimeError as e:
                deferred += 1
                error = str(e)
                continue
            if hit:
                conn.execute(f"UPDATE {table} SET lat=?, lng=?, geo_address=?, geo_status='ok', geo_city=?, geo_zip=?, geo_source=? WHERE id=?",
                             (hit[0], hit[1], addr, hit[2], hit[3], (hit[4] if len(hit) > 4 else "geocoder"), row_id))
            else:
                conn.execute(f"UPDATE {table} SET lat=NULL, lng=NULL, geo_address=?, geo_status='failed', geo_city='', geo_zip='', geo_source=NULL WHERE id=?",
                             (addr, row_id))
                failed += 1
            conn.commit()
            processed += 1
        # Clients placed before build order #196 have a pin but no city/zip on
        # record. Once nothing else is waiting, look those up again quietly
        # (only geo_city/geo_zip are written -- the pin and status stay as
        # they are, and hand-placed pins are never touched).
        if not rate_limited and not deferred and time.time() - start < time_budget:
            backfill = conn.execute(
                "SELECT id, address FROM clients WHERE geo_status = 'ok' AND geo_zip IS NULL "
                "AND geo_address = address ORDER BY id LIMIT ?", (max_items,)).fetchall()
            for r in backfill:
                if time.time() - start > time_budget:
                    break
                try:
                    hit = map_geo.geocode_address(r["address"])
                except (map_geo.RateLimited, RuntimeError):
                    break
                conn.execute("UPDATE clients SET geo_city=?, geo_zip=? WHERE id=?",
                             ((hit[2] if hit else ""), (hit[3] if hit else ""), r["id"]))
                conn.commit()
        # Pins placed by the free geocoders before build order #262 are
        # re-checked against the county records once nothing else is
        # waiting: the county's answer (the middle of the actual lot) moves
        # the pin; when the county records don't have the address, the pin
        # stays where it is. Hand-placed pins are never touched.
        if not rate_limited and not deferred and time.time() - start < time_budget:
            recheck = []
            for table, col, where, _ in _GEO_TARGETS:
                recheck += [(table, r["id"], r["addr"]) for r in conn.execute(
                    f"SELECT id, {col} AS addr FROM {table} WHERE geo_status = 'ok' AND geo_source IS NULL "
                    f"AND geo_address = {col} AND ({where}) ORDER BY id LIMIT ?", (max_items,)).fetchall()]
            for table, row_id, addr in recheck[:max_items]:
                if time.time() - start > time_budget:
                    break
                try:
                    hit = map_geo.county_locate(addr)
                except RuntimeError:
                    break
                if hit:
                    conn.execute(f"UPDATE {table} SET lat=?, lng=?, geo_city=?, geo_zip=?, geo_source='county' WHERE id=?",
                                 (hit[0], hit[1], hit[2], hit[3], row_id))
                    rechecked += 1
                else:
                    conn.execute(f"UPDATE {table} SET geo_source='geocoder' WHERE id=?", (row_id,))
                conn.commit()
        remaining = _pending_geocode_count(conn)
        conn.close()
    finally:
        _geocode_lock.release()
    if processed or rechecked:
        on_data_changed("map pins placed")
    return {"processed": processed, "failed": failed, "deferred": deferred, "remaining": remaining,
            "rechecked": rechecked,
            "rate_limited": rate_limited, "retry_after": retry_after,
            "error": error if (rate_limited or (deferred and not processed)) else None,
            "provider": map_geo.provider_name()}


# Kept so anything still calling the build-order-#173 name keeps working.
geocode_pending_clients = geocode_pending


def place_on_map_manually(kind, row_id, lat, lng) -> bool:
    if kind not in _GEO_TABLE_BY_KIND:
        raise ValueError("Unknown pin type.")
    lat, lng = float(lat), float(lng)
    if not map_geo.in_market(lat, lng):
        raise ValueError("That spot is outside Miami-Dade / Broward / the Keys.")
    table, col = _GEO_TABLE_BY_KIND[kind]
    conn = get_conn()
    cur = conn.execute(
        f"UPDATE {table} SET lat=?, lng=?, geo_address={col}, geo_status='manual', geo_city='', geo_zip='', geo_source='manual' WHERE id=?",
        (lat, lng, row_id),
    )
    conn.commit()
    conn.close()
    if not cur.rowcount:
        return False
    on_data_changed("pin placed by hand")
    return True


def place_client_manually(client_id, lat, lng) -> dict:
    if not place_on_map_manually("client", client_id, lat, lng):
        return None
    return get_client(client_id)


def _map_closings(conn) -> tuple:
    """(located closed deals, failed ones awaiting hand-placement)."""
    located, unplaced = [], []
    txns = conn.execute("SELECT * FROM transactions WHERE status = 'closed'").fetchall()
    for t in txns:
        ce = conn.execute(
            "SELECT * FROM commission_entries WHERE transaction_id = ? ORDER BY id LIMIT 1", (t["id"],)
        ).fetchone()
        item = {
            "kind": "transaction", "id": t["id"], "title": t["title"],
            "closed_date": t["closing_date"] or (ce["closed_date"] if ce else None),
            "sale_price": t["sale_price"] if t["sale_price"] is not None else (ce["sale_price"] if ce else None),
            "commission": ce["amount"] if ce else None,
            "deal_type": ce["deal_type"] if ce else ("rental" if t["transaction_type"] in ("rental", "rental_listing") else "sale"),
            "represented_as": t["represented_as"],
        }
        if t["lat"] is not None and t["lng"] is not None:
            located.append({**item, "lat": t["lat"], "lng": t["lng"]})
        elif t["geo_status"] == "failed":
            unplaced.append({"kind": "transaction", "id": t["id"], "name": t["title"], "address": t["title"]})
    for c in conn.execute(f"SELECT * FROM commission_entries WHERE {_COMMISSION_PIN_WHERE}").fetchall():
        item = {
            "kind": "commission", "id": c["id"], "title": c["title"], "closed_date": c["closed_date"],
            "sale_price": c["sale_price"], "commission": c["amount"],
            "deal_type": c["deal_type"], "represented_as": c["represented_as"],
        }
        if c["lat"] is not None and c["lng"] is not None:
            located.append({**item, "lat": c["lat"], "lng": c["lng"]})
        elif c["geo_status"] == "failed":
            unplaced.append({"kind": "commission", "id": c["id"], "name": c["title"], "address": c["title"]})
    located.sort(key=lambda d: d.get("closed_date") or "", reverse=True)
    return located, unplaced


def get_map_data() -> dict:
    """Everything the map draws in one request: located clients (colored by
    follow-up status), closed deals, the communities (Contact Lists Mario
    made into one, with their traced outlines), and what still needs placing.
    other_lists = the Contact Lists that aren't communities, for the "Make a
    community" picker (build order #268)."""
    clients = list_clients()  # also self-heals stale schedules, like everywhere else
    conn = get_conn()
    list_rows = [dict(r) for r in conn.execute("SELECT * FROM contact_lists ORDER BY name COLLATE NOCASE").fetchall()]
    memberships = {}
    for m in conn.execute("SELECT list_id, client_id FROM contact_list_members").fetchall():
        memberships.setdefault(m["client_id"], set()).add(m["list_id"])
    member_counts = {}
    for lid in (l for s in memberships.values() for l in s):
        member_counts[lid] = member_counts.get(lid, 0) + 1
    unit_counts = {r["list_id"]: r["n"] for r in conn.execute(
        "SELECT list_id, COUNT(*) AS n FROM cre_units GROUP BY list_id").fetchall()}
    pending = _pending_geocode_count(conn)
    closings, closings_unplaced = _map_closings(conn)
    conn.close()

    lists, other_lists = [], []
    for l in list_rows:
        if not l.get("is_community"):
            other_lists.append({"id": l["id"], "name": l["name"], "member_count": member_counts.get(l["id"], 0),
                                "has_boundary": bool(_parse_boundary(l.get("boundary")))})
            continue
        lists.append({
            "id": l["id"], "name": l["name"],
            "boundary": _parse_boundary(l.get("boundary")),
            "is_commercial": bool(l.get("is_commercial")),
            "asset_class": l.get("asset_class"),
            "frequency_label": l["frequency_label"], "interval_days": l["interval_days"],
            "next_call_date": l["next_call_date"], "call_status": _list_call_status(l["next_call_date"]),
            "member_count": member_counts.get(l["id"], 0),
            "unit_count": unit_counts.get(l["id"], 0),
        })
    polys = [(l["id"], l["boundary"]) for l in lists if l["boundary"]]
    community_ids = {l["id"] for l in lists}

    located, unplaced = [], []
    for c in clients:
        if c.get("lat") is not None and c.get("lng") is not None:
            list_ids = set(memberships.get(c["id"], set())) & community_ids
            for lid, poly in polys:
                if _point_in_polygon(c["lat"], c["lng"], poly):
                    list_ids.add(lid)
            located.append({
                "id": c["id"], "name": c["name"], "address": c.get("address"), "phone": c.get("phone"),
                "lat": c["lat"], "lng": c["lng"],
                "followup_status": c.get("followup_status"),
                "next_followup_date": c.get("next_followup_date"),
                "frequency_label": c.get("frequency_label"),
                "list_ids": sorted(list_ids),
            })
        elif c.get("geo_status") == "failed" and (c.get("address") or "").strip():
            unplaced.append({"kind": "client", "id": c["id"], "name": c["name"], "address": c["address"]})
    return {
        "clients": located, "closings": closings,
        "unplaced": unplaced + closings_unplaced, "lists": lists, "other_lists": other_lists,
        "pending_geocode": pending, "geocoder": map_geo.provider_name(),
        "asset_classes": ASSET_CLASSES,
    }


def set_contact_list_boundary(list_id, boundary) -> dict:
    """boundary = list of [lat, lng] (>= 3 points), or None/[] to remove it."""
    if boundary:
        try:
            pts = [[float(p[0]), float(p[1])] for p in boundary]
        except (TypeError, ValueError, IndexError):
            raise ValueError("Boundary points must be [lat, lng] pairs.")
        if len(pts) < 3:
            raise ValueError("A boundary needs at least 3 points.")
        if not all(map_geo.in_market(lat, lng) for lat, lng in pts):
            raise ValueError("Boundary must be inside Miami-Dade / Broward / the Keys.")
        stored = json.dumps(pts)
    else:
        stored = None
    conn = get_conn()
    cur = conn.execute("UPDATE contact_lists SET boundary = ? WHERE id = ?", (stored, list_id))
    conn.commit()
    conn.close()
    if not cur.rowcount:
        return None
    on_data_changed("contact list boundary updated")
    return get_contact_list(list_id)


def set_contact_list_community(list_id, is_community) -> dict:
    """Makes a Contact List a community on the Map, or takes it off (build
    order #268). Taking it off keeps its outline and lease units, so making
    it a community again brings them back."""
    conn = get_conn()
    cur = conn.execute("UPDATE contact_lists SET is_community = ? WHERE id = ?", (1 if is_community else 0, list_id))
    conn.commit()
    conn.close()
    if not cur.rowcount:
        return None
    on_data_changed("community added" if is_community else "community removed")
    return get_contact_list(list_id)


def set_contact_list_commercial(list_id, is_commercial, asset_class) -> dict:
    asset_class = (asset_class or "").strip() or None
    conn = get_conn()
    cur = conn.execute(
        "UPDATE contact_lists SET is_commercial = ?, asset_class = ? WHERE id = ?",
        (1 if is_commercial else 0, asset_class if is_commercial else None, list_id),
    )
    conn.commit()
    conn.close()
    if not cur.rowcount:
        return None
    on_data_changed("contact list commercial settings updated")
    return get_contact_list(list_id)


# ---- Commercial (CRE) lease units ----

_CRE_FIELDS = ("unit_label", "sqft", "tenant", "lease_start", "lease_end",
               "current_rent_psf", "asking_rent_psf", "rent_type", "notes")


def _clean_cre_fields(data: dict) -> dict:
    def num(v, cast):
        if v is None or str(v).strip() == "":
            return None
        try:
            return cast(str(v).replace(",", "").replace("$", "").strip())
        except ValueError:
            raise ValueError(f"'{v}' isn't a number.")

    def day(v):
        v = (v or "").strip()
        if not v:
            return None
        date.fromisoformat(v)  # raises ValueError on garbage
        return v

    out = {
        "unit_label": (data.get("unit_label") or "").strip(),
        "sqft": num(data.get("sqft"), lambda s: int(float(s))),
        "tenant": (data.get("tenant") or "").strip() or None,
        "lease_start": day(data.get("lease_start")),
        "lease_end": day(data.get("lease_end")),
        "current_rent_psf": num(data.get("current_rent_psf"), float),
        "asking_rent_psf": num(data.get("asking_rent_psf"), float),
        "rent_type": (data.get("rent_type") or "").strip() or None,
        "notes": (data.get("notes") or "").strip() or None,
    }
    if not out["unit_label"]:
        raise ValueError("Unit name/number is required.")
    return out


def _cre_unit_to_dict(row) -> dict:
    d = dict(row)
    today = _today()
    end = date.fromisoformat(d["lease_end"]) if d.get("lease_end") else None
    leased = bool(d.get("tenant")) and (end is None or end >= today)
    d["status"] = "leased" if leased else "available"
    d["days_until_lease_end"] = (end - today).days if (leased and end) else None
    # "Coming available" = a real tenant whose lease runs out within a year
    # -- the window Mario would actually start pitching the space in.
    d["coming_available"] = bool(leased and end and (end - today).days <= 365)
    return d


def list_cre_units(list_id) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM cre_units WHERE list_id = ? ORDER BY unit_label COLLATE NOCASE, id",
                        (list_id,)).fetchall()
    conn.close()
    return [_cre_unit_to_dict(r) for r in rows]


def create_cre_unit(list_id, data: dict) -> dict:
    f = _clean_cre_fields(data)
    conn = get_conn()
    if not conn.execute("SELECT 1 FROM contact_lists WHERE id = ?", (list_id,)).fetchone():
        conn.close()
        return None
    cur = conn.execute(
        f"INSERT INTO cre_units (list_id, {', '.join(_CRE_FIELDS)}, created_at) "
        f"VALUES (?, {', '.join('?' for _ in _CRE_FIELDS)}, ?)",
        (list_id, *[f[k] for k in _CRE_FIELDS], _now().isoformat(timespec="seconds")),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM cre_units WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    on_data_changed("lease unit added")
    return _cre_unit_to_dict(row)


def update_cre_unit(unit_id, data: dict) -> dict:
    f = _clean_cre_fields(data)
    conn = get_conn()
    cur = conn.execute(
        f"UPDATE cre_units SET {', '.join(k + '=?' for k in _CRE_FIELDS)} WHERE id = ?",
        (*[f[k] for k in _CRE_FIELDS], unit_id),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM cre_units WHERE id = ?", (unit_id,)).fetchone()
    conn.close()
    if not cur.rowcount:
        return None
    on_data_changed("lease unit updated")
    return _cre_unit_to_dict(row)


def delete_cre_unit(unit_id):
    conn = get_conn()
    conn.execute("DELETE FROM cre_units WHERE id = ?", (unit_id,))
    conn.commit()
    conn.close()
    on_data_changed("lease unit deleted")


def _fmt_psf(v) -> str:
    return f"${int(v):,}" if float(v) == int(v) else f"${v:,.2f}"


def _join_and(items) -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _fmt_day(iso) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}, {d.year}"


def cre_summary(units: list) -> str:
    """The one-line pitch Mario asked for, e.g. "3 spaces available at
    $28–$32/sq ft NNN with 1,000, 1,200 and 1,500 sq ft" -- or, when fully
    leased, when the next space opens up."""
    if not units:
        return ""
    avail = [u for u in units if u["status"] == "available"]
    if avail:
        n = len(avail)
        text = f"{n} space{'s' if n != 1 else ''} available"
        prices = sorted({u["asking_rent_psf"] for u in avail if u.get("asking_rent_psf") is not None})
        if prices:
            text += f" at {_fmt_psf(prices[0])}/sq ft" if len(prices) == 1 else \
                f" at {_fmt_psf(prices[0])}–{_fmt_psf(prices[-1])}/sq ft"
            types = {u.get("rent_type") for u in avail if u.get("asking_rent_psf") is not None}
            if len(types) == 1 and None not in types:
                text += f" {types.pop()}"
        sizes = sorted(u["sqft"] for u in avail if u.get("sqft"))
        if sizes:
            text += f" with {_join_and(f'{s:,}' for s in sizes)} sq ft"
        return text
    upcoming = sorted((u for u in units if u.get("lease_end")), key=lambda u: u["lease_end"])
    if not upcoming:
        return "Fully leased"
    nxt = upcoming[0]
    text = f"Fully leased — next space ({nxt['unit_label']}) opens when its lease ends {_fmt_day(nxt['lease_end'])}"
    if nxt.get("asking_rent_psf") is not None:
        text += f", asking {_fmt_psf(nxt['asking_rent_psf'])}/sq ft"
    return text


def get_map_community(list_id) -> dict:
    """What clicking a community on the map shows: its shared schedule,
    every client in it (on the list OR located inside its outline), their
    individual follow-ups + upcoming one-off events, and -- for a commercial
    asset -- its lease units and the availability pitch line."""
    lst = get_contact_list(list_id)
    if not lst:
        return None
    boundary = _parse_boundary(lst.get("boundary"))
    member_ids = {m["id"] for m in lst["members"]}
    conn = get_conn()
    clients = {}
    for m in lst["members"]:
        clients[m["id"]] = {**m, "on_list": True, "inside_boundary": False}
    if boundary:
        for r in conn.execute("SELECT * FROM clients WHERE lat IS NOT NULL AND lng IS NOT NULL").fetchall():
            if _point_in_polygon(r["lat"], r["lng"], boundary):
                if r["id"] in clients:
                    clients[r["id"]]["inside_boundary"] = True
                else:
                    clients[r["id"]] = {**client_to_dict(r), "on_list": False, "inside_boundary": True}

    today_iso = _today().isoformat()
    followups = []
    for c in clients.values():
        if c.get("next_followup_date"):
            followups.append({"kind": "auto", "date": c["next_followup_date"], "time": None,
                              "client_id": c["id"], "client_name": c["name"],
                              "title": f"{c.get('frequency_label') or 'Scheduled'} follow-up",
                              "status": c.get("followup_status")})
    ids = list(clients.keys())
    q = "SELECT * FROM events WHERE date >= ? AND (list_id = ?"
    params = [today_iso, list_id]
    if ids:
        q += f" OR client_id IN ({', '.join('?' for _ in ids)})"
        params += ids
    q += ")"
    for e in conn.execute(q, params).fetchall():
        followups.append({"kind": "manual", "date": e["date"], "time": e["time"], "event_id": e["id"],
                          "client_id": e["client_id"],
                          "client_name": clients[e["client_id"]]["name"] if e["client_id"] in clients else None,
                          "title": e["title"], "status": None})
    closings_here = []
    if boundary:
        located_closings, _ = _map_closings(conn)
        closings_here = [d for d in located_closings if _point_in_polygon(d["lat"], d["lng"], boundary)]
    conn.close()
    followups.sort(key=lambda f: (f["date"], f["time"] or ""))

    units = list_cre_units(list_id)
    return {
        "id": lst["id"], "name": lst["name"],
        "frequency_label": lst["frequency_label"], "interval_days": lst["interval_days"],
        "next_call_date": lst["next_call_date"], "call_status": lst["call_status"],
        "boundary": boundary, "is_community": bool(lst.get("is_community")),
        "is_commercial": bool(lst.get("is_commercial")), "asset_class": lst.get("asset_class"),
        "clients": sorted(clients.values(), key=lambda c: c["name"].lower()),
        "member_count": len(member_ids),
        "followups": followups,
        "closings": closings_here,
        "units": units,
        "cre_summary": cre_summary(units),
        "asset_classes": ASSET_CLASSES,
    }


# ---------------------------------------------------------------------------
# Transactions-tab Chessboard (build order #175)
# ---------------------------------------------------------------------------
# Every CRM client starts as a "pawn" (the row of 8 pawns on the far side of
# the board stands for all of them). Mario promotes a client into a piece by
# clicking a square: a rook, knight or bishop -- all three carry the same
# weight, the shape is just whatever he likes for that client. "Advance" moves
# a piece one square DOWN the board, away from the pawn row at the top, when
# something important happens; reaching rank 1 (the bottom) makes it a queen =
# under contract (Mario, build order #202 -- it used to climb toward rank 7).
# Closing captures it off the board. Every action is written into the
# client's own notes, so the board is a view of real CRM history, not a
# separate silo. Squares can hold more than one piece (178 clients won't fit
# one-per-square), so nothing is ever blocked by an occupied square.

CHESS_PIECE_TYPES = ("rook", "knight", "bishop")
CHESS_QUEEN_RANK = 1  # ranks 1-7 are open; rank 8 is the pawn row; rank 1 = Queen
CHESS_START_RANK = 7  # the first row under the pawns
CHESS_GLYPHS = {"rook": "♜", "knight": "♞", "bishop": "♝", "queen": "♛", "pawn": "♟"}
_CHESS_FILES = "abcdefgh"


def _chess_square(file_idx, rank) -> str:
    return f"{_CHESS_FILES[file_idx]}{rank}"


def _chess_piece_label(piece_type) -> str:
    return piece_type.capitalize()


def _chess_piece_to_dict(row) -> dict:
    d = dict(row)
    d["square"] = _chess_square(d["file"], d["rank"])
    d["glyph"] = CHESS_GLYPHS.get(d["piece_type"], "♟")
    d["label"] = _chess_piece_label(d["piece_type"])
    return d


def _chess_note(client_id, piece_type, text, extra=""):
    """Records a Chessboard move in the activity log (which feeds the weekly
    scorecard) -- it never writes into the client's notes. Only text Mario
    typed himself in the piece menu is saved as a plain note."""
    extra = (extra or "").strip()
    if extra:
        add_note(client_id, extra)
    on_data_changed("chessboard move", f"{_client_name(client_id)}: {text}")


_CHESS_SELECT = """
    SELECT p.*, c.name AS client_name, c.phone AS client_phone
      FROM chess_pieces p JOIN clients c ON c.id = p.client_id
"""


def get_chessboard() -> dict:
    conn = get_conn()
    active = conn.execute(_CHESS_SELECT + " WHERE p.status = 'active' ORDER BY p.rank DESC, p.id").fetchall()
    captured = conn.execute(_CHESS_SELECT + " WHERE p.status = 'captured' ORDER BY p.captured_at DESC, p.id DESC").fetchall()
    total = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
    conn.close()
    return {
        "pieces": [_chess_piece_to_dict(r) for r in active],
        "captured": [_chess_piece_to_dict(r) for r in captured],
        "total_clients": total,
        "pawn_count": max(0, total - len(active)),
        "queen_rank": CHESS_QUEEN_RANK,
        "start_rank": CHESS_START_RANK,
    }


def get_chess_piece(piece_id) -> dict:
    conn = get_conn()
    row = conn.execute(_CHESS_SELECT + " WHERE p.id = ?", (piece_id,)).fetchone()
    conn.close()
    return _chess_piece_to_dict(row) if row else None


def create_chess_piece(client_id, piece_type, file_idx, rank, note="") -> dict:
    piece_type = (piece_type or "").strip().lower()
    if piece_type not in CHESS_PIECE_TYPES:
        raise ValueError("Pick a rook, knight or bishop.")
    try:
        file_idx, rank = int(file_idx), int(rank)
    except (TypeError, ValueError):
        raise ValueError("That square isn't on the board.")
    if not (0 <= file_idx <= 7 and CHESS_QUEEN_RANK <= rank <= CHESS_START_RANK):
        raise ValueError("That square isn't on the board.")
    conn = get_conn()
    client = conn.execute("SELECT id FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not client:
        conn.close()
        raise ValueError("That client no longer exists.")
    existing = conn.execute(
        "SELECT piece_type, file, rank FROM chess_pieces WHERE client_id = ? AND status = 'active'",
        (client_id,),
    ).fetchone()
    if existing:
        conn.close()
        raise ValueError(
            f"This client is already on the board as a {_chess_piece_label(existing['piece_type'])} "
            f"on {_chess_square(existing['file'], existing['rank'])}."
        )
    # Placing a piece straight onto rank 1 means the deal is already under
    # contract -- it starts life as a queen.
    final_type = "queen" if rank <= CHESS_QUEEN_RANK else piece_type
    now = _now().isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO chess_pieces (client_id, piece_type, original_type, file, rank, status, created_at, promoted_at) "
        "VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
        (client_id, final_type, piece_type, file_idx, rank, now, now if final_type == "queen" else None),
    )
    piece_id = cur.lastrowid
    conn.commit()
    conn.close()
    sq = _chess_square(file_idx, rank)
    if final_type == "queen":
        _chess_note(client_id, "queen", f"Placed on the board as a Queen on {sq} (Under Contract).", note)
    else:
        _chess_note(client_id, piece_type, f"Promoted from pawn to {_chess_piece_label(piece_type)} on {sq}.", note)
    return get_chess_piece(piece_id)


def _active_chess_piece(conn, piece_id):
    row = conn.execute("SELECT * FROM chess_pieces WHERE id = ?", (piece_id,)).fetchone()
    if not row:
        return None
    if row["status"] != "active":
        raise ValueError("That piece has already been captured.")
    return row


def advance_chess_piece(piece_id, note="") -> dict:
    conn = get_conn()
    row = _active_chess_piece(conn, piece_id)
    if not row:
        conn.close()
        return None
    if row["piece_type"] == "queen":
        conn.close()
        raise ValueError("This piece is already a Queen (Under Contract) — capture it once the deal closes.")
    new_rank = max(row["rank"] - 1, CHESS_QUEEN_RANK)
    promoted = new_rank <= CHESS_QUEEN_RANK
    now = _now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE chess_pieces SET rank = ?, piece_type = ?, promoted_at = ? WHERE id = ?",
        (new_rank, "queen" if promoted else row["piece_type"], now if promoted else None, piece_id),
    )
    conn.commit()
    conn.close()
    sq = _chess_square(row["file"], new_rank)
    label = _chess_piece_label(row["piece_type"])
    if promoted:
        _chess_note(row["client_id"], "queen", f"{label} advanced to {sq} and became a Queen (Under Contract).", note)
    else:
        _chess_note(row["client_id"], row["piece_type"], f"{label} advanced to {sq}.", note)
    return get_chess_piece(piece_id)


def move_chess_piece_back(piece_id, undo=False) -> dict:
    """One square back up the board (toward the pawns). A Queen moved back
    becomes the piece it was before. With undo=True (the "Undo" right after a
    move) the note that move wrote is removed instead of adding another one,
    as long as it's still that client's newest note and under 15 minutes old."""
    conn = get_conn()
    row = _active_chess_piece(conn, piece_id)
    if not row:
        conn.close()
        return None
    if row["rank"] >= CHESS_START_RANK:
        conn.close()
        raise ValueError("This piece is already on the first row under the pawns.")
    new_rank = row["rank"] + 1
    new_type = row["original_type"] if row["piece_type"] == "queen" else row["piece_type"]
    if new_type not in CHESS_PIECE_TYPES:
        new_type = "rook"
    conn.execute(
        "UPDATE chess_pieces SET rank = ?, piece_type = ?, promoted_at = ? WHERE id = ?",
        (new_rank, new_type, None, piece_id),
    )
    removed_note = False
    if undo:
        name = _client_name(row["client_id"])
        last = conn.execute(
            "SELECT id, at FROM activity_log WHERE action = 'chessboard move' AND detail LIKE ? "
            "AND detail LIKE '%advanced to%' ORDER BY id DESC LIMIT 1",
            (name.replace("%", "") + ": %",),
        ).fetchone()
        if last:
            try:
                age = _now() - datetime.fromisoformat(last["at"])
            except (TypeError, ValueError):
                age = None
            if age is not None and age.total_seconds() < 15 * 60:
                conn.execute("DELETE FROM activity_log WHERE id = ?", (last["id"],))
                removed_note = True
    conn.commit()
    conn.close()
    sq = _chess_square(row["file"], new_rank)
    if removed_note:
        on_data_changed("chess move undone", f"{_client_name(row['client_id'])}: back to {sq}")
    else:
        _chess_note(row["client_id"], new_type, f"{_chess_piece_label(new_type)} moved back to {sq}.")
    return get_chess_piece(piece_id)


def promote_chess_piece(piece_id, note="") -> dict:
    conn = get_conn()
    row = _active_chess_piece(conn, piece_id)
    if not row:
        conn.close()
        return None
    if row["piece_type"] == "queen":
        conn.close()
        return get_chess_piece(piece_id)
    now = _now().isoformat(timespec="seconds")
    conn.execute("UPDATE chess_pieces SET piece_type = 'queen', promoted_at = ? WHERE id = ?", (now, piece_id))
    conn.commit()
    conn.close()
    _chess_note(
        row["client_id"], "queen",
        f"{_chess_piece_label(row['piece_type'])} promoted to Queen on {_chess_square(row['file'], row['rank'])} (Under Contract).",
        note,
    )
    return get_chess_piece(piece_id)


def capture_chess_piece(piece_id, note="") -> dict:
    conn = get_conn()
    row = _active_chess_piece(conn, piece_id)
    if not row:
        conn.close()
        return None
    now = _now().isoformat(timespec="seconds")
    conn.execute("UPDATE chess_pieces SET status = 'captured', captured_at = ? WHERE id = ?", (now, piece_id))
    conn.commit()
    conn.close()
    _chess_note(row["client_id"], row["piece_type"],
                f"Closed — {_chess_piece_label(row['piece_type'])} captured off the board. 🏁", note)
    return get_chess_piece(piece_id)


def restore_chess_piece(piece_id) -> dict:
    """Undo a capture (clicked by mistake / the deal fell through)."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM chess_pieces WHERE id = ?", (piece_id,)).fetchone()
    if not row:
        conn.close()
        return None
    if row["status"] == "active":
        conn.close()
        return get_chess_piece(piece_id)
    other = conn.execute(
        "SELECT id FROM chess_pieces WHERE client_id = ? AND status = 'active'", (row["client_id"],)
    ).fetchone()
    if other:
        conn.close()
        raise ValueError("This client already has another piece on the board.")
    conn.execute("UPDATE chess_pieces SET status = 'active', captured_at = NULL WHERE id = ?", (piece_id,))
    conn.commit()
    conn.close()
    _chess_note(row["client_id"], row["piece_type"],
                f"{_chess_piece_label(row['piece_type'])} returned to the board on {_chess_square(row['file'], row['rank'])}.")
    return get_chess_piece(piece_id)


def remove_chess_piece(piece_id, note="") -> bool:
    """Send a piece back to the pawn pool (lead went cold). The row is
    deleted -- the client's notes keep the history."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM chess_pieces WHERE id = ?", (piece_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute("DELETE FROM chess_pieces WHERE id = ?", (piece_id,))
    conn.commit()
    conn.close()
    _chess_note(row["client_id"], "pawn",
                f"{_chess_piece_label(row['piece_type'])} on {_chess_square(row['file'], row['rank'])} sent back to the pawns.", note)
    return True


# ---------------------------------------------------------------------------
# Property details (build order #250)
# ---------------------------------------------------------------------------

import property_facts  # noqa: E402  (kept beside the feature it serves)

PropertyLookupError = property_facts.PropertyLookupError


def _client_property_address(c: dict) -> tuple:
    """(address, zip) to look up for a client. A bare-street address borrows
    the Map geocoder's zip when it was found for that exact address."""
    addr = (c.get("address") or "").strip()
    z = ""
    if addr and not re.search(r"\b\d{5}(?:-\d{4})?\s*$", addr) and c.get("geo_address") == addr:
        z = (c.get("geo_zip") or "").strip()
    return addr, z


def _client_county(conn, client_id) -> str:
    row = conn.execute(
        "SELECT cl.county FROM contact_list_members m JOIN contact_lists cl ON cl.id = m.list_id "
        "WHERE m.client_id = ? AND cl.county = 'monroe' LIMIT 1", (client_id,)).fetchone()
    return "monroe" if row else ""


def _save_property(conn, client_id, facts: dict, address: str):
    summary = (facts.get("summary") or "") if facts.get("found") else ""
    conn.execute(
        "UPDATE clients SET property_info = ?, property_facts = ?, property_address = ?, property_checked_at = ? WHERE id = ?",
        (summary, json.dumps(facts), address, _now().isoformat(timespec="seconds"), client_id))


def lookup_client_property(client_id, force: bool = False) -> dict:
    """Looks up what the client's property is and saves it on the client.
    Skips the lookup (unless force) when this exact address was already
    checked. Raises PropertyLookupError when the county service is down."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        conn.close()
        return None
    c = dict(row)
    addr, z = _client_property_address(c)
    if not force and c.get("property_checked_at") and (c.get("property_address") or "") == addr:
        conn.close()
        return client_to_dict(row)
    county = _client_county(conn, client_id)
    conn.close()
    if not addr:
        facts = {"found": False, "reason": "No address on file."}
    else:
        facts = property_facts.lookup(addr, z, county=county)
    conn = get_conn()
    _save_property(conn, client_id, facts, addr)
    conn.commit()
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    conn.close()
    on_data_changed("property details looked up", f"{c['name']}: {facts.get('summary') or facts.get('reason') or ''}")
    return client_to_dict(row)


_property_jobs = {}
_property_jobs_lock = threading.Lock()


def _run_property_job(job_id, list_id, force):
    job = _property_jobs[job_id]
    try:
        cl = get_contact_list(list_id)
        members = cl["members"] if cl else []
        county = (cl or {}).get("county") or ""
        job["total"] = len(members)
        job["list_name"] = (cl or {}).get("name") or ""
        errors_in_row = 0
        for m in members:
            if job.get("cancel"):
                break
            job["current"] = m.get("name") or ""
            addr, z = _client_property_address(m)
            if not force and m.get("property_checked_at") and (m.get("property_address") or "") == addr:
                job["done"] += 1
                job["skipped"] += 1
                job["found" if m.get("property_info") else "not_found"] += 1
                continue
            try:
                facts = property_facts.lookup(addr, z, county=county) if addr else {"found": False, "reason": "No address on file."}
                errors_in_row = 0
            except property_facts.PropertyLookupError as exc:
                errors_in_row += 1
                job["errors"] += 1
                job["last_error"] = str(exc)
                if errors_in_row >= 3:
                    job["stopped_reason"] = f"{exc} — try again in a little while."
                    break
                job["done"] += 1
                continue
            conn = get_conn()
            _save_property(conn, m["id"], facts, addr)
            conn.commit()
            conn.close()
            job["done"] += 1
            if facts.get("found"):
                job["found"] += 1
            else:
                job["not_found"] += 1
            time.sleep(0.25)
    except Exception as exc:  # never leave a job stuck "running"
        job["stopped_reason"] = f"Stopped: {exc}"
    finally:
        job["current"] = ""
        job["running"] = False
        job["finished_at"] = _now().isoformat(timespec="seconds")
        if job["found"] or job["not_found"]:
            on_data_changed("property details looked up",
                            f"{job['found']} found, {job['not_found']} not found in {job.get('list_name') or 'a contact list'}")


def start_property_job(list_id, force: bool = False) -> dict:
    """Looks up every member of a Contact List in the background. One running
    job per list; starting again while it runs returns the running one."""
    with _property_jobs_lock:
        for jid, j in _property_jobs.items():
            if j["list_id"] == int(list_id) and j["running"]:
                return dict(j, job_id=jid)
        job_id = uuid.uuid4().hex[:12]
        _property_jobs[job_id] = {"list_id": int(list_id), "running": True, "total": 0, "done": 0, "found": 0,
                                  "not_found": 0, "skipped": 0, "errors": 0, "current": "", "last_error": "",
                                  "stopped_reason": "", "started_at": _now().isoformat(timespec="seconds")}
    threading.Thread(target=_run_property_job, args=(job_id, int(list_id), bool(force)), daemon=True).start()
    return dict(_property_jobs[job_id], job_id=job_id)


def get_property_job(job_id) -> dict:
    j = _property_jobs.get(job_id)
    return dict(j, job_id=job_id) if j else None


def cancel_property_job(job_id) -> dict:
    j = _property_jobs.get(job_id)
    if j:
        j["cancel"] = True
    return get_property_job(job_id)
