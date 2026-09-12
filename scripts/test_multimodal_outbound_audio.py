#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import outbound_service


def main() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        image = root / "result.png"
        audio = root / "voice.wav"
        image.write_bytes(b"png")
        audio.write_bytes(b"wav")

        text, images, audio_paths = outbound_service._split_media_directives(
            f"完成\nMEDIA: {image}\nAUDIO: {audio}"
        )
        assert text == "完成"
        assert images == [str(image)]
        assert audio_paths == [str(audio)]

        dedupe = outbound_service._text_with_media_dedupe_value(text, images, audio_paths)
        assert f"MEDIA:{image}" in dedupe
        assert f"AUDIO:{audio}" in dedupe

        normalized = outbound_service._normalize_outbound_segments(
            [
                {"type": "image", "data": {"file": str(image)}},
                {"type": "record", "data": {"file": str(audio)}},
            ],
            source="multimodal_outbound_test",
        )
        assert [segment["type"] for segment in normalized] == ["image", "record"]
        assert all(segment["data"]["file"].startswith("file://") for segment in normalized)

    print("PASS: multimodal MEDIA/AUDIO directives and local-path normalization")


if __name__ == "__main__":
    main()
