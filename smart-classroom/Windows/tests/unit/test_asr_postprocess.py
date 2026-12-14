# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import json

import pytest

from components.asr_postprocess.corrector import (
    TranscriptCorrector,
    check_edit,
    load_board_ocr_records,
    ocr_reference,
    parse_edits,
)


def _segments(*texts, step=2.0):
    return [{"speaker": "教师", "text": t, "start": i * step, "end": i * step + step}
            for i, t in enumerate(texts)]


def _reply(*edits):
    return json.dumps([{"id": i, "wrong": w, "right": r} for i, w, r in edits], ensure_ascii=False)


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_parse_edits_reads_json_array():
    assert parse_edits('[{"id": 1, "wrong": "a", "right": "b"}]') == [{"id": 1, "wrong": "a", "right": "b"}]


def test_parse_edits_ignores_think_block_and_surrounding_text():
    out = '<think>maybe [1]</think>结果如下：\n[{"id": 0, "wrong": "x", "right": "y"}]\n完毕'
    assert parse_edits(out) == [{"id": 0, "wrong": "x", "right": "y"}]


def test_parse_edits_empty_array_is_not_a_failure():
    assert parse_edits("[]") == []


@pytest.mark.parametrize("out", ["", "no edits", "[not json", '{"id": 1}'])
def test_parse_edits_returns_none_without_a_list(out):
    assert parse_edits(out) is None


def test_parse_edits_drops_non_object_items():
    assert parse_edits('[1, "a", {"id": 2, "wrong": "c", "right": "d"}]') == [{"id": 2, "wrong": "c", "right": "d"}]


def test_check_edit_accepts_homophone_fix():
    assert check_edit("我们要努隶学习", "努隶", "努力", "", "zh") == (None, False)


@pytest.mark.parametrize("text,wrong,right,reason", [
    ("好好学习", "好好", "好好", "no-op"),
    ("好好学习", "", "x", "no-op"),
    ("好好学习", "天天", "每天", "not-in-text"),
    ("写了什么开灯", "写了什么开灯", "写了什么，开灯", "punctuation-only"),
    ("我们今天就到这里了", "我们今天就到这里了啊啊", "x", "not-in-text"),
    ("尤其是什么考场的作文", "尤其是什么考场的作文", "尤其是考场的作文", "deletion"),
    ("有没有哇", "有没有哇", "有没有", "deletion"),
    ("示意我", "示意我", "示意我关", "insertion"),
    ("一二三四五六七八九十一二三", "一二三四五六七八九十一二三", "甲", "too-large"),
    ("改受", "改受", "改得非常好非常好", "too-large"),
])
def test_check_edit_rejects(text, wrong, right, reason):
    assert check_edit(text, wrong, right, "", "zh")[0] == reason


def test_check_edit_allows_insertion_backed_by_reference():
    reason, supported = check_edit("仔细品母亲的那句好好活", "好好活", "好好儿活", "母亲的那句“好好儿活”", "zh")
    assert reason is None and supported


def test_check_edit_single_char_in_reference_is_not_support():
    reason, supported = check_edit("他的翅膀", "他", "它", "它飞走了", "zh")
    assert reason is None and not supported


def test_check_edit_english_case_only_change_is_rejected():
    assert check_edit("we study Light", "Light", "light", "", "en")[0] == "punctuation-only"


def test_check_edit_english_limits_allow_longer_fragments():
    assert check_edit("the class reprehensive said", "reprehensive", "representative", "", "en") == (None, False)


def test_ocr_reference_selects_time_window_and_dedups():
    records = [
        {"start": 0.0, "end": 3.0, "text": "史铁生的秋天的怀念\n12"},
        {"start": 3.0, "end": 6.0, "text": "A老师给我们上了史铁生的秋天的怀念"},
        {"start": 100.0, "end": 103.0, "text": "这是另一页完全不同的内容"},
    ]
    ref = ocr_reference(records, -1.0, 10.0, "zh", 1000)
    assert ref == "A老师给我们上了史铁生的秋天的怀念"


def test_ocr_reference_open_ended_record_uses_its_start():
    records = [{"start": 50.0, "end": None, "text": "仍然显示在屏幕上的文字"}]
    assert ocr_reference(records, 40.0, 60.0, "zh", 1000) == "仍然显示在屏幕上的文字"
    assert ocr_reference(records, 0.0, 10.0, "zh", 1000) == ""


def test_ocr_reference_respects_char_budget():
    records = [{"start": 0.0, "end": 3.0, "text": "第一行有足够多的汉字\n第二行也有足够多的汉字"}]
    assert ocr_reference(records, 0.0, 3.0, "zh", 12) == "第一行有足够多的汉字"


def test_ocr_reference_english_needs_three_words():
    records = [{"start": 0.0, "end": 3.0, "text": "Page 12\nThe water cycle has four stages"}]
    assert ocr_reference(records, 0.0, 3.0, "en", 1000) == "The water cycle has four stages"


def test_load_board_ocr_records_skips_bad_lines(tmp_path):
    path = tmp_path / "board_ocr.txt"
    path.write_text(
        '{"frame": 1, "start": 0.0, "end": 3.0, "text": "有效记录的文字"}\n'
        "not json\n"
        '{"frame": 2, "text": "no start time"}\n'
        '{"frame": 3, "start": 3.0, "end": 6.0, "text": ""}\n',
        encoding="utf-8",
    )
    records = load_board_ocr_records(path)
    assert [r["frame"] for r in records] == [1]


def test_load_board_ocr_records_missing_file(tmp_path):
    assert load_board_ocr_records(tmp_path / "absent.txt") == []


def test_correct_applies_valid_edits_and_keeps_segments():
    segs = _segments("我们要努隶学习", "束手鼠脚", "好的")
    llm = ScriptedLLM(_reply((0, "努隶", "努力"), (1, "鼠脚", "束脚")))
    result = TranscriptCorrector(llm, language="zh").correct(segs)
    assert result.texts == ["我们要努力学习", "束手束脚", "好的"]
    assert [e["id"] for e in result.applied] == [0, 1]
    assert result.applied[0]["before"] == "我们要努隶学习"
    assert segs[0]["text"] == "我们要努隶学习"


def test_correct_rejects_invalid_edits_with_reasons():
    segs = _segments("有没有哇", "示意我", "好的")
    llm = ScriptedLLM(_reply((0, "有没有哇", "有没有"), (1, "示意我", "示意我关"), (7, "好", "坏")))
    result = TranscriptCorrector(llm, language="zh").correct(segs)
    assert result.texts == ["有没有哇", "示意我", "好的"]
    assert [r["reason"] for r in result.rejected] == ["deletion", "insertion", "out-of-batch"]


def test_correct_rejects_malformed_edit_objects():
    segs = _segments("好的")
    llm = ScriptedLLM('[{"id": "x", "wrong": "好", "right": "坏"}, {"wrong": "好"}]')
    result = TranscriptCorrector(llm, language="zh").correct(segs)
    assert result.texts == ["好的"]
    assert [r["reason"] for r in result.rejected] == ["malformed", "malformed"]


def test_correct_batches_with_global_ids_and_context():
    segs = _segments("甲一", "乙二", "丙三", "丁四", "戊五")
    llm = ScriptedLLM("[]", _reply((3, "丁四", "丁肆")), "[]")
    result = TranscriptCorrector(llm, language="zh", batch_size=2, context_lines=1).correct(segs)
    assert result.batches == 3
    assert "2|丙三" in llm.prompts[1] and "3|丁四" in llm.prompts[1]
    assert "1|乙二" in llm.prompts[1]
    assert "0|甲一" not in llm.prompts[1]
    assert result.texts[3] == "丁肆"


def test_correct_failed_batch_keeps_text_and_continues():
    segs = _segments("努隶", "关察")
    llm = ScriptedLLM(RuntimeError("queue full"), _reply((1, "关察", "观察")))
    result = TranscriptCorrector(llm, language="zh", batch_size=1).correct(segs)
    assert result.texts == ["努隶", "观察"]
    assert result.failed_batches == 1 and result.batches == 2


def test_correct_unparseable_reply_counts_as_failed_batch():
    segs = _segments("努隶")
    result = TranscriptCorrector(ScriptedLLM("sorry"), language="zh").correct(segs)
    assert result.texts == ["努隶"] and result.failed_batches == 1


def test_correct_sequential_edits_on_one_segment():
    segs = _segments("脚猾的对手束手鼠脚")
    llm = ScriptedLLM(_reply((0, "脚猾", "狡猾"), (0, "鼠脚", "束脚"), (0, "脚猾", "狡猾")))
    result = TranscriptCorrector(llm, language="zh").correct(segs)
    assert result.texts == ["狡猾的对手束手束脚"]
    assert [r["reason"] for r in result.rejected] == ["not-in-text"]


def test_correct_puts_ocr_reference_in_prompt_only_when_available():
    segs = _segments("给我们上了实届生的秋天的怀念")
    records = [{"start": 0.0, "end": 3.0, "text": "A老师给我们上了史铁生的秋天的怀念"}]
    llm = ScriptedLLM(_reply((0, "实届生", "史铁生")), "[]")
    result = TranscriptCorrector(llm, language="zh").correct(segs, records)
    assert "史铁生的秋天的怀念" in llm.prompts[0]
    assert result.applied[0]["ocr_supported"] is True
    TranscriptCorrector(llm, language="zh").correct(segs)
    assert "OCR" not in llm.prompts[1]


def test_correct_english_prompt_and_unknown_language_fallback():
    segs = _segments("the reflection of lite")
    llm = ScriptedLLM(_reply((0, "lite", "light")))
    result = TranscriptCorrector(llm, language="fr").correct(segs)
    assert llm.prompts[0].startswith("You are proofreading")
    assert result.texts == ["the reflection of light"]


def test_correct_empty_segments_makes_no_calls():
    llm = ScriptedLLM()
    result = TranscriptCorrector(llm, language="zh").correct([])
    assert result.texts == [] and result.batches == 0 and llm.prompts == []


def test_batch_size_must_be_positive():
    with pytest.raises(ValueError):
        TranscriptCorrector(lambda p: "[]", batch_size=0)


def test_result_to_dict_is_json_serializable():
    segs = _segments("努隶")
    result = TranscriptCorrector(ScriptedLLM(_reply((0, "努隶", "努力"))), language="zh").correct(segs)
    data = json.loads(json.dumps(result.to_dict(), ensure_ascii=False))
    assert data["applied"][0]["after"] == "努力" and data["failed_batches"] == 0
