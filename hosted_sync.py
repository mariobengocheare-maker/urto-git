"""
Desktop-side half of "one cloud" — makes the desktop app read/write the
SAME hosted database as the phone (hosted_app.py on Render), instead of its
own local urto_crm.db, for every CRM/Dialer/Transactions/Calendar route.

Mario asked for this explicitly ("It should be like if its one cloud,
mandatory") after already choosing "one source of truth" earlier — rather
than syncing two separate databases (real distributed-sync engineering,
with all the conflict/drift risk that implies for very little benefit to a
solo user), this makes the desktop app a thin proxy: every /api/crm,
/api/backup, /api/txn, /api/text_presets request the desktop frontend makes
is forwarded verbatim to the hosted server and the response relayed back.
There is only ever ONE database, on Render — desktop just becomes another
client of it, the same way the phone already is. This is why it's called
"mandatory": there's no local fallback copy of the data to silently drift
out of sync with the real one.

Local urto_crm.db still exists and is still used for the ONE thing that's
genuinely desktop-only and can't run on a server: the weekly Owner Lookup
counter (Skip Trace needs a real headed Chromium window). Everything else
CRM-shaped goes over the network to Render from here on.
"""

import json
import mimetypes
import threading

import requests

import crm

CONFIG_PATH = crm.DATA_DIR / "hosted_sync.json"

# The set of URL prefixes that get forwarded to the hosted server rather
# than handled locally -- must match exactly what crm_routes.py's crm_bp
# exposes (every route it defines lives under one of these four prefixes).
PROXY_PREFIXES = ("/api/crm", "/api/backup", "/api/txn", "/api/text_presets")

_session = requests.Session()
_logged_in_url = None  # the base_url _session currently holds a valid cookie for
# app.py runs the desktop Flask server with threaded=True, so a single page
# load can fire several /api/... requests concurrently (clients, calendar,
# backup status, ...), each landing in a different thread. requests.Session
# is explicitly documented as NOT thread-safe -- concurrent threads reading/
# mutating the same Session's cookie jar (both the login check and the
# proxied request itself) can race, intermittently sending a request out
# with a corrupted or missing session cookie. That request then gets
# redirected to /login instead of returning real data, which looked to
# Mario like "sometimes it opens normally, sometimes none of my contacts
# show up at all" -- entirely non-deterministic, since it depends on how
# the OS happens to schedule that particular burst of threads. Serializing
# every use of _session (login + the actual proxied request + any retry)
# behind one lock removes the race outright; a solo desktop user proxying
# to one hosted backend never needs true request-level concurrency here.
_session_lock = threading.Lock()


def load_config():
    """Returns {"base_url", "username", "password"} or None if never set up."""
    if not CONFIG_PATH.exists():
        return None
    try:
        data = json.loads(CONFIG_PATH.read_text())
        if data.get("base_url") and data.get("username") and data.get("password"):
            return data
    except (OSError, ValueError):
        pass
    return None


def save_config(base_url: str, username: str, password: str):
    base_url = base_url.strip().rstrip("/")
    crm.DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps({"base_url": base_url, "username": username, "password": password}))
    global _logged_in_url
    _logged_in_url = None  # force a fresh login on the new config


def is_configured() -> bool:
    return load_config() is not None


class HostedUnreachableError(Exception):
    pass


class HostedOfflineError(HostedUnreachableError):
    """The server couldn't be reached at all (no internet, DNS failure,
    connection refused) -- as opposed to reaching it and getting an error."""
    pass


# Set by app.py to offline_mode.should_serve_offline. When it says we're
# offline, requests don't even try the network (each try would otherwise
# wait for a connection timeout, and they queue behind one another on
# _session_lock -- that queue is what froze the whole page when the wifi
# dropped, build order #185).
offline_hint = None


def _offline_now() -> bool:
    try:
        return bool(offline_hint and offline_hint())
    except Exception:
        return False


def _ensure_logged_in(config: dict):
    global _logged_in_url
    base_url = config["base_url"]
    if _logged_in_url == base_url:
        return
    try:
        res = _session.post(
            f"{base_url}/login",
            data={"username": config["username"], "password": config["password"]},
            timeout=(5, 15),
            allow_redirects=False,
        )
    except requests.RequestException:
        raise HostedOfflineError("Can't reach URTO Cloud right now — check your internet connection.")
    # A successful login redirects (302) to the app; a wrong password
    # re-renders the login page (200) with an error instead. Any OTHER
    # status (500/502/503/504, or a bare empty response) is NOT evidence of
    # a wrong password -- it's what a Render deploy-in-progress or a genuine
    # server-side hiccup looks like, and used to be misreported as "wrong
    # username/password" (confusing Mario into re-checking credentials that
    # were actually fine -- see CLAUDE.md).
    if res.status_code in (302, 303):
        _logged_in_url = base_url
        return
    if res.status_code == 200:
        raise HostedUnreachableError(
            "Couldn't log into the hosted server with the saved username/password. "
            "Check them under Sync Settings."
        )
    if res.status_code in (502, 503) and "json" not in res.headers.get("Content-Type", "").lower():
        # Render's own page while URTO Cloud restarts: handle it like no
        # internet so the PC answers from its saved copy (build order #256).
        raise HostedOfflineError("URTO Cloud is restarting — try again in a minute.")
    raise HostedUnreachableError(
        f"The hosted server returned an unexpected response (status {res.status_code}) -- "
        "it may be redeploying or briefly unavailable. This is not necessarily a wrong "
        "username/password. Wait a minute and try again."
    )


def test_login(base_url: str, username: str, password: str) -> str:
    """Used by the setup form to validate credentials before saving them.
    Returns an error string, or None on success."""
    base_url = base_url.strip().rstrip("/")
    try:
        res = requests.post(
            f"{base_url}/login",
            data={"username": username, "password": password},
            timeout=15,
            allow_redirects=False,
        )
    except requests.RequestException:
        return f"Couldn't reach {base_url} — double-check the address (it should start with https://) and that the hosted server is running."
    if res.status_code in (302, 303):
        return None
    if res.status_code == 200:
        return "Wrong username or password."
    return (
        f"The hosted server returned an unexpected response (status {res.status_code}) -- "
        "it may be redeploying or briefly unavailable. Wait a minute and try again."
    )


def proxy_request(flask_request, subpath_with_prefix: str):
    """Forwards one incoming Flask request to the hosted server under the
    same path, and returns (body_bytes, status_code, headers_dict) ready to
    hand back to the desktop browser as-is -- including file downloads
    (signed documents, templates) and file uploads (vCard/CSV imports,
    document uploads), so the desktop frontend needs zero changes; it's
    still just talking to relative /api/... URLs, same as always."""
    config = load_config()
    if not config:
        return (
            json.dumps({"error": "Not connected to URTO Cloud yet. Go to Sync Settings to connect."}).encode(),
            503,
            {"Content-Type": "application/json"},
        )

    unreachable = (
        json.dumps({"error": "Can't reach URTO Cloud right now — check your internet connection."}).encode(),
        502,
        {"Content-Type": "application/json", "X-URTO-Unreachable": "1"},
    )
    if _offline_now():
        return unreachable

    try:
        url = config["base_url"] + subpath_with_prefix
        # Short connect timeout: with the wifi up but no internet, a request
        # would otherwise hang for the full timeout before failing.
        kwargs = {"timeout": (5, 60), "allow_redirects": False}
        if flask_request.query_string:
            url += "?" + flask_request.query_string.decode()

        if flask_request.files:
            files = {
                name: (f.filename, f.stream, f.mimetype or mimetypes.guess_type(f.filename)[0])
                for name, f in flask_request.files.items()
            }
            kwargs["files"] = files
            kwargs["data"] = {k: v for k, v in flask_request.form.items()}
        elif flask_request.form:
            # A multipart/form-data submit with real text fields but ZERO
            # actual file parts -- e.g. Commission Tracker's "+ Add
            # Commission" form (always built as FormData, but the "Photo
            # or file" input is optional) when no file is attached.
            # Werkzeug parses this straight into request.form and leaves
            # request.data empty, so checking only files/data (the old
            # code) fell through both branches and proxied an EMPTY body
            # to the hosted server -- every field silently dropped, which
            # surfaced as a false "Title is required" even with a title
            # typed in, since the hosted server genuinely received nothing.
            kwargs["data"] = {k: v for k, v in flask_request.form.items()}
        elif flask_request.data:
            kwargs["data"] = flask_request.data
            if flask_request.content_type:
                kwargs["headers"] = {"Content-Type": flask_request.content_type}

        # Every use of _session -- the login check, the real request, and
        # any stale-session retry -- happens under one lock (see the note
        # by _session_lock's definition above). Without this, two requests
        # from the same page load could race on the same Session's cookie
        # jar and intermittently go out unauthenticated.
        with _session_lock:
            if _offline_now():
                return unreachable
            _ensure_logged_in(config)
            res = _session.request(flask_request.method, url, **kwargs)

            # The session cookie may have expired server-side (long idle
            # period) -- a stale-session redirect to /login looks like this.
            # Re-login once and retry the exact same request before giving up.
            if res.status_code in (302, 303) and "/login" in res.headers.get("Location", ""):
                global _logged_in_url
                _logged_in_url = None
                _ensure_logged_in(config)
                res = _session.request(flask_request.method, url, **kwargs)

    except HostedOfflineError:
        return unreachable
    except HostedUnreachableError as e:
        return json.dumps({"error": str(e)}).encode(), 502, {"Content-Type": "application/json"}
    except requests.ConnectionError:
        # Couldn't connect at all -- the request never reached the server,
        # so it's safe to answer it from the PC's offline copy instead.
        return unreachable
    except requests.RequestException:
        # Connected but the answer never came back (read timeout): the
        # server may already have saved it, so don't redo it offline.
        if flask_request.method == "GET":
            return unreachable
        return (
            json.dumps({"error": "URTO Cloud didn't answer in time. Check whether your change saved before trying again."}).encode(),
            502,
            {"Content-Type": "application/json"},
        )

    # Render answers 502/503 with its own (non-JSON) page for a minute or two
    # while URTO Cloud restarts after every update. That request never
    # reached URTO, so it's handled like no internet: the PC answers from its
    # saved copy and queues changes until the cloud is back (build order #256).
    # URTO's own errors are always JSON, so those still pass through as-is.
    if res.status_code in (502, 503) and "json" not in res.headers.get("Content-Type", "").lower():
        return unreachable

    out_headers = {}
    for h in ("Content-Type", "Content-Disposition", "Content-Length"):
        if h in res.headers:
            out_headers[h] = res.headers[h]
    return res.content, res.status_code, out_headers


def get_json(path: str):
    """A plain authenticated GET against the hosted server, for server-side
    code that needs to read CRM data from WITHIN app.py itself (not proxying
    an incoming Flask request) -- e.g. the pre-upload CRM-dedup check in
    /api/upload (see build order #158). Reuses the exact same session/lock/
    re-login machinery as proxy_request() rather than opening a second,
    unlocked path to the same _session. Raises HostedUnreachableError if not
    configured, unreachable, or the response isn't valid JSON -- callers
    should treat that as "couldn't check, fail open" rather than a hard
    error, same as this module's other functions."""
    if _offline_now():
        raise HostedOfflineError("URTO is offline right now.")
    config = load_config()
    if not config:
        raise HostedUnreachableError("Not connected to URTO Cloud yet.")

    url = config["base_url"] + path
    try:
        with _session_lock:
            _ensure_logged_in(config)
            res = _session.get(url, timeout=(5, 30), allow_redirects=False)
            if res.status_code in (302, 303) and "/login" in res.headers.get("Location", ""):
                global _logged_in_url
                _logged_in_url = None
                _ensure_logged_in(config)
                res = _session.get(url, timeout=(5, 30), allow_redirects=False)
    except requests.RequestException:
        raise HostedUnreachableError("Can't reach URTO Cloud right now — check your internet connection.")

    if res.status_code != 200:
        raise HostedUnreachableError(f"Hosted server returned status {res.status_code} for {path}.")
    try:
        return res.json()
    except ValueError:
        raise HostedUnreachableError(f"Hosted server returned a non-JSON response for {path}.")


def post_json(path: str, payload: dict):
    """A plain authenticated JSON POST against the hosted server, for
    server-side code in app.py (e.g. pushing Owner Lookup results into the
    "Last Skiptraced clients" folder, build order #182). Same session/lock/
    re-login handling as get_json(); raises HostedUnreachableError on any
    failure so callers can just retry later."""
    if _offline_now():
        raise HostedOfflineError("URTO is offline right now.")
    config = load_config()
    if not config:
        raise HostedUnreachableError("Not connected to URTO Cloud yet.")

    url = config["base_url"] + path
    try:
        with _session_lock:
            _ensure_logged_in(config)
            res = _session.post(url, json=payload, timeout=(5, 60), allow_redirects=False)
            if res.status_code in (302, 303) and "/login" in res.headers.get("Location", ""):
                global _logged_in_url
                _logged_in_url = None
                _ensure_logged_in(config)
                res = _session.post(url, json=payload, timeout=(5, 60), allow_redirects=False)
    except requests.RequestException:
        raise HostedUnreachableError("Can't reach URTO Cloud right now — check your internet connection.")

    if res.status_code != 200:
        raise HostedUnreachableError(f"Hosted server returned status {res.status_code} for {path}.")
    try:
        return res.json()
    except ValueError:
        raise HostedUnreachableError(f"Hosted server returned a non-JSON response for {path}.")
