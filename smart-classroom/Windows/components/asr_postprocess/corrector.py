# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""LLM post-correction of ASR transcripts.

The LLM only proposes edits ({id, wrong, right}); every edit is then checked by
deterministic rules before it touches the transcript, so a bad generation can at
worst be ignored, never rewrite a segment. Segment count, order, speakers and
timestamps are never changed.
"""
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from utils.prompt_loader import load_prompt

logger = logging.getLogger(__name__)

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)
_CJK_RE = re.compile(r"[一-鿿]")
_WORD_RE = re.compile(r"[A-Za-z]+")

# (max chars of the replaced fragment, max length change) per language.
_EDIT_LIMITS = {"zh": (12, 4), "en": (40, 15)}
_NO_CONTEXT = {"zh": "(无)", "en": "(none)"}
_MIN_SUPPORT_CHARS = 2


def _language(lang: Optional[str]) -> str:
    code = (lang or "en").lower().split("-")[0]
    return code if code in _EDIT_LIMITS else "en"


def _strip_punct(text: str) -> str:
    return "".join(
        c for c in text
        if not c.isspace() and not unicodedata.category(c).startswith("P")
    ).casefold()


def _is_subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(c in it for c in short)


def _informative(line: str, lang: str) -> bool:
    if lang == "zh":
        return len(_CJK_RE.findall(line)) >= 5
    return len(_WORD_RE.findall(line)) >= 3


def load_board_ocr_records(path) -> list:
    """Board OCR records with a video-time span; a missing or partly written file
    yields what can be read."""
    records = []
    try:
        with open(Path(path), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and isinstance(rec.get("start"), (int, float)) and rec.get("text"):
                    records.append(rec)
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning(f"Cannot read board OCR records from {path}: {exc}")
        return []
    return records


def ocr_reference(records: Sequence[dict], start: float, end: float, lang: str, max_chars: int) -> str:
    """Distinct informative OCR lines on screen between ``start`` and ``end``
    (video seconds), longest version kept when one line contains another."""
    lines: List[str] = []
    for rec in records:
        rec_start = rec["start"]
        rec_end = rec.get("end")
        if rec_end is None:
            rec_end = rec_start
        if rec_end < start or rec_start > end:
            continue
        for raw in str(rec["text"]).split("\n"):
            line = raw.strip()
            if not _informative(line, lang) or any(line in kept for kept in lines):
                continue
            lines = [kept for kept in lines if kept not in line]
            lines.append(line)
    out, total = [], 0
    for line in lines:
        if total + len(line) > max_chars:
            break
        out.append(line)
        total += len(line)
    return "\n".join(out)


def parse_edits(output: str) -> Optional[list]:
    """The JSON edit list in an LLM reply, or None when there is none."""
    text = _THINK_RE.sub("", output or "")
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    return [e for e in data if isinstance(e, dict)]


def check_edit(text: str, wrong: str, right: str, reference: str, lang: str):
    """(reason, ocr_supported); reason is None when the edit may be applied."""
    if not wrong or wrong == right:
        return "no-op", False
    if wrong not in text:
        return "not-in-text", False
    stripped_wrong, stripped_right = _strip_punct(wrong), _strip_punct(right)
    if stripped_wrong == stripped_right:
        return "punctuation-only", False
    max_len, max_delta = _EDIT_LIMITS[lang]
    if len(wrong) > max_len or abs(len(right) - len(wrong)) > max_delta:
        return "too-large", False
    supported = (
        bool(reference)
        and len(stripped_right) >= _MIN_SUPPORT_CHARS
        and right in reference
    )
    if _is_subsequence(stripped_right, stripped_wrong) and not supported:
        return "deletion", False
    if _is_subsequence(stripped_wrong, stripped_right) and not supported:
        return "insertion", False
    return None, supported


@dataclass
class CorrectionResult:
    texts: List[str]
    applied: List[dict] = field(default_factory=list)
    rejected: List[dict] = field(default_factory=list)
    batches: int = 0
    failed_batches: int = 0
    elapsed_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "batches": self.batches,
            "failed_batches": self.failed_batches,
            "elapsed_sec": round(self.elapsed_sec, 3),
            "applied": self.applied,
            "rejected": self.rejected,
        }


class TranscriptCorrector:
    """Proposes and applies ASR typo fixes batch by batch.

    ``generate`` takes a prompt string and returns the model's reply as a string.
    """

    def __init__(
        self,
        generate: Callable[[str], str],
        language: Optional[str] = "en",
        batch_size: int = 40,
        context_lines: int = 5,
        reference_before_sec: float = 30.0,
        reference_after_sec: float = 15.0,
        max_reference_chars: int = 1200,
    ):
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self.generate = generate
        self.lang = _language(language)
        self.batch_size = batch_size
        self.context_lines = max(0, context_lines)
        self.reference_before_sec = reference_before_sec
        self.reference_after_sec = reference_after_sec
        self.max_reference_chars = max_reference_chars

    def _prompt(self, texts: List[str], idx: range, reference: str) -> str:
        context_ids = range(max(0, idx.start - self.context_lines), idx.start)
        context = "\n".join(f"{i}|{texts[i]}" for i in context_ids) or _NO_CONTEXT[self.lang]
        reference_block = ""
        if reference:
            reference_block = load_prompt("asr_postprocess", self.lang, "reference").format(
                reference=reference) + "\n\n"
        return load_prompt("asr_postprocess", self.lang, "correct").format(
            reference=reference_block,
            context=context,
            lines="\n".join(f"{i}|{texts[i]}" for i in idx),
        )

    def correct(self, segments: Sequence[dict], ocr_records: Sequence[dict] = ()) -> CorrectionResult:
        started = time.perf_counter()
        texts = [str(s.get("text", "")) for s in segments]
        result = CorrectionResult(texts=texts)
        for b0 in range(0, len(segments), self.batch_size):
            idx = range(b0, min(b0 + self.batch_size, len(segments)))
            result.batches += 1
            reference = ""
            if ocr_records:
                reference = ocr_reference(
                    ocr_records,
                    float(segments[idx[0]].get("start", 0.0)) - self.reference_before_sec,
                    float(segments[idx[-1]].get("end", 0.0)) + self.reference_after_sec,
                    self.lang,
                    self.max_reference_chars,
                )
            try:
                reply = self.generate(self._prompt(texts, idx, reference))
            except Exception as exc:  # noqa: BLE001 - a failed batch keeps its original text
                result.failed_batches += 1
                logger.warning(f"ASR post-correction batch {b0}-{idx[-1]} failed: {exc}")
                continue
            edits = parse_edits(reply)
            if edits is None:
                result.failed_batches += 1
                logger.warning(f"ASR post-correction batch {b0}-{idx[-1]}: no edit list in reply")
                continue
            for edit in edits:
                self._apply(edit, idx, texts, reference, segments, result)
        result.elapsed_sec = time.perf_counter() - started
        return result

    def _apply(self, edit, idx, texts, reference, segments, result) -> None:
        try:
            i = int(edit["id"])
            wrong, right = str(edit["wrong"]), str(edit["right"])
        except (KeyError, TypeError, ValueError):
            result.rejected.append({"edit": edit, "reason": "malformed"})
            return
        if i not in idx:
            result.rejected.append({"id": i, "wrong": wrong, "right": right, "reason": "out-of-batch"})
            return
        reason, supported = check_edit(texts[i], wrong, right, reference, self.lang)
        record = {"id": i, "start": segments[i].get("start"), "wrong": wrong, "right": right}
        if reason:
            result.rejected.append({**record, "reason": reason})
            return
        record["before"] = texts[i]
        texts[i] = texts[i].replace(wrong, right, 1)
        record["after"] = texts[i]
        record["ocr_supported"] = supported
        result.applied.append(record)
