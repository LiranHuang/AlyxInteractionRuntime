from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.weekly_legion_report import runtime as weekly


def _minimal_reply(*, legion: str = "HHC-B", progress: str = "6/10") -> str:
    return json.dumps(
        {
            "军团": legion,
            "进度": progress,
            "贡献排行": [
                {"名次": 1, "玩家": "Ace", "贡献": "123"},
                {"名次": 2, "玩家": "Beta", "贡献": "98"},
            ],
        },
        ensure_ascii=False,
    )


def test_direct_qqma_contract_sends_original_image_and_only_requests_three_fields():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / "weekly.png"
        image.write_bytes(b"raw-image-bytes")
        captured: dict = {}
        original_generate = weekly.generate_model_reply
        try:
            def fake_generate(payload, timeout_seconds):
                captured.update(payload)
                assert timeout_seconds == 180
                return {"reply": _minimal_reply()}

            weekly.generate_model_reply = fake_generate
            result = weekly.validate_weekly_report_image(
                str(image), raw_text="B团进度", subgroup_hint="HHC-Z"
            )
        finally:
            weekly.generate_model_reply = original_generate

        assert captured["source_facts"] == [
            {"type": "weekly_report_raw_image_path", "path": str(image.resolve()), "name": image.name}
        ]
        prompt = captured["content"]
        assert "不裁图、不增强、不做 OCR 预识别" in prompt
        assert "上传消息原文（未经 AIR 解析" in prompt and "B团进度" in prompt
        assert "HHC-Z" not in prompt
        assert "优先识别" in prompt and "x/10" in prompt
        assert "绝对不能把 x/7" in prompt
        assert "没有可靠的 x/10" in prompt and "最顶部" in prompt and "绿色格子" in prompt
        assert prompt.count("军团、进度、贡献排行") == 1
        for obsolete in (
            "is_valid", "screenshot_kind", "visible_evidence", "completed_rewards",
            "total_rewards", "confidence", "reason", "top_contributors",
        ):
            assert obsolete not in prompt
        assert result["is_valid"] is True
        assert result["subgroup_from_image"] == "HHC-B"
        assert result["detected_progress"] == "6/10"
        assert [row["name"] for row in result["ranking_members"]] == ["Ace", "Beta"]


def test_direct_qqma_contract_rejects_x7_as_progress():
    result = weekly._validation_from_qqma_weekly_reply(_minimal_reply(progress="2/7"))
    assert result["is_valid"] is False
    assert result["detected_progress"] == ""
    assert result["completed_rewards"] is None
    assert result["reason"] == "qqma_progress_missing"


def test_weekly_runtime_contains_no_local_ocr_or_image_preprocessing_path():
    source = Path(weekly.__file__).read_text(encoding="utf-8")
    for obsolete in (
        "def preprocess_for_ocr(", "def run_ocr_multi_strategy(",
        "def _run_tesseract_ocr(", "def _run_tesseract_tsv(",
        "def extract_ocr_lines_topdown(", "def extract_top_member_from_rank_lines(",
        "OCR_DEBUG_ARTIFACTS_ENABLED", "TOP_MEMBER_OCR_WHITELIST",
        "_weekly_task_evidence_gate",
    ):
        assert obsolete not in source


if __name__ == "__main__":
    test_direct_qqma_contract_sends_original_image_and_only_requests_three_fields()
    test_direct_qqma_contract_rejects_x7_as_progress()
    test_weekly_runtime_contains_no_local_ocr_or_image_preprocessing_path()
    print("weekly report direct QQMA contract tests passed")
