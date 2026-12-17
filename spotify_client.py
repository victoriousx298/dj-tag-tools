"""Spotify Web API for the Queue tab: read the three queue playlists and move tracks between them.

Login is OAuth with PKCE (no client secret): the Client ID of your own Spotify app is kept in
settings.json ("spotify_client_id"), the tokens in .spotify_token.json next to the tool (git-ignored,
readable only by you). Spotify requires the redirect URI http://127.0.0.1:<port>/spotify/callback
to be listed in that app's settings.

Uses the 2026 endpoints: GET/POST/DELETE /v1/playlists/{id}/items (the old /tracks paths are gone).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import settings

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = ROOT / ".spotify_token.json"
API = "https://api.spotify.com/v1"
AUTH = "https://accounts.spotify.com"
SCOPES = "playlist-read-private playlist-modify-public playlist-modify-private"

# the three queue playlists (change them on the Setup page or in settings.json)
DEFAULT_PLAYLISTS = {"download": "1lQ1BdN1ReY7hEFq10T6je",
                     "problem": "0uAMRgzzQhfsM07tNna2NG",
                     "downloaded": "6TygOp3Pwuh5258pMlLKUZ"}

SECRET_FILE = ROOT / ".spotify_login.json"   # local secret: the PKCE verifier is derived from it and the login's state,
                                              # so any login link this tool made still works (restarts, repeated clicks, old tabs)
_LOCK = threading.Lock()


class SpotifyError(Exception):
    pass


def _ssl_context() -> ssl.SSLContext:
    """python.org builds on macOS ship without CA certs; use certifi's bundle when present."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_CTX = _ssl_context()


def client_id() -> str:
    return str(settings.load().get("spotify_client_id") or "").strip()


def playlists() -> dict[str, str]:
    s = settings.load().get("spotify_playlists") or {}
    return {k: playlist_id(str(s.get(k) or v)) for k, v in DEFAULT_PLAYLISTS.items()}


def playlist_id(s: str) -> str:
    """Accepts an ID, a spotify:playlist: URI or an open.spotify.com link (with ?si=…)."""
    s = s.strip()
    if "open.spotify.com" in s:
        s = urllib.parse.urlparse(s).path.rstrip("/").rsplit("/", 1)[-1]
    return s.rsplit(":", 1)[-1]


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}/spotify/callback"


# ---------- login ----------

def login_url(port: int) -> str:
    cid = client_id()
    if not cid:
        raise SpotifyError("No Spotify Client ID yet: add it on the Setup page.")
    state = secrets.token_urlsafe(16)
    verifier = _verifier(state)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return f"{AUTH}/authorize?" + urllib.parse.urlencode({
        "client_id": cid, "response_type": "code", "redirect_uri": redirect_uri(port), "scope": SCOPES,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state})


def finish_login(code: str, state: str, port: int) -> None:
    if not state or not code:
        raise SpotifyError("Spotify sent no login code. Start the login again from the Queue tab.")
    try:
        t = _token_request({"grant_type": "authorization_code", "code": code,
                            "redirect_uri": redirect_uri(port), "code_verifier": _verifier(state)})
    except SpotifyError:
        if logged_in():   # the callback page was reloaded after a login that worked
            return
        raise
    _save_token(t)


def logout() -> None:
    TOKEN_FILE.unlink(missing_ok=True)


def logged_in() -> bool:
    return bool(_load_token().get("refresh_token"))


def _token_request(form: dict) -> dict:
    data = urllib.parse.urlencode({**form, "client_id": client_id()}).encode()
    req = urllib.request.Request(f"{AUTH}/api/token", data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=_CTX) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error_description") or e.reason
        except ValueError:
            msg = e.reason
        raise SpotifyError(f"Spotify login failed: {msg}") from None
    except urllib.error.URLError as e:
        raise SpotifyError(f"Spotify not reachable: {e.reason}") from None


def _verifier(state: str) -> str:
    with _LOCK:
        try:
            key = json.loads(SECRET_FILE.read_text())["secret"]
        except (OSError, ValueError, KeyError, TypeError):
            key = secrets.token_hex(32)
            _write_private(SECRET_FILE, {"secret": key})
    return hmac.new(key.encode(), state.encode(), hashlib.sha256).hexdigest() * 2   # 128 chars, PKCE allows 43..128


def _write_private(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
    tmp.replace(path)


def _load_token() -> dict:
    try:
        return json.loads(TOKEN_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_token(t: dict) -> None:
    old = _load_token()
    t = {**t, "refresh_token": t.get("refresh_token") or old.get("refresh_token"),
         "expires_at": time.time() + int(t.get("expires_in", 3600)) - 60}
    _write_private(TOKEN_FILE, t)


def _access_token() -> str:
    t = _load_token()
    if not t.get("refresh_token"):
        raise SpotifyError("Not logged in to Spotify.")
    if time.time() >= float(t.get("expires_at") or 0):
        with _LOCK:
            t = _load_token()
            if time.time() >= float(t.get("expires_at") or 0):
                _save_token(_token_request({"grant_type": "refresh_token", "refresh_token": t["refresh_token"]}))
                t = _load_token()
    return t["access_token"]


# ---------- API ----------

def _call(method: str, path: str, body: dict | None = None, _retry: int = 2) -> dict:
    url = path if path.startswith("http") else API + path
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        if e.code == 401 and _retry:   # token revoked or expired early: refresh once
            t = _load_token(); t["expires_at"] = 0; _save_token(t)
            return _call(method, path, body, _retry - 1)
        if e.code in (429, 502, 503) and _retry:
            time.sleep(min(int(e.headers.get("Retry-After") or 2), 30))
            return _call(method, path, body, _retry - 1)
        try:
            msg = json.loads(e.read()).get("error", {}).get("message") or e.reason
        except (ValueError, AttributeError):
            msg = e.reason
        hint = " (is the playlist yours, and are you logged in with that account?)" if e.code == 403 else ""
        raise SpotifyError(f"Spotify {e.code}: {msg}{hint}") from None
    except urllib.error.URLError as e:
        raise SpotifyError(f"Spotify not reachable: {e.reason}") from None


def track_info(t: dict, added_at: str = "") -> dict:
    imgs = (t.get("album") or {}).get("images") or []
    return {"uri": t.get("uri") or "", "name": t.get("name") or "",
            "artists": [a.get("name", "") for a in t.get("artists") or []],
            "seconds": round((t.get("duration_ms") or 0) / 1000),
            "url": (t.get("external_urls") or {}).get("spotify", ""),
            "cover": imgs[-1]["url"] if imgs else "", "added_at": added_at}


def playlist_tracks(pid: str) -> list[dict]:
    """All tracks of a playlist (local files and podcast episodes left out), in playlist order."""
    out, url = [], f"/playlists/{pid}/items?limit=100"
    while url:
        page = _call("GET", url)
        for it in page.get("items") or []:
            t = it.get("item") or it.get("track")
            if t and t.get("type", "track") == "track" and str(t.get("uri", "")).startswith("spotify:track:"):
                out.append(track_info(t, it.get("added_at") or ""))
        url = page.get("next")
    return out


def playlist_name(pid: str) -> str:
    return _call("GET", f"/playlists/{pid}?fields=name").get("name", "")


def tracks(uris: list[str]) -> list[dict]:
    """Track details for spotify:track: URIs (50 per call)."""
    out = []
    ids = [u.rsplit(":", 1)[-1] for u in uris]
    for i in range(0, len(ids), 50):
        out += [track_info(t) for t in _call("GET", "/tracks?ids=" + ",".join(ids[i:i + 50])).get("tracks") or [] if t]
    return out


def add(pid: str, uris: list[str]) -> None:
    for i in range(0, len(uris), 100):
        _call("POST", f"/playlists/{pid}/items", {"uris": uris[i:i + 100]})


def remove(pid: str, uris: list[str]) -> None:
    for i in range(0, len(uris), 100):
        _call("DELETE", f"/playlists/{pid}/items", {"items": [{"uri": u} for u in uris[i:i + 100]]})


def move(uris: list[str], to: str, frm: list[str]) -> None:
    """Add to playlist `to` (skipping tracks already in it), then remove from each playlist in `frm`."""
    if not uris:
        return
    have = {t["uri"] for t in playlist_tracks(to)}
    new = [u for u in dict.fromkeys(uris) if u not in have]
    add(to, new)
    for f in frm:
        if f and f != to:
            remove(f, list(dict.fromkeys(uris)))
