# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import logging
from typing import Dict, List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from components.asr_postprocess.session_correction import result_status, run_session_correction
from utils.pipeline_catalog import FEATURE_STAGE
from utils.session_manager import is_path_safe_session_id
from utils.stage_tracker import stage_tracker

logger = logging.getLogger(__name__)

router = APIRouter()


class TranscriptCorrectionRequest(BaseModel):
    session_id: str


@router.post("/correct-transcript")
def correct_transcript(request: TranscriptCorrectionRequest):
    if not is_path_safe_session_id(request.session_id):
        raise HTTPException(status_code=400, detail=f"Invalid session id: {request.session_id}")
    try:
        with stage_tracker(request.session_id, FEATURE_STAGE["asr_correction"]) as stage:
            result = run_session_correction(request.session_id)
            status = result_status(result)
            if status == "failed":
                stage.fail(RuntimeError("every correction batch failed"))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        logger.exception(f"Transcript correction failed for {request.session_id}")
        raise HTTPException(status_code=500, detail=f"Transcript correction failed: {exc}")
    return {
        "session_id": request.session_id,
        "status": status,
        "batches": result.batches,
        "failed_batches": result.failed_batches,
        "elapsed_sec": round(result.elapsed_sec, 3),
        "applied": [
            {key: edit[key] for key in ("id", "start", "wrong", "right", "ocr_supported")}
            for edit in result.applied
        ],
        "rejected": len(result.rejected),
    }


class AsrCorrectionFeature:
    id: str = "asr_correction"
    requires: List[str] = ["text_gen"]
    # label / depends_on / stage: utils/pipeline_catalog.py
    router: APIRouter = router

    def build(self) -> None:
        logger.info("AsrCorrectionFeature built.")

    def teardown(self) -> None:
        logger.info("AsrCorrectionFeature torn down.")

    def ui_descriptor(self) -> Dict:
        return {
            "id": self.id,
            "endpoints": {
                "correct_transcript": "/correct-transcript",
            },
        }
