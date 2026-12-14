# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from components.asr_postprocess import session_correction as sc
from components.asr_postprocess.corrector import CorrectionResult
from model_manager.features import asr_correction_feature
from utils.session_paths import SessionPaths

SID = "20261214-101500-1a2b"

TS = (
    "[0-2] 教师: 我们要努隶学习\n"
    "[2-4] 学生_01: 好，\n"
    "[4-6] 教师: 好，\n"
    "[6-8] 教师: 束手鼠脚\n"
)
PLAIN = "教师: 我们要努隶学习\n学生_01: 好，\n教师: 好，\n教师: 束手鼠脚\n"
TEACHER = "[0-2] 我们要努隶学习\n[4-6] 好，\n[6-8] 束手鼠脚\n"
SEGMENTATION = "[0-2] 我们要努隶学习\n[2-4] 好，\n[4-6] 好，\n[6-8] 束手鼠脚\n"


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(SessionPaths, "base_dir", staticmethod(lambda: tmp_path))
    raw = SessionPaths.raw_dir(SID)
    raw.mkdir(parents=True)
    SessionPaths.timestamped_transcript_path(SID).write_text(TS, encoding="utf-8")
    SessionPaths.transcript_path(SID).write_text(PLAIN, encoding="utf-8")
    SessionPaths.teacher_transcript_path(SID).write_text(TEACHER, encoding="utf-8")
    SessionPaths.segmentation_transcript_path(SID).write_text(SEGMENTATION, encoding="utf-8")
    return raw


def _llm(*edits, log=None):
    reply = json.dumps([{"id": i, "wrong": w, "right": r} for i, w, r in edits], ensure_ascii=False)

    def generate(prompt):
        if log is not None:
            log.append(prompt)
        return reply

    return generate


def _read(path):
    return path.read_text(encoding="utf-8")


def test_parse_timestamped_transcript_skips_malformed_and_empty_lines():
    segs = sc.parse_timestamped_transcript("[0-2] 教师: 你好\nnoise\n[2-3] 教师: \n[3-5] 学生_01: a: b\n")
    assert [(s.start, s.end, s.speaker, s.text) for s in segs] == [
        (0, 2, "教师", "你好"),
        (3, 5, "学生_01", "a: b"),
    ]


def test_rewrite_lines_handles_every_transcript_format():
    segs = sc.parse_timestamped_transcript(TS)
    texts = ["我们要努力学习", "好，", "好，", "束手束脚"]
    assert sc.rewrite_lines(TS, segs, texts) == TS.replace("努隶", "努力").replace("鼠脚", "束脚")
    assert sc.rewrite_lines(PLAIN, segs, texts) == PLAIN.replace("努隶", "努力").replace("鼠脚", "束脚")
    assert sc.rewrite_lines(TEACHER, segs, texts) == TEACHER.replace("努隶", "努力").replace("鼠脚", "束脚")


def test_rewrite_lines_uses_timestamps_to_tell_equal_texts_apart():
    segs = sc.parse_timestamped_transcript(TS)
    texts = ["我们要努隶学习", "好，", "好的，", "束手鼠脚"]
    assert sc.rewrite_lines(TEACHER, segs, texts) == TEACHER.replace("[4-6] 好，", "[4-6] 好的，")
    assert sc.rewrite_lines(SEGMENTATION, segs, texts) == SEGMENTATION.replace("[4-6] 好，", "[4-6] 好的，")


def test_rewrite_lines_leaves_unmatched_lines_alone():
    segs = sc.parse_timestamped_transcript(TS)
    content = "header line\n" + TS
    assert sc.rewrite_lines(content, segs, [s.text for s in segs]) == content


def test_correct_session_rewrites_all_files_consistently(session):
    result = sc.correct_session(SID, _llm((0, "努隶", "努力"), (3, "鼠脚", "束脚")), "zh")
    assert len(result.applied) == 2
    for path, original in (
        (SessionPaths.timestamped_transcript_path(SID), TS),
        (SessionPaths.transcript_path(SID), PLAIN),
        (SessionPaths.teacher_transcript_path(SID), TEACHER),
        (SessionPaths.segmentation_transcript_path(SID), SEGMENTATION),
    ):
        assert _read(path) == original.replace("努隶", "努力").replace("鼠脚", "束脚")
    backup = SessionPaths.asr_correction_original_dir(SID)
    assert _read(backup / "transcription_ts.txt") == TS
    report = json.loads(_read(SessionPaths.asr_corrections_path(SID)))
    assert report["segments"] == 4 and len(report["applied"]) == 2
    assert report["output_sha256"] == sc._sha256(_read(SessionPaths.timestamped_transcript_path(SID)))


def test_rerun_starts_from_the_original_transcript(session):
    sc.correct_session(SID, _llm((0, "努隶", "努力")), "zh")
    prompts = []
    result = sc.correct_session(SID, _llm((3, "鼠脚", "束脚"), log=prompts), "zh")
    assert "努隶" in prompts[0]
    assert [e["id"] for e in result.applied] == [3]
    assert _read(SessionPaths.timestamped_transcript_path(SID)) == TS.replace("鼠脚", "束脚")


def test_new_asr_output_replaces_the_backup(session):
    sc.correct_session(SID, _llm((0, "努隶", "努力")), "zh")
    new_ts = "[0-3] 教师: 全新的转录内容\n"
    SessionPaths.timestamped_transcript_path(SID).write_text(new_ts, encoding="utf-8")
    prompts = []
    sc.correct_session(SID, _llm(log=prompts), "zh")
    assert "全新的转录内容" in prompts[0]
    assert _read(SessionPaths.asr_correction_original_dir(SID) / "transcription_ts.txt") == new_ts


def test_missing_optional_files_are_skipped(session):
    SessionPaths.teacher_transcript_path(SID).unlink()
    sc.correct_session(SID, _llm((0, "努隶", "努力")), "zh")
    assert not SessionPaths.teacher_transcript_path(SID).exists()
    assert "努力" in _read(SessionPaths.transcript_path(SID))


def test_missing_transcript_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(SessionPaths, "base_dir", staticmethod(lambda: tmp_path))
    with pytest.raises(FileNotFoundError):
        sc.correct_session(SID, _llm(), "zh")


def test_prompt_never_carries_board_ocr(session):
    ocr = SessionPaths.board_ocr_dir(SID)
    ocr.mkdir()
    (ocr / "board_ocr.txt").write_text(
        json.dumps({"frame": 1, "start": 0.0, "end": 9.0, "text": "我们要努力学习新的知识"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    prompts = []
    sc.correct_session(SID, _llm(log=prompts), "zh")
    assert "我们要努力学习新的知识" not in prompts[0]
    assert "ocr_frames" not in json.loads(_read(SessionPaths.asr_corrections_path(SID)))


class _Stage:
    def __init__(self):
        self.errors = []

    def fail(self, exc):
        self.errors.append(exc)


def test_isolated_run_swallows_errors_and_marks_the_stage_failed(monkeypatch):
    metrics = []

    def broken(sid):
        raise RuntimeError("CL_OUT_OF_RESOURCES")

    monkeypatch.setattr(sc, "run_session_correction", broken)
    monkeypatch.setattr(sc, "_record_metrics", lambda sid, status, result: metrics.append(status))
    stage = _Stage()
    assert sc.run_session_correction_isolated(SID, stage) is None
    assert [str(e) for e in stage.errors] == ["CL_OUT_OF_RESOURCES"]
    assert metrics == ["failed"]


def test_isolated_run_survives_a_metrics_failure_too(monkeypatch):
    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(sc, "run_session_correction", broken)
    monkeypatch.setattr(sc, "_record_metrics", broken)
    stage = _Stage()
    assert sc.run_session_correction_isolated(SID, stage) is None
    assert len(stage.errors) == 1


def test_isolated_run_marks_total_batch_failure_as_failed(monkeypatch):
    result = CorrectionResult(texts=[], batches=2, failed_batches=2)
    monkeypatch.setattr(sc, "run_session_correction", lambda sid: result)
    stage = _Stage()
    assert sc.run_session_correction_isolated(SID, stage) is result
    assert len(stage.errors) == 1


@pytest.mark.parametrize("failed", [0, 1])
def test_isolated_run_leaves_a_usable_result_done(monkeypatch, failed):
    result = CorrectionResult(texts=[], batches=2, failed_batches=failed)
    monkeypatch.setattr(sc, "run_session_correction", lambda sid: result)
    stage = _Stage()
    assert sc.run_session_correction_isolated(SID, stage) is result
    assert stage.errors == []


@pytest.mark.parametrize("batches,failed,status", [(0, 0, "done"), (3, 0, "done"), (3, 1, "partial"), (3, 3, "failed")])
def test_result_status(batches, failed, status):
    assert sc.result_status(CorrectionResult(texts=[], batches=batches, failed_batches=failed)) == status


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(asr_correction_feature.router)
    return TestClient(app)


def test_endpoint_returns_applied_edits(client, monkeypatch):
    result = CorrectionResult(texts=["x"], batches=1, applied=[
        {"id": 0, "start": 0, "wrong": "努隶", "right": "努力", "before": "努隶", "after": "努力"},
    ], rejected=[{"reason": "no-op"}])
    monkeypatch.setattr(asr_correction_feature, "run_session_correction", lambda sid: result)
    r = client.post("/correct-transcript", json={"session_id": SID})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "done" and body["rejected"] == 1
    assert body["applied"] == [{"id": 0, "start": 0, "wrong": "努隶", "right": "努力"}]


def test_endpoint_404_without_transcript(client, monkeypatch):
    def missing(sid):
        raise FileNotFoundError("no transcript")

    monkeypatch.setattr(asr_correction_feature, "run_session_correction", missing)
    assert client.post("/correct-transcript", json={"session_id": SID}).status_code == 404


def test_endpoint_rejects_unsafe_session_id(client):
    assert client.post("/correct-transcript", json={"session_id": "../etc"}).status_code == 400


def test_endpoint_reports_total_failure_in_status(client, monkeypatch):
    result = CorrectionResult(texts=["x"], batches=2, failed_batches=2)
    monkeypatch.setattr(asr_correction_feature, "run_session_correction", lambda sid: result)
    r = client.post("/correct-transcript", json={"session_id": SID})
    assert r.status_code == 200 and r.json()["status"] == "failed"
