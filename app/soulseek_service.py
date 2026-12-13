"""
Soulseek source — lossless FLAC from the Soulseek network via a local slskd instance.

slskd (https://github.com/slskd/slskd) is a headless Soulseek client with a REST API.
Freedify uses it to search for a track, pick the best FLAC result, download it, and
move the finished file into the Freedify cache / Library. slskd must run on the same
machine as Freedify (Freedify reads the finished file from slskd's downloads folder).

Soulseek is peer-to-peer, so a first play can take anywhere from seconds to minutes
(or never, if nobody online shares the track). The play request waits up to
SOULSEEK_WAIT_SECONDS; if the download isn't done by then it keeps going in the
background and lands in the Library, so the next play is instant.

Configuration (environment / .env):
  SLSKD_URL                  e.g. http://localhost:5030           (required)
  SLSKD_API_KEY              slskd API key (SLSKD_API_KEY in slskd) (required)
  SLSKD_DOWNLOADS_DIR        slskd's downloads folder, as seen by Freedify (required)
  SOULSEEK_MODE              only | first | fallback   (default: only)
  SOULSEEK_WAIT_SECONDS      how long a play request waits (default: 28)
  SOULSEEK_MAX_FETCH_MINUTES give up on a background fetch after this (default: 20)
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

SLSKD_URL = os.environ.get("SLSKD_URL", "").strip().rstrip("/")
SLSKD_API_KEY = os.environ.get("SLSKD_API_KEY", "").strip()
SLSKD_DOWNLOADS_DIR = os.environ.get("SLSKD_DOWNLOADS_DIR", "").strip()
SOULSEEK_MODE = os.environ.get("SOULSEEK_MODE", "only").strip().lower()
SOULSEEK_WAIT_SECONDS = float(os.environ.get("SOULSEEK_WAIT_SECONDS", "28"))
SOULSEEK_MAX_FETCH_MINUTES = float(os.environ.get("SOULSEEK_MAX_FETCH_MINUTES", "20"))

# Matching / selection tuning
DURATION_TOLERANCE_S = 3          # reject files whose length differs by more than this
MIN_FLAC_KBPS = 250               # below this a "FLAC" is almost certainly not real CD audio
SEARCH_BUDGET_S = 12.0            # max time spent collecting search results
QUEUE_PATIENCE_S = 20.0           # give up on a peer that hasn't started sending by then
STALL_TIMEOUT_S = 45.0            # give up on a transfer that stops making progress
MAX_CANDIDATES = 4                # peers to try per track before giving up
MAX_CONCURRENT_FETCHES = 3

# Words that mark a different recording than the one requested, unless the requested
# title itself contains them.
VERSION_WORDS = {
    "live", "remix", "rmx", "instrumental", "karaoke", "acoustic", "demo",
    "cover", "edit", "mix", "acapella", "a cappella", "sped", "slowed", "nightcore",
}


# ----------------------------------------------------------------------------
# Text matching helpers
# ----------------------------------------------------------------------------

def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ").replace("'", "").replace("’", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def tokens(text: str) -> List[str]:
    return normalize(text).split()


def core_title(title: str) -> str:
    """Title without parentheticals, ' - Remastered 2011' style suffixes or 'feat.' parts."""
    t = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", title or "")
    t = re.split(r"\s+-\s+", t)[0]
    t = re.split(r"\b(?:feat|ft|featuring)\b\.?", t, flags=re.IGNORECASE)[0]
    return t.strip() or (title or "")


def primary_artist(artist: str) -> str:
    a = re.split(r",|&|\bfeat\b\.?|\bft\b\.?|\bx\b|\band\b", artist or "", flags=re.IGNORECASE)[0]
    return a.strip() or (artist or "")


def split_remote_path(filename: str) -> Tuple[str, List[str]]:
    """Soulseek paths are usually Windows-style. Returns (basename, [dir parts])."""
    parts = [p for p in re.split(r"[\\/]", filename or "") if p]
    if not parts:
        return "", []
    return parts[-1], parts[:-1]


def _has_phrase(haystack_tokens: List[str], needle_tokens: List[str]) -> bool:
    """True if every needle token appears in the haystack (order-independent)."""
    if not needle_tokens:
        return False
    hay = set(haystack_tokens)
    return all(t in hay for t in needle_tokens)


# ----------------------------------------------------------------------------
# Candidate scoring
# ----------------------------------------------------------------------------

def score_file(response: Dict[str, Any], file: Dict[str, Any], target: Dict[str, Any]) -> Optional[float]:
    """Score one search result file against the wanted track; None means reject.

    target keys: title, artist, album, duration (seconds, int|None), hires (bool)
    """
    if file.get("isLocked"):
        return None

    remote = file.get("filename") or ""
    basename, dirs = split_remote_path(remote)
    ext = (file.get("extension") or Path(basename).suffix.lstrip(".")).lower()
    if ext != "flac":
        return None

    size = int(file.get("size") or 0)
    if size < 1_000_000:
        return None

    length = file.get("length")
    duration = target.get("duration")
    if length and duration:
        if abs(int(length) - int(duration)) > DURATION_TOLERANCE_S:
            return None
    if length and size:
        kbps = size * 8 / max(int(length), 1) / 1000
        if kbps < MIN_FLAC_KBPS:
            return None

    name_tokens = tokens(Path(basename).stem)
    path_tokens = tokens(" ".join(dirs)) + name_tokens

    title_tokens = tokens(core_title(target.get("title", "")))
    if not _has_phrase(name_tokens, title_tokens):
        return None

    # Reject other versions (live / remix / instrumental ...) unless requested
    wanted_full = set(tokens(target.get("title", "")))
    extra = set(name_tokens) - set(title_tokens)
    if any(w in extra and w not in wanted_full for w in VERSION_WORDS):
        return None

    artist_tokens = tokens(primary_artist(target.get("artist", "")))
    album_tokens = tokens(core_title(target.get("album", "")))
    artist_match = _has_phrase(path_tokens, artist_tokens)
    album_match = _has_phrase(path_tokens, album_tokens)
    if (artist_tokens or album_tokens) and not (artist_match or album_match):
        return None

    score = 100.0
    if artist_match:
        score += 25
    if album_match:
        score += 10

    if length and duration:
        score += 10 - 3 * abs(int(length) - int(duration))
    else:
        score -= 15  # can't verify it's the right recording

    bit_depth = file.get("bitDepth")
    if target.get("hires"):
        if bit_depth and bit_depth >= 24:
            score += 15
    elif bit_depth and bit_depth >= 24:
        score -= 5  # bigger download, no benefit when Hi-Res is off

    if response.get("hasFreeUploadSlot"):
        score += 30
    else:
        score -= 10 + min(int(response.get("queueLength") or 0), 50) * 0.5

    speed_mb = (response.get("uploadSpeed") or 0) / 1_000_000
    score += min(speed_mb, 10) * 2
    return score


def rank_candidates(responses: List[Dict[str, Any]], target: Dict[str, Any]) -> List[Tuple[float, Dict, Dict]]:
    """Return [(score, response, file)] best first, at most one file per peer."""
    best_per_user: Dict[str, Tuple[float, Dict, Dict]] = {}
    for resp in responses or []:
        user = resp.get("username")
        if not user:
            continue
        for f in resp.get("files") or []:
            s = score_file(resp, f, target)
            if s is None:
                continue
            if user not in best_per_user or s > best_per_user[user][0]:
                best_per_user[user] = (s, resp, f)
    return sorted(best_per_user.values(), key=lambda x: x[0], reverse=True)


def parse_state(state: str) -> set:
    return {s.strip() for s in (state or "").split(",") if s.strip()}


# ----------------------------------------------------------------------------
# slskd client + fetch orchestration
# ----------------------------------------------------------------------------

class SoulseekPending(Exception):
    """Raised internally when a fetch is still running after the wait budget."""


class SoulseekService:
    def __init__(self, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None
        self._post_lock = asyncio.Lock()  # slskd allows one concurrent search/enqueue POST
        self._sem = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)
        self._inflight: Dict[str, asyncio.Task] = {}
        self._status: Dict[str, Dict[str, Any]] = {}
        self.url = SLSKD_URL
        self.api_key = SLSKD_API_KEY
        self.downloads_dir = SLSKD_DOWNLOADS_DIR
        self.mode = SOULSEEK_MODE if SOULSEEK_MODE in ("only", "first", "fallback") else "only"
        self.wait_seconds = SOULSEEK_WAIT_SECONDS
        self.max_fetch_seconds = SOULSEEK_MAX_FETCH_MINUTES * 60

    # --- config / status ---------------------------------------------------

    def is_enabled(self) -> bool:
        return bool(self.url and self.api_key and self.downloads_dir)

    def status(self, key: str) -> Optional[Dict[str, Any]]:
        st = self._status.get(key)
        if st and st["state"] in ("done", "failed") and time.time() - st["updated"] > 600:
            self._status.pop(key, None)
            return None
        return st

    def _set_status(self, key: str, state: str, detail: str = "", **extra):
        self._status[key] = {"state": state, "detail": detail, "updated": time.time(), **extra}

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=f"{self.url}/api/v0",
                headers={"X-API-Key": self.api_key},
                timeout=httpx.Timeout(15.0),
                transport=self._transport,
            )
        return self._client

    async def health(self) -> Dict[str, Any]:
        """Report whether slskd is reachable and logged in to Soulseek."""
        if not self.is_enabled():
            return {"enabled": False}
        try:
            r = await self.client.get("/server")
            data = r.json() if r.status_code == 200 else {}
            return {
                "enabled": True,
                "reachable": r.status_code == 200,
                "connected": bool(data.get("isConnected")),
                "logged_in": bool(data.get("isLoggedIn")),
                "mode": self.mode,
            }
        except Exception as e:
            return {"enabled": True, "reachable": False, "error": str(e), "mode": self.mode}

    # --- slskd API wrappers --------------------------------------------------

    async def _post_with_retry(self, path: str, json: Any) -> httpx.Response:
        async with self._post_lock:
            for _ in range(20):
                r = await self.client.post(path, json=json)
                if r.status_code != 429:
                    return r
                await asyncio.sleep(0.5)
            return r

    async def _search(self, text: str, target: Dict[str, Any]) -> List[Dict[str, Any]]:
        r = await self._post_with_retry("/searches", {
            "searchText": text,
            "searchTimeout": 6,
            "responseLimit": 200,
            "fileLimit": 5000,
            "filterResponses": True,
        })
        if r.status_code not in (200, 201):
            logger.warning(f"slskd search failed ({r.status_code}): {r.text[:200]}")
            return []
        search_id = r.json().get("id")
        started = time.monotonic()
        responses: List[Dict[str, Any]] = []
        polls = 0
        try:
            while True:
                await asyncio.sleep(1.0)
                polls += 1
                elapsed = time.monotonic() - started
                s = await self.client.get(f"/searches/{search_id}")
                body = s.json() if s.status_code == 200 else {}
                done = s.status_code != 200 or body.get("isComplete") or "Completed" in parse_state(body.get("state", ""))
                # From ~4s in, check every other poll whether a strong candidate is already in.
                if done or elapsed >= SEARCH_BUDGET_S or (polls >= 4 and polls % 2 == 0):
                    rr = await self.client.get(f"/searches/{search_id}/responses")
                    responses = rr.json() if rr.status_code == 200 else []
                    ranked = rank_candidates(responses, target)
                    strong = ranked and ranked[0][1].get("hasFreeUploadSlot") and ranked[0][0] >= 150
                    if done or elapsed >= SEARCH_BUDGET_S or strong:
                        return responses
        finally:
            try:
                await self.client.delete(f"/searches/{search_id}")
            except Exception:
                pass

    async def _enqueue(self, username: str, filename: str, size: int) -> Optional[Dict[str, Any]]:
        r = await self._post_with_retry(
            f"/transfers/downloads/{quote(username, safe='')}",
            [{"filename": filename, "size": size}],
        )
        if r.status_code not in (200, 201):
            logger.info(f"slskd enqueue from {username} failed ({r.status_code}): {r.text[:200]}")
            return None
        enqueued = (r.json() or {}).get("enqueued") or []
        return enqueued[0] if enqueued else None

    async def _get_transfer(self, username: str, transfer_id: str) -> Optional[Dict[str, Any]]:
        r = await self.client.get(f"/transfers/downloads/{quote(username, safe='')}/{transfer_id}")
        return r.json() if r.status_code == 200 else None

    async def _remove_transfer(self, username: str, transfer_id: str):
        try:
            await self.client.delete(
                f"/transfers/downloads/{quote(username, safe='')}/{transfer_id}",
                params={"remove": "true"},
            )
        except Exception:
            pass

    # --- local file handling -----------------------------------------------

    def _find_local_file(self, remote_filename: str, size: int, since: float) -> Optional[Path]:
        """Locate slskd's finished file by name and exact size."""
        root = Path(self.downloads_dir)
        if not root.is_dir():
            logger.error(f"SLSKD_DOWNLOADS_DIR does not exist: {root}")
            return None
        basename, _ = split_remote_path(remote_filename)
        stem = Path(basename).stem
        matches: List[Tuple[int, float, Path]] = []
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if not name.lower().endswith(".flac"):
                    continue
                p = Path(dirpath) / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size != size or st.st_mtime < since - 5:
                    continue
                rank = 0 if name == basename else (1 if name.startswith(stem[:20]) else 2)
                matches.append((rank, -st.st_mtime, p))
        matches.sort()
        return matches[0][2] if matches else None

    @staticmethod
    def _delete_local(path: Path):
        try:
            path.unlink(missing_ok=True)
            parent = path.parent
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError as e:
            logger.debug(f"Could not clean up {path}: {e}")

    # --- download one candidate ------------------------------------------------

    async def _download(self, key: str, username: str, file: Dict[str, Any], deadline: float) -> Optional[bytes]:
        filename, size = file["filename"], int(file["size"])
        since = time.time()
        transfer = await self._enqueue(username, filename, size)
        if not transfer:
            return None
        tid = transfer.get("id")
        started = time.monotonic()
        last_progress = started
        last_bytes = 0
        try:
            while True:
                await asyncio.sleep(1.0)
                now = time.monotonic()
                t = await self._get_transfer(username, tid)
                if not t:
                    return None
                states = parse_state(t.get("state", ""))
                done_bytes = int(t.get("bytesTransferred") or 0)
                pct = float(t.get("percentComplete") or (done_bytes * 100 / size if size else 0))
                self._set_status(key, "downloading", f"from {username}", progress=round(pct, 1))

                if "Succeeded" in states:
                    loop = asyncio.get_running_loop()
                    path = await loop.run_in_executor(None, self._find_local_file, filename, size, since)
                    if not path:
                        logger.error(f"slskd finished {filename} but the file wasn't found under {self.downloads_dir}")
                        return None
                    data = await loop.run_in_executor(None, path.read_bytes)
                    await loop.run_in_executor(None, self._delete_local, path)
                    return data
                if "Completed" in states:
                    logger.info(f"Soulseek transfer from {username} ended: {t.get('state')}")
                    return None

                if done_bytes > last_bytes:
                    last_bytes, last_progress = done_bytes, now
                if done_bytes == 0 and "InProgress" not in states and now - started > QUEUE_PATIENCE_S:
                    logger.info(f"Peer {username} didn't start within {QUEUE_PATIENCE_S}s — trying next")
                    return None
                if done_bytes > 0 and now - last_progress > STALL_TIMEOUT_S:
                    logger.info(f"Transfer from {username} stalled — trying next")
                    return None
                if now > deadline:
                    return None
        finally:
            await self._remove_transfer(username, tid)

    # --- full fetch ------------------------------------------------------------

    @staticmethod
    def _verify_flac(data: bytes, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Parse the FLAC header; reject corrupt files and wrong-length recordings."""
        try:
            from mutagen.flac import FLAC
            info = FLAC(io.BytesIO(data)).info
        except Exception as e:
            logger.info(f"Downloaded file is not a valid FLAC: {e}")
            return None
        duration = target.get("duration")
        if duration and abs(info.length - duration) > DURATION_TOLERANCE_S + 1:
            logger.info(f"Downloaded FLAC length {info.length:.0f}s != expected {duration}s — rejected")
            return None
        return {"bit_depth": info.bits_per_sample, "sample_rate": info.sample_rate, "length": info.length}

    def _queries(self, target: Dict[str, Any]) -> List[str]:
        artist = primary_artist(target.get("artist", ""))
        title = core_title(target.get("title", ""))
        album = core_title(target.get("album", ""))
        qs = []
        if artist and title:
            qs.append(normalize(f"{artist} {title}"))
        elif title:
            qs.append(normalize(title))
        if artist and album and normalize(album) != normalize(title):
            qs.append(normalize(f"{artist} {album}"))  # album folders are often the better hit
        seen, out = set(), []
        for q in qs:
            if q and q not in seen:
                seen.add(q)
                out.append(q)
        return out

    async def _run(self, key: str, target: Dict[str, Any],
                   finalize: Callable[[bytes, Dict[str, Any]], Any]) -> Optional[Tuple[bytes, Dict[str, Any]]]:
        deadline = time.monotonic() + self.max_fetch_seconds
        label = f"{target.get('artist', '')} - {target.get('title', '')}".strip(" -")
        try:
            async with self._sem:
                tried_users: set = set()
                for query in self._queries(target):
                    self._set_status(key, "searching", query, title=label)
                    responses = await self._search(query, target)
                    ranked = [c for c in rank_candidates(responses, target) if c[1]["username"] not in tried_users]
                    logger.info(f"Soulseek '{query}': {len(responses)} peers, {len(ranked)} usable FLAC candidates")
                    for score, resp, file in ranked[:MAX_CANDIDATES]:
                        if time.monotonic() > deadline:
                            break
                        user = resp["username"]
                        tried_users.add(user)
                        logger.info(f"Soulseek: trying {user} (score {score:.0f}): {file['filename']}")
                        data = await self._download(key, user, file, deadline)
                        if not data:
                            continue
                        info = self._verify_flac(data, target)
                        if not info:
                            continue
                        result = await finalize(data, info)
                        self._set_status(key, "done", f"from {user}", title=label)
                        return result
                self._set_status(key, "failed", "No usable FLAC found on Soulseek", title=label)
                return None
        except Exception as e:
            logger.exception(f"Soulseek fetch failed for {label}")
            self._set_status(key, "failed", str(e), title=label)
            return None
        finally:
            self._inflight.pop(key, None)

    async def fetch(self, key: str, target: Dict[str, Any],
                    finalize: Callable[[bytes, Dict[str, Any]], Any],
                    wait: Optional[float] = None) -> Optional[Tuple[bytes, Dict[str, Any]]]:
        """Fetch a track, waiting up to `wait` seconds.

        `finalize(flac_bytes, file_info)` turns the raw download into the final
        (bytes, meta) result and persists it; it runs even if the caller stopped
        waiting, so slow downloads still end up in the Library.
        Raises SoulseekPending if the download is still running after `wait`.
        """
        task = self._inflight.get(key)
        if task is None:
            self._set_status(key, "searching", "", title=f"{target.get('artist', '')} - {target.get('title', '')}")
            task = asyncio.create_task(self._run(key, target, finalize))
            self._inflight[key] = task
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=self.wait_seconds if wait is None else wait)
        except asyncio.TimeoutError:
            raise SoulseekPending(key)


soulseek_service = SoulseekService()
