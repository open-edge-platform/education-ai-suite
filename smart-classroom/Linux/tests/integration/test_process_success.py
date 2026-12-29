import json
import re
from unittest.mock import MagicMock, patch

from tests.integration.conftest import wait_for_state

_SESSION_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")


def _create(client, stages, **extra):
    body = {"stages": stages, **extra}
    resp = client.post("/api/v1/sessions/process", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json(), client


def _await_status(client, session_id):
    state = wait_for_state(client, session_id, timeout=5.0)
    resp = client.get(f"/api/v1/sessions/{session_id}/status")
    return state, resp.json()


# A single transcribe stage completes and all other stages stay skipped.
def test_transcribe_only(client, tmp_path):
    audio = tmp_path / "lecture.wav"
    audio.write_bytes(b"RIFF")
    data, client = _create(client, ["transcribe"], audio_path=str(audio))
    state, status = _await_status(client, data["session_id"])
    assert state == "completed"
    assert status["stages"]["transcribe"] == "done"
    for stage, val in status["stages"].items():
        if stage != "transcribe":
            assert val == "skipped", f"{stage} should be skipped, got {val}"


# Multiple audio stages run serially, each reaching done.
def test_multiple_stages_serial(client, tmp_path):
    audio = tmp_path / "lecture.wav"
    audio.write_bytes(b"RIFF")
    data, client = _create(client, ["transcribe", "summarize", "mindmap"],
                           audio_path=str(audio))
    state, status = _await_status(client, data["session_id"])
    assert state == "completed"
    assert status["stages"]["transcribe"] == "done"
    assert status["stages"]["summarize"] == "done"
    assert status["stages"]["mindmap"] == "done"


# All five stages in one session all complete.
def test_all_stages(client, tmp_path):
    audio = tmp_path / "lecture.wav"
    audio.write_bytes(b"RIFF")
    data, client = _create(
        client,
        ["transcribe", "summarize", "mindmap", "segmentation", "report"],
        audio_path=str(audio),
    )
    state, status = _await_status(client, data["session_id"])
    assert state == "completed"
    for stage in ("transcribe", "summarize", "mindmap", "segmentation", "report"):
        assert status["stages"][stage] == "done", f"{stage} should be done"


# Response body carries a well-formed session_id, absolute output dir and start time.
def test_response_shape(client, tmp_path):
    audio = tmp_path / "lecture.wav"
    audio.write_bytes(b"RIFF")
    data, client = _create(client, ["transcribe"], audio_path=str(audio))
    assert _SESSION_ID_RE.match(data["session_id"])
    assert data["output_dir"] and __import__("os").path.isabs(data["output_dir"])
    assert data["started_at"]
    wait_for_state(client, data["session_id"], timeout=5.0)


# The correct stage rewrites the transcript between ASR and the summary.
def test_correction_runs_between_transcribe_and_summarize(client, tmp_path, _mock_orchestrator):
    from utils.session_paths import SessionPaths

    pipeline = _mock_orchestrator["pipeline"]
    order = []
    sessions = []

    def make_pipeline(session_id):
        sessions.append(session_id)
        return pipeline

    def transcribe(*args, **kwargs):
        order.append("transcribe")
        sid = sessions[-1]
        SessionPaths.raw_dir(sid).mkdir(parents=True, exist_ok=True)
        SessionPaths.timestamped_transcript_path(sid).write_text("[0-2] 教师: 我们要努隶学习\n", encoding="utf-8")
        SessionPaths.transcript_path(sid).write_text("教师: 我们要努隶学习\n", encoding="utf-8")
        return iter([])

    def summarize(*args, **kwargs):
        order.append("summarize")
        return iter([])

    def generate(*args, **kwargs):
        order.append("correct")
        return json.dumps([{"id": 0, "wrong": "努隶", "right": "努力"}], ensure_ascii=False)

    pipeline.run_transcription.side_effect = transcribe
    pipeline.run_summarizer.side_effect = summarize
    manager = MagicMock()
    manager.text_gen.return_value.generate.side_effect = generate

    audio = tmp_path / "lecture.wav"
    audio.write_bytes(b"RIFF")
    with patch("utils.orchestrator.Pipeline", side_effect=make_pipeline), \
         patch("model_manager.ModelManager.instance", return_value=manager):
        data, client = _create(client, ["transcribe", "correct", "summarize"], audio_path=str(audio))
        sid = data["session_id"]
        state, status = _await_status(client, sid)

    assert state == "completed"
    assert status["stages"]["correct"] == "done"
    assert status["stages"]["summarize"] == "done"
    assert order == ["transcribe", "correct", "summarize"]
    assert SessionPaths.transcript_path(sid).read_text(encoding="utf-8") == "教师: 我们要努力学习\n"
    assert SessionPaths.asr_corrections_path(sid).exists()
    assert (SessionPaths.asr_correction_original_dir(sid) / "transcription.txt").exists()


# A failing transcript correction is recorded on its stage only; the summary
# still runs on the transcript as ASR wrote it.
def test_correction_failure_does_not_stop_the_chain(client, tmp_path, _mock_orchestrator):
    audio = tmp_path / "lecture.wav"
    audio.write_bytes(b"RIFF")
    with patch("components.asr_postprocess.session_correction.run_session_correction",
               side_effect=RuntimeError("CL_OUT_OF_RESOURCES")):
        data, client = _create(client, ["transcribe", "correct", "summarize"], audio_path=str(audio))
        state, status = _await_status(client, data["session_id"])
    assert status["stages"]["correct"] == "failed"
    assert status["stages"]["summarize"] == "done"
    assert _mock_orchestrator["pipeline"].run_summarizer.called
    assert state == "completed"
