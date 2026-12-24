"""Managed yt-dlp standalone binary + wrapper.

Ported from JeremySNR/clip-forge src/main/pipeline/ytdlp.ts (MIT — see
VENDORED-LICENSES.md): the standalone binary (not the pip package) is
downloaded to PUBLIKCLIP_HOME/bin on first use so the built-in self-updater
keeps working — sites change their players constantly and a stale yt-dlp is
the most common cause of extractor failures. On any yt-dlp failure we run
`-U` once per process and retry once (withSelfUpdateRetry pattern).

Every invocation has a clock on what ARRIVES, not on what yt-dlp prints: a
dead connection makes it print retry lines for many minutes. See _Silence and
rule WAIT-4 in docs/INVARIANTS.md.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

from .. import config
from ..render import ffmpeg_bin

ProgressFn = Callable[[float, str], None]  # (fraction 0..1 or -1, message)


class YtDlpError(Exception):
    """yt-dlp process failure with a cleaned, user-facing message."""


class ConnectionStopped(YtDlpError):
    """The network is the story: a newer yt-dlp would not help, Try again does."""

    def __init__(self, said: str = "") -> None:
        if _NO_SERVER_RE.search(said):  # offline, or an address typed wrong
            super().__init__(
                "The connection stopped: no server was found at that address. Check that the address "
                "is typed right and that this computer is online, then press Try again."
            )
        else:
            super().__init__(
                "The connection stopped: nothing more arrived. Check your internet connection, "
                "then press Try again. What already arrived is kept."
            )


_NO_SERVER_RE = re.compile(r"Failed to resolve|getaddrinfo|name resolution|nodename nor servname", re.IGNORECASE)
# What a person can link to directly (app/src/files.ts takes the same files).
_VIDEO_FILE_EXTS = {"mp4", "mov", "m4v", "mkv", "webm", "avi", "mpg", "mpeg", "mts", "m2ts", "wmv", "flv"}


def _binary_name() -> str:
    system = platform.system()
    if system == "Windows":
        return "yt-dlp.exe"
    if system == "Darwin":
        return "yt-dlp_macos"
    return "yt-dlp_linux"


def binary_path() -> Path:
    return config.bin_dir() / _binary_name()


def ensure_ytdlp(progress: ProgressFn) -> Path:
    """Download the official standalone binary on first use (~30 MB)."""
    path = binary_path()
    if path.exists():
        return path
    progress(-1, "Downloading yt-dlp (one-time setup)…")
    config.ensure_home()
    url = f"https://github.com/yt-dlp/yt-dlp/releases/latest/download/{_binary_name()}"
    tmp = path.with_suffix(".download")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=config.HTTP_TIMEOUT) as res:
            if res.status_code != 200:
                raise YtDlpError(
                    f"Could not download yt-dlp (HTTP {res.status_code}). Check your connection."
                )
            total = int(res.headers.get("content-length", 0))
            seen = 0
            with open(tmp, "wb") as fh:
                for chunk in res.iter_bytes():
                    fh.write(chunk)
                    seen += len(chunk)
                    if total:
                        progress(min(1.0, seen / total) * 0.15, "Downloading yt-dlp (one-time setup)…")
    except httpx.TransportError as err:
        raise ConnectionStopped() from err
    tmp.chmod(0o755)
    tmp.replace(path)
    return path


def _clean_error(stderr: str) -> str:
    """Last ERROR: line, with extractor prefixes stripped (clip-forge)."""
    lines = stderr.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("ERROR:"):
            # After its last download retry yt-dlp puts the reason on the next line.
            text = lines[i] if lines[i].strip() != "ERROR:" else "ERROR: " + "".join(lines[i + 1 : i + 2])
            return re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*[^\s:]*:?\s*)?", "", text).strip()
    return ""


def is_auth_error(message: str) -> bool:
    """Site refused the anonymous request — surface a clear next step."""
    return bool(
        re.search(
            r"log ?in|sign ?in|password|private|members only|purchase|cookies|401|403|authoriz",
            message,
            re.IGNORECASE,
        )
    )


# How yt-dlp words a connection that gave nothing. An "HTTP Error nnn" is an answer, not silence.
_NO_CONNECTION_RE = re.compile(
    r"timed out|TransportError|Connection (refused|reset|aborted)|RemoteDisconnected|Failed to (resolve|establish)"
    r"|getaddrinfo|name resolution|unreachable|No route to host|IncompleteRead|more expected|Remote end closed",
    re.IGNORECASE,
)
_PROGRESS_TAG = "PCPROG"
_PROGRESS_TEMPLATE = (
    f"download:{_PROGRESS_TAG} %(progress.downloaded_bytes)s %(progress.total_bytes)s "
    "%(progress.total_bytes_estimate)s %(info.vcodec)s %(progress.filename)s"
)
_LOCAL_RE = re.compile(r"^\[(Merger|Fixup\w*|VideoConvertor|VideoRemuxer|Metadata|MoveFiles)\]")


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:  # "NA"
        return 0.0


class _Silence:
    """When did yt-dlp last get something from the network (rule WAIT-4)?

    Something arrived: a file has more bytes than at its last report, or a step of
    reading the link began with no failed request before it. Retry and warning
    lines are not arrivals."""

    def __init__(self) -> None:
        self.since = time.monotonic()
        self.failing = False  # a request found nothing since the last arrival
        self.local = False  # joining and fixing files: no network in use
        self._failed_step = False
        self._bytes: dict[str, float] = {}

    def _arrived(self) -> None:
        self.since = time.monotonic()
        self.failing = False

    def read(self, line: str) -> None:
        if line.startswith(_PROGRESS_TAG):
            self.local = False
            done, _, _, _, name = line.split(" ", 5)[1:]
            if _number(done) > self._bytes.get(name, 0):
                self._arrived()
            self._bytes[name] = _number(done)
        elif line.startswith("{"):  # the answer of -J: its texts are not reports
            self._arrived()
        elif line.startswith(("WARNING:", "ERROR:")) or "Got error" in line:
            if "HTTP Error" not in line and _NO_CONNECTION_RE.search(line):
                self.failing = self._failed_step = True
        elif _LOCAL_RE.match(line):
            self.local = True
        elif line.startswith("[") and not line.startswith("[download]"):
            # A step of reading the link. The download itself reports in bytes.
            if not self._failed_step:
                self._arrived()
            self._failed_step = False

    def too_long(self) -> bool:
        if self.local:
            limit = config.LOCAL_MERGE_TIMEOUT
        else:
            limit = config.LINK_SILENCE_TIMEOUT if self.failing else config.SUBPROCESS_INACTIVITY_TIMEOUT
        return time.monotonic() - self.since >= limit


def _kill_tree(proc: subprocess.Popen) -> None:
    """The standalone yt-dlp is a launcher with the real program as its child."""
    if platform.system() == "Windows":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.terminate()  # the launcher hands this on; a kill would leave the child
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def _run(bin_path: Path, args: list[str], on_line: Callable[[str, _Silence], None] | None = None) -> str:
    """Run yt-dlp, streaming its lines, and stop it when nothing arrives for too long."""
    proc = subprocess.Popen(
        [str(bin_path), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    silence = _Silence()
    lock = threading.Lock()
    stalled = False

    def _pump(stream, sink: list[str]) -> None:
        for line in stream:
            sink.append(line)
            with lock:
                silence.read(line)
                if on_line:
                    on_line(line.rstrip("\n"), silence)

    threads = [
        threading.Thread(target=_pump, args=(proc.stdout, stdout_parts), daemon=True),
        threading.Thread(target=_pump, args=(proc.stderr, stderr_parts), daemon=True),
    ]
    for t in threads:
        t.start()
    while True:
        try:
            code = proc.wait(timeout=1)
            break
        except subprocess.TimeoutExpired:
            if silence.too_long():
                stalled = True
                _kill_tree(proc)
    for t in threads:
        t.join(timeout=5)
    if stalled:
        raise ConnectionStopped()
    if code != 0:
        stderr = "".join(stderr_parts)[-65536:]
        msg = _clean_error(stderr) or f"yt-dlp exited with code {code}"
        if "HTTP Error" not in msg and (silence.failing or _NO_CONNECTION_RE.search(msg)):
            raise ConnectionStopped(msg)
        raise YtDlpError(msg)
    return "".join(stdout_parts)


_self_updated_this_run = False


def _with_self_update_retry(bin_path: Path, progress: ProgressFn, fn: Callable[[], str]) -> str:
    global _self_updated_this_run
    try:
        return fn()
    except ConnectionStopped:
        raise  # a second try of the same silence only doubles the wait
    except YtDlpError as original:
        if _self_updated_this_run:
            raise
        _self_updated_this_run = True
        progress(-1, "Updating yt-dlp…")
        try:
            _run(bin_path, ["-U"])
        except YtDlpError:
            raise original from None  # updater failed; the original error is the story
        return fn()


@dataclass
class UrlMeta:
    id: str
    title: str
    duration_sec: float
    webpage_url: str
    # YouTube "most replayed" heatmap: [{start_time, end_time, value}] with
    # value normalized 0..1. Real human engagement data — the free ground
    # truth for the interest curve (PLAN.md stage 5). None if unavailable.
    heatmap: list[dict] | None = None
    raw: dict = field(default_factory=dict, repr=False)


def _pick_playlist_entry(data: dict) -> dict:
    """Some sites resolve to a playlist (archive.org items). Pick the longest
    entry — almost always the main video (clip-forge pattern)."""
    entries = [e for e in data.get("entries") or [] if (e.get("duration") or 0) > 0]
    if not entries:
        raise YtDlpError("This URL does not contain a downloadable video.")
    main = max(entries, key=lambda e: e.get("duration") or 0)
    merged = dict(main)
    merged.setdefault("title", data.get("title"))
    if main.get("url"):
        merged["webpage_url"] = main["url"]
    return merged


# One request with no byte for 20 s is given up and asked again, 3 s later; WAIT-4 ends the whole.
_NETWORK_ARGS = ["--socket-timeout", "20", "--retry-sleep", "3", "--retry-sleep", "fragment:3"]
_RETRYING = "The connection stopped. Trying again…"


def fetch_meta(url: str, progress: ProgressFn) -> UrlMeta:
    bin_path = ensure_ytdlp(progress)
    progress(-1, "Reading the link…")

    def _on_line(line: str, silence: _Silence) -> None:
        if silence.failing:
            progress(-1, _RETRYING)

    def _go() -> str:
        # --no-quiet: the step and retry lines are what the silence clock reads.
        args = ["-J", "--no-quiet", "--no-playlist", *_NETWORK_ARGS, url]
        return _run(bin_path, args, on_line=_on_line)

    out = _with_self_update_retry(bin_path, progress, _go)
    data = json.loads(next(line for line in reversed(out.splitlines()) if line.startswith("{")))
    if data.get("_type") == "playlist":
        data = _pick_playlist_entry(data)
    # A link straight to a video file has no length until the file is here.
    direct_video = bool(data.get("direct")) and str(data.get("ext", "")).lower() in _VIDEO_FILE_EXTS
    if not direct_video and (not data.get("duration") or data["duration"] <= 0):
        raise YtDlpError("This URL does not point to a downloadable video.")
    heatmap = data.get("heatmap")
    if isinstance(heatmap, list) and heatmap:
        heatmap = [
            {
                "start_time": float(seg.get("start_time", 0.0)),
                "end_time": float(seg.get("end_time", 0.0)),
                "value": float(seg.get("value", 0.0)),
            }
            for seg in heatmap
            if isinstance(seg, dict)
        ]
    else:
        heatmap = None
    return UrlMeta(
        id=str(data.get("id", "video")),
        title=str(data.get("title", "Imported video")),
        duration_sec=float(data.get("duration") or 0),
        webpage_url=str(data.get("webpage_url") or data.get("url") or url),
        heatmap=heatmap,
        raw=data,
    )


DOWNLOAD_FORMAT = (
    f"bv*[height<={config.MAX_HEIGHT}][ext=mp4]+ba[ext=m4a]"
    f"/b[height<={config.MAX_HEIGHT}][ext=mp4]/b"
)

def download(url: str, out_path: Path, progress: ProgressFn) -> None:
    bin_path = ensure_ytdlp(progress)
    # The ffmpeg publikclip resolved, not whatever a login shell's PATH holds:
    # a desktop launch has neither Homebrew nor the fetched static build on it.
    ffmpeg = ffmpeg_bin.ffmpeg()
    if not os.path.isabs(ffmpeg):
        ffmpeg = shutil.which(ffmpeg)
    args = [
        "-f", DOWNLOAD_FORMAT,
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--newline",
        *_NETWORK_ARGS,
        # A .part file is continued at each retry and at Try again.
        "--retries", "30",
        "--fragment-retries", "30",
        "--abort-on-unavailable-fragments",  # never a video with holes
        # Small reads, so a slow connection still reports bytes; one report a second.
        "--buffer-size", "16K",
        "--no-resize-buffer",
        "--progress-delta", "1",
        "--progress-template", _PROGRESS_TEMPLATE,
    ]
    if ffmpeg:
        args += ["--ffmpeg-location", ffmpeg]
    args += ["-o", str(out_path), url]

    # Ingest runs 0.15..0.95 for the download. A second file (the sound) never moves the bar back.
    shown = [0.15, "Downloading video…"]

    def _on_line(line: str, silence: _Silence) -> None:
        if line.startswith(_PROGRESS_TAG):
            done, total, estimate, vcodec, _ = line.split(" ", 5)[1:]
            size = _number(total) or _number(estimate)
            what = "sound" if vcodec == "none" else "video"
            amount = f"{_number(done) / 1e6:.1f}"
            if size:
                shown[0] = max(shown[0], 0.15 + min(1.0, _number(done) / size) * 0.8)
                amount += f" of {size / 1e6:.1f}"
            shown[1] = f"Downloading {what}… {amount} MB"
            progress(shown[0], shown[1])
        elif silence.failing:
            progress(shown[0], _RETRYING)
        elif line.startswith("[Merger]"):
            progress(0.96, "Merging streams…")

    def _go() -> str:
        return _run(bin_path, args, on_line=_on_line)

    _with_self_update_retry(bin_path, progress, _go)
    if not out_path.exists():
        # yt-dlp may add an extension when the template lacks one
        candidates = list(out_path.parent.glob(out_path.name + ".*"))
        if candidates:
            candidates[0].replace(out_path)
        else:
            raise YtDlpError("Download finished but no output file was produced.")
