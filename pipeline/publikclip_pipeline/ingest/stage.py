"""Ingest stage: URL or file → job-dir media + analysis audio + heatmap.

Artifacts produced in the job dir:
    media.mp4      (URL jobs; file jobs keep the source path unless normalized)
    audio16k.wav   16 kHz mono analysis audio (shared by all M1 models)
    heatmap in the checkpoint data (YouTube most-replayed, when available)
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ..jobs import queue as jobs_queue
from ..jobs.queue import Stage, StageContext, StageError
from ..render import ffmpeg_bin
from . import normalize, ytdlp


def _sample_hash(path: Path) -> str:
    """Cheap staleness fingerprint for external source files: size + first MiB."""
    h = hashlib.sha256()
    h.update(str(path.stat().st_size).encode())
    with open(path, "rb") as fh:
        h.update(fh.read(1024 * 1024))
    return h.hexdigest()[:16]


def _unreadable(job, media_path: Path, err: Exception) -> StageError:
    """What is wrong with the video, when ffmpeg cannot read it (rule INPUT-2). A full disk or a
    full memory is not the video's fault: that error stays as it is."""
    said = str(err)
    if re.search(r"No space left|Cannot allocate|not enough (space|memory)", said, re.IGNORECASE):
        return StageError(said)
    name = "the video at that address" if job.source_type == "url" else Path(job.source).name
    if job.source_type == "url":
        media_path.unlink(missing_ok=True)  # publikclip's own download: Try again fetches it anew
    if "No video stream" in said:
        return StageError(f"This video file cannot be read: {name} has no picture in it.")
    # ffmpeg's own last line, without the path in front of it.
    detail = said.strip().splitlines()[-1].replace(f"{media_path}: ", "")[-200:]
    return StageError(f"This video file cannot be read: {name} is damaged, incomplete or not a video. (ffmpeg: {detail})")


class IngestStage(Stage):
    name = "ingest"
    schema_version = 1

    def artifacts_ok(self, ctx: StageContext, data: dict) -> bool:
        media = Path(data.get("media_path", ""))
        audio = ctx.job_dir / "audio16k.wav"
        if not (media.exists() and audio.exists()):
            return False
        if data.get("source_hash"):
            try:
                return _sample_hash(media) == data["source_hash"] or media.parent == ctx.job_dir
            except OSError:
                return False
        return True

    def run(self, ctx: StageContext) -> dict:
        job = ctx.job

        def prog(fraction: float, message: str) -> None:
            ctx.emit(fraction, message)

        # Probing the file needs ffmpeg/ffprobe, and a machine that has never
        # had ffmpeg (most Macs) only got one at render time — after ingest,
        # transcription and scoring had already failed on it. Fetch the
        # static build now; a no-op when a caption-capable one already exists.
        ffmpeg_bin.ensure_capable(progress=prog)
        if not ffmpeg_bin.available():
            raise StageError(
                "publikclip needs ffmpeg and could not find or download one. "
                "Check your internet connection and try again."
            )

        heatmap = None
        title = None
        if job.source_type == "url":
            media_path = ctx.job_dir / "media.mp4"
            try:
                meta = ytdlp.fetch_meta(job.source, prog)
                # The session has its name before the download, which can stop.
                jobs_queue.set_job_status(job.id, "running", title=meta.title)
                if not media_path.exists():
                    ytdlp.download(job.source, media_path, prog)
            except ytdlp.YtDlpError as err:
                raise StageError(str(err)) from err
            heatmap = meta.heatmap
            title = meta.title
        else:
            media_path = Path(job.source).expanduser().resolve()
            if not media_path.exists():
                raise StageError(f"File not found: {media_path}")
            title = media_path.stem

        prog(0.96, "Probing media…")
        try:
            info = normalize.probe(media_path)
        except normalize.FfmpegError as err:
            raise _unreadable(job, media_path, err) from err
        if not info.has_audio:
            raise StageError(
                "This video has no audio track. publikclip needs speech to find moments."
            )

        if info.vfr:
            cfr_path = ctx.job_dir / "media_cfr.mp4"
            try:
                if not cfr_path.exists():
                    normalize.normalize_to_cfr(media_path, cfr_path, info.fps, prog)
                media_path = cfr_path
                info = normalize.probe(media_path)
            except normalize.FfmpegError as err:
                raise StageError(str(err)) from err

        prog(0.98, "Extracting analysis audio…")
        audio_path = ctx.job_dir / "audio16k.wav"
        try:
            if not audio_path.exists():
                normalize.extract_analysis_audio(media_path, audio_path)
        except normalize.FfmpegError as err:
            raise StageError(str(err)) from err

        jobs_queue.set_job_status(job.id, "running", title=title)

        source_hash = None
        if job.source_type == "file":
            source_hash = _sample_hash(media_path)

        return {
            "media_path": str(media_path),
            "audio_path": str(audio_path),
            "title": title,
            "probe": info.to_json(),
            "heatmap": heatmap,
            "source_hash": source_hash,
        }
