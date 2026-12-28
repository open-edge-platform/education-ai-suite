# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Correct a finished session's transcript files in place.

ASR writes the same segments to several files in different line formats. The
timestamped transcript is parsed into segments, corrected, and every file is
rewritten line by line, matching a line to its segment by the ``[start-end]``
prefix (when the format has one) and by ending with the segment's text.

The files as ASR wrote them are kept in ``asr_correction_original/`` the first
time, and every run starts from them, so running correction again replaces the
earlier result instead of correcting corrected text.
"""
import hashlib
import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from components.asr_postprocess.corrector import CorrectionResult, TranscriptCorrector
from utils.session_paths import SessionPaths

logger = logging.getLogger(__name__)

_TS_LINE = re.compile(r"^\[(\d+)-(\d+)\] (.+?): (.*)$")


@dataclass
class TranscriptSegment:
    start: int
    end: int
    speaker: str
    text: str


def transcript_files(session_id: str) -> List[Path]:
    """The ASR outputs a correction rewrites, the timestamped one first."""
    return [
        SessionPaths.timestamped_transcript_path(session_id),
        SessionPaths.transcript_path(session_id),
        SessionPaths.teacher_transcript_path(session_id),
        SessionPaths.segmentation_transcript_path(session_id),
    ]


def parse_timestamped_transcript(content: str) -> List[TranscriptSegment]:
    segments = []
    for line in content.splitlines():
        m = _TS_LINE.match(line)
        if m and m[4].strip():
            segments.append(TranscriptSegment(int(m[1]), int(m[2]), m[3], m[4]))
    return segments


def _matches(line: str, seg: TranscriptSegment) -> bool:
    if not line.endswith(seg.text):
        return False
    if line.startswith("["):
        return line.startswith(f"[{seg.start}-{seg.end}] ")
    return True


def rewrite_lines(content: str, segments: Sequence[TranscriptSegment], texts: Sequence[str]) -> str:
    """``content`` with each segment's text replaced by ``texts[i]``.

    Every file lists (a subset of) the segments in transcript order, so the
    search for a line's segment resumes after the previous match.
    """
    lines = content.split("\n")
    nxt = 0
    for n, line in enumerate(lines):
        for k in range(nxt, len(segments)):
            if _matches(line, segments[k]):
                if texts[k] != segments[k].text:
                    lines[n] = line[: len(line) - len(segments[k].text)] + texts[k]
                nxt = k + 1
                break
    return "\n".join(lines)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path: Path) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _load_originals(session_id: str, previous_output_sha: Optional[str]) -> dict:
    """{live path: original text}. The backup is refreshed when the live
    transcript is neither the backup nor the previous correction's output,
    i.e. ASR has written a new transcript since."""
    files = transcript_files(session_id)
    backup_dir = SessionPaths.asr_correction_original_dir(session_id)
    live_ts = _read(files[0])
    backup_ts = backup_dir / files[0].name
    stale = (
        not backup_ts.exists()
        or (_read(backup_ts) != live_ts and _sha256(live_ts) != previous_output_sha)
    )
    if stale:
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        backup_dir.mkdir(parents=True)
        for path in files:
            if path.exists():
                shutil.copy2(path, backup_dir / path.name)
    return {
        path: _read(backup_dir / path.name)
        for path in files
        if (backup_dir / path.name).exists()
    }


def _previous_output_sha(session_id: str) -> Optional[str]:
    path = SessionPaths.asr_corrections_path(session_id)
    try:
        return json.loads(_read(path)).get("output_sha256")
    except (FileNotFoundError, ValueError, AttributeError):
        return None


def correct_session(
    session_id: str,
    generate: Callable[[str], str],
    language: Optional[str],
    batch_size: int = 40,
) -> CorrectionResult:
    """Correct ``session_id``'s transcript files; raises FileNotFoundError when
    the session has no timestamped transcript."""
    ts_path = SessionPaths.timestamped_transcript_path(session_id)
    if not ts_path.exists():
        raise FileNotFoundError(f"no transcript for session {session_id}")

    originals = _load_originals(session_id, _previous_output_sha(session_id))
    segments = parse_timestamped_transcript(originals[ts_path])

    corrector = TranscriptCorrector(generate, language=language, batch_size=batch_size)
    result = corrector.correct([{"start": s.start, "end": s.end, "text": s.text} for s in segments])

    output_ts = originals[ts_path]
    for path, original in originals.items():
        corrected = rewrite_lines(original, segments, result.texts)
        _write(path, corrected)
        if path == ts_path:
            output_ts = corrected

    report = result.to_dict()
    report["segments"] = len(segments)
    report["output_sha256"] = _sha256(output_ts)
    _write(SessionPaths.asr_corrections_path(session_id),
           json.dumps(report, ensure_ascii=False, indent=2))
    logger.info(f"Transcript correction for {session_id}: {len(result.applied)} applied, "
                f"{len(result.rejected)} rejected, {result.failed_batches}/{result.batches} "
                f"batches failed, {result.elapsed_sec:.1f}s")
    return result


def result_status(result: CorrectionResult) -> str:
    if result.batches and result.failed_batches == result.batches:
        return "failed"
    return "partial" if result.failed_batches else "done"


def _record_metrics(session_id: str, status: str, result: Optional[CorrectionResult]) -> None:
    from utils.storage_manager import StorageManager

    StorageManager.update_csv(
        path=str(SessionPaths.metrics_path(session_id)),
        new_data={
            "performance.asr_correction_status": status,
            "performance.asr_correction_time": round(result.elapsed_sec, 4) if result else 0,
            "performance.asr_correction_edits": len(result.applied) if result else 0,
            "performance.asr_correction_rejected": len(result.rejected) if result else 0,
        },
    )


def run_session_correction(session_id: str) -> CorrectionResult:
    """correct_session() with the configured LLM and settings."""
    from model_manager import ModelManager
    from utils.config_loader import config
    from utils.processing_stats import stage_scope

    settings = getattr(config, "asr_correction", None)
    text_gen = ModelManager.instance().text_gen()

    def generate(prompt: str) -> str:
        reply = text_gen.generate(prompt, stream=False, temperature=0.0, enable_thinking=False)
        return reply if isinstance(reply, str) else "".join(reply)

    with stage_scope(session_id, "correct"):
        result = correct_session(
            session_id,
            generate,
            language=getattr(config.app, "language", "en"),
            batch_size=int(getattr(settings, "batch_size", 40) or 40),
        )
    _record_metrics(session_id, result_status(result), result)
    return result


def run_session_correction_isolated(session_id: str, stage) -> Optional[CorrectionResult]:
    """run_session_correction() for a pipeline: any failure is logged and
    reported on ``stage`` (a StageHandle), never raised, so the stages after it
    go on with the transcript as ASR wrote it."""
    try:
        result = run_session_correction(session_id)
    except Exception as exc:
        logger.exception(f"Transcript correction failed for {session_id}; continuing with the ASR transcript")
        stage.fail(exc)
        try:
            _record_metrics(session_id, "failed", None)
        except Exception:
            logger.warning(f"Cannot record correction metrics for {session_id}", exc_info=True)
        return None
    if result_status(result) == "failed":
        stage.fail(RuntimeError("every correction batch failed"))
    return result
