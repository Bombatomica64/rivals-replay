"""Locate and cache a replay: match ID (authenticated), CDN folder URL, or local folder.

Only the files the site's own viewer fetches are downloaded: ``manifest.json``, the
``*.v3.gz`` chunks and ``/maps/data.json``. Requests are sequential, spaced out, cached
on disk and checked against the manifest's sha256, so a re-run makes no requests.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CDN = "https://cdn.rivalsdata.com"
API = "https://api.rivalsdata.com"
MAPS_URL = f"{CDN}/maps/data.json"
USER_AGENT = "rivals-replay/0.1 (personal replay analysis; sequential, cached)"
REQUEST_GAP_S = 0.5
CDN_FOLDER_RE = re.compile(r"^https://cdn\.rivalsdata\.com/replays/((?:7d/)?[0-9a-f]{32})(?:/(?:manifest(?:-\d{1,4})?\.json)?)?$")


class SourceError(RuntimeError):
    pass


def default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "rivals-replay"


class _Http:
    def __init__(self, token: str | None = None, cookie: str | None = None, verbose: bool = True):
        self.token = token
        self.cookie = cookie
        self.verbose = verbose
        self._last = 0.0

    def _headers(self, url: str, extra: dict | None = None) -> dict:
        h = {"User-Agent": USER_AGENT}
        if url.startswith(API):
            # Same headers the viewer sends to the API; nothing is sent to the CDN.
            h["Origin"] = "https://rivalsdata.com"
            h["Referer"] = "https://rivalsdata.com/"
            if self.token:
                h["Authorization"] = f"Bearer {self.token}"
            if self.cookie:
                h["Cookie"] = self.cookie
        h.update(extra or {})
        return h

    def open(self, url: str, data: bytes | None = None, extra: dict | None = None, timeout: float = 60):
        wait = REQUEST_GAP_S - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        if self.verbose:
            print(f"  GET {url}" if data is None else f"  POST {url}", file=sys.stderr)
        req = urllib.request.Request(url, data=data, headers=self._headers(url, extra), method="POST" if data else "GET")
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace")
            hint = ""
            if url.startswith(API) and e.code in (401, 403):
                hint = " (the API needs a logged-in RivalsData session with replay access: pass --token)"
            raise SourceError(f"HTTP {e.code} for {url}{hint}: {body}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", None) or e
            raise SourceError(f"network error for {url}: {reason}") from None

    def get(self, url: str) -> bytes:
        with self.open(url) as r:
            try:
                return r.read()
            except (TimeoutError, OSError) as e:
                raise SourceError(f"network error reading {url}: {e}") from None


@dataclass
class Replay:
    folder: Path
    manifest: dict
    chunk_paths: list[Path]
    maps: dict | None
    label: str  # match id or folder name
    abilities_path: Path | None = None  # abilities.bundle.gz, when the manifest lists it and it could be fetched


def _chunk_filename(i: int, chunk: dict) -> str:
    name = chunk.get("file") or f"{i:05d}.v3.gz"
    if "/" in name or name.startswith("."):
        raise SourceError(f"unsafe chunk file name in manifest: {name!r}")
    return name


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_manifest(folder: Path) -> dict:
    for name in ("manifest.json", "manifest.json.gz"):
        p = folder / name
        if p.exists():
            raw = p.read_bytes()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            m = json.loads(raw)
            if m.get("schema_version") != 3 or not m.get("chunks") or not m.get("viewer"):
                raise SourceError(f"{p}: unsupported manifest (schema_version={m.get('schema_version')})")
            return m
    raise SourceError(f"no manifest.json in {folder}")


def _load_maps(folder: Path, cache: Path, http: _Http | None, refresh: bool = False) -> dict | None:
    for p in (folder / "maps_data.json", cache / "maps_data.json"):
        if p.exists() and not (refresh and http is not None):
            return json.loads(p.read_text())
    if http is None:
        return None
    try:
        raw = http.get(MAPS_URL)
    except (SourceError, OSError) as e:
        print(f"warning: map data unavailable ({e}); pixel coordinates omitted", file=sys.stderr)
        return None
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "maps_data.json").write_bytes(raw)
    return json.loads(raw)


def _download_chunks(manifest: dict, folder: Path, http: _Http) -> None:
    todo = []
    for i, c in enumerate(manifest["chunks"]):
        p = folder / _chunk_filename(i, c)
        if not (p.exists() and _sha256(p) == c["sha256"]):
            todo.append((i, c, p))
    if todo:
        print(f"downloading {len(todo)} of {len(manifest['chunks'])} chunks to {folder}", file=sys.stderr)
    for i, c, p in todo:
        url = c["url"]
        if url.startswith("/replays/"):
            url = API + url  # API-hosted chunk (live/preparing replays): needs the token
        elif not url.startswith(CDN + "/replays/"):
            raise SourceError(f"refusing chunk URL outside the RivalsData CDN/API: {url}")
        data = http.get(url)
        if hashlib.sha256(data).hexdigest() != c["sha256"]:
            raise SourceError(f"checksum mismatch for chunk {i} ({url})")
        tmp = p.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(p)


def _ensure_bundle(manifest: dict, folder: Path, http: "_Http | None", name: str) -> Path | None:
    """Locate (and, with network access, download and sha256-check) one of the manifest's *.bundle.gz files.

    A bundle that is missing or fails to download is a warning, not an error: the chunk analysis does not need it.
    """
    b = (manifest.get("bundles") or {}).get(name)
    if not isinstance(b, dict) or not b.get("file"):
        return None
    fname = str(b["file"])
    if "/" in fname or fname.startswith("."):
        raise SourceError(f"unsafe bundle file name in manifest: {fname!r}")
    p = folder / fname
    want = b.get("sha256")
    if p.exists() and (not want or _sha256(p) == want):
        return p
    if http is None:
        if p.exists():
            print(f"warning: {p} does not match the manifest checksum; ignoring the {name} bundle", file=sys.stderr)
        return None
    url = str(b.get("url") or "")
    if url.startswith("/replays/"):
        url = API + url
    elif not url.startswith(CDN + "/replays/"):
        print(f"warning: refusing {name} bundle URL outside the RivalsData CDN/API: {url}", file=sys.stderr)
        return None
    try:
        data = http.get(url)
    except SourceError as e:
        print(f"warning: {name} bundle not downloaded: {e}", file=sys.stderr)
        return None
    if want and hashlib.sha256(data).hexdigest() != want:
        print(f"warning: checksum mismatch for the {name} bundle ({url}); ignoring it", file=sys.stderr)
        return None
    tmp = p.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(p)
    return p


def _finish(folder: Path, manifest: dict, cache: Path, http: _Http | None, label: str,
            refresh: bool = False) -> Replay:
    if http is not None:
        _download_chunks(manifest, folder, http)  # verifies sha256 of every chunk
    paths = []
    for i, c in enumerate(manifest["chunks"]):
        p = folder / _chunk_filename(i, c)
        if not p.exists():
            raise SourceError(f"missing chunk {p.name} in {folder}")
        if http is None and c.get("sha256") and _sha256(p) != c["sha256"]:
            raise SourceError(f"checksum mismatch for {p} (corrupt or from another replay)")
        paths.append(p)
    return Replay(folder, manifest, paths, _load_maps(folder, cache, http, refresh), label,
                  abilities_path=_ensure_bundle(manifest, folder, http, "abilities"))


def from_folder(folder: str | Path, cache: Path | None = None) -> Replay:
    """Offline: uses maps_data.json from the folder or the cache if present, never the network."""
    folder = Path(folder)
    return _finish(folder, load_manifest(folder), cache or default_cache_dir(), None, folder.name)


def from_cdn_url(url: str, cache: Path | None = None, refresh: bool = False) -> Replay:
    m = CDN_FOLDER_RE.match(url.rstrip("/"))
    if not m:
        raise SourceError(f"not a RivalsData CDN replay folder: {url}")
    key = m.group(1)
    cache = cache or default_cache_dir()
    folder = cache / "cdn" / key.replace("/", "-")
    folder.mkdir(parents=True, exist_ok=True)
    http = _Http()
    mpath = folder / "manifest.json"
    if refresh or not mpath.exists():
        mpath.write_bytes(http.get(f"{CDN}/replays/{key}/manifest.json"))
    return _finish(folder, load_manifest(folder), cache, http, key.split("/")[-1], refresh)


SSE_RECONNECTS = 3


def _sse_events(resp):
    """Yield the JSON payload of each server-sent event; a final block without a blank line still counts."""
    if "text/event-stream" not in (resp.headers.get("Content-Type") or ""):
        raise SourceError(f"prepare did not return an event stream: {resp.read(300)!r}")
    buf: list[str] = []
    try:
        for raw in resp:
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                buf.append(line[5:].lstrip())
            elif not line and buf:
                yield json.loads("\n".join(buf))
                buf = []
    except (TimeoutError, OSError):
        pass  # dropped connection: the caller reconnects
    if buf:
        try:
            yield json.loads("\n".join(buf))
        except json.JSONDecodeError:
            pass  # truncated by the drop


def _prepare(match_id: str, http: _Http) -> dict:
    """POST /replays/prepare and follow the text/event-stream until the job is ready.

    If the stream ends early, reconnect with GET /replays/<job_id>/events (as the site does), a few times.
    """
    sse = {"Accept": "text/event-stream"}
    body = json.dumps({"replay_code": match_id}).encode()
    resp = http.open(f"{API}/replays/prepare", data=body, extra={"Content-Type": "application/json", **sse}, timeout=600)
    last = None
    for attempt in range(SSE_RECONNECTS + 1):
        with resp:
            for ev in _sse_events(resp):
                last = ev
                prog = ev.get("progress") or (ev.get("stream") or {}).get("available_s")
                print(f"  prepare: {ev.get('state')} {prog if prog is not None else ''}", file=sys.stderr)
                if ev.get("state") == "failed":
                    raise SourceError(f"replay preparation failed: {ev.get('error') or ev}")
                if ev.get("state") == "ready":
                    return ev
        job = str((last or {}).get("job_id", ""))
        if attempt == SSE_RECONNECTS or not re.fullmatch(r"[a-f0-9-]{36}", job):
            break
        print(f"  prepare: stream ended, reconnecting ({attempt + 1}/{SSE_RECONNECTS})", file=sys.stderr)
        resp = http.open(f"{API}/replays/{job}/events", extra=sse, timeout=600)
    raise SourceError(f"prepare stream ended before the replay was ready (last event: {last})")


def from_match_id(match_id: str, token: str | None, cookie: str | None = None,
                  cache: Path | None = None, refresh: bool = False) -> Replay:
    cache = cache or default_cache_dir()
    folder = cache / "match" / match_id
    mpath = folder / "manifest.json"
    http = _Http(token=token, cookie=cookie)
    if refresh or not mpath.exists():
        if not token and not cookie:
            raise SourceError(
                "a match ID needs a RivalsData session: pass --token (the value of localStorage "
                "'rivals.auth.jwt.v2' on rivalsdata.com) or set RIVALSDATA_TOKEN; or pass the CDN "
                "folder URL / a local folder instead")
        folder.mkdir(parents=True, exist_ok=True)
        ev = _prepare(match_id, http)
        url = ev.get("manifest_url") or ""
        if CDN_FOLDER_RE.match(url):
            if not re.search(r"/manifest(?:-\d{1,4})?\.json$", url):
                url = url.rstrip("/") + "/manifest.json"  # a bare folder URL
            raw = http.get(url)
        elif re.fullmatch(r"[a-f0-9-]{36}", str(ev.get("job_id", ""))):
            raw = http.get(f"{API}/replays/{ev['job_id']}/manifest")
        else:
            raise SourceError(f"ready event without a usable manifest: {ev}")
        mpath.write_bytes(raw)
        (folder / "prepare.json").write_text(json.dumps(ev, indent=2))
    return _finish(folder, load_manifest(folder), cache, http, match_id, refresh)


def resolve(source: str, token: str | None = None, cookie: str | None = None,
            cache: Path | None = None, refresh: bool = False) -> Replay:
    if re.fullmatch(r"\d{6,20}", source) and not Path(source).exists():
        return from_match_id(source, token, cookie, cache, refresh)
    if source.startswith(("http://", "https://")):
        return from_cdn_url(source, cache, refresh)
    p = Path(source)
    if p.is_file() and p.name.startswith("manifest"):
        p = p.parent
    if not p.is_dir():
        raise SourceError(f"source is not a match ID, CDN URL or folder: {source}")
    return from_folder(p, cache)
