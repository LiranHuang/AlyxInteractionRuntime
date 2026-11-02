#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from alyx_interaction_runtime.app import outbound_service


def main() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        image = root / "result.png"
        audio = root / "voice.wav"
        image.write_bytes(b"png")
        audio.write_bytes(b"wav")

        mixed_reply = f"完成\nMEDIA: {image}\nAUDIO: {audio}"
        text, images, audio_paths = outbound_service._split_media_directives(mixed_reply)
        assert text == ""
        assert images == [str(image)]
        assert audio_paths == [str(audio)]

        dedupe = outbound_service._text_with_media_dedupe_value(text, images, audio_paths)
        assert dedupe.strip().splitlines() == [f"MEDIA:{image}", f"AUDIO:{audio}"]

        normalized = outbound_service._normalize_outbound_segments(
            [
                {"type": "image", "data": {"file": str(image)}},
                {"type": "record", "data": {"file": str(audio)}},
            ],
            source="multimodal_outbound_test",
        )
        assert [segment["type"] for segment in normalized] == ["image", "record"]
        assert all(segment["data"]["file"].startswith("file://") for segment in normalized)

        private_calls: list[list[dict]] = []
        old_filter = outbound_service._filter_deliverable_media_paths
        old_send = outbound_service.send_private_segments
        old_dedupe = outbound_service.OUTBOUND_DEDUPE_PATH
        try:
            outbound_service._filter_deliverable_media_paths = lambda paths, **_kwargs: list(paths)
            outbound_service.OUTBOUND_DEDUPE_PATH = root / "private-dedupe.json"
            outbound_service.send_private_segments = lambda _user_id, segments, **_kwargs: (
                private_calls.append(list(segments)) or {"success": True, "status_code": 200}
            )
            result = outbound_service.send_private_reply(
                "534612161",
                mixed_reply,
                source="mixed_media_outbound_test",
            )
        finally:
            outbound_service._filter_deliverable_media_paths = old_filter
            outbound_service.send_private_segments = old_send
            outbound_service.OUTBOUND_DEDUPE_PATH = old_dedupe

        assert result["success"] is True
        assert result["sequential_media_delivery"] is True
        assert private_calls == [
            [{"type": "image", "data": {"file": str(image)}}],
            [{"type": "record", "data": {"file": str(audio)}}],
        ]

        group_calls: list[list[dict]] = []
        old_filter = outbound_service._filter_deliverable_media_paths
        old_send_group = outbound_service.send_group_segments
        old_dedupe = outbound_service.OUTBOUND_DEDUPE_PATH
        try:
            outbound_service._filter_deliverable_media_paths = lambda paths, **_kwargs: list(paths)
            outbound_service.OUTBOUND_DEDUPE_PATH = root / "group-dedupe.json"
            outbound_service.send_group_segments = lambda _group_id, segments, **_kwargs: (
                group_calls.append(list(segments)) or {"success": True, "status_code": 200}
            )
            group_result = outbound_service.send_group_reply(
                "111840729",
                mixed_reply,
                source="mixed_media_group_outbound_test",
                mention_sender=True,
                context={"sender_user_id": "534612161"},
            )
        finally:
            outbound_service._filter_deliverable_media_paths = old_filter
            outbound_service.send_group_segments = old_send_group
            outbound_service.OUTBOUND_DEDUPE_PATH = old_dedupe

        assert group_result["success"] is True
        assert group_result["sequential_media_delivery"] is True
        assert group_calls == [
            [{"type": "image", "data": {"file": str(image)}}],
            [{"type": "record", "data": {"file": str(audio)}}],
        ]

    print("PASS: mixed MEDIA and AUDIO directives are forwarded separately in source order")


if __name__ == "__main__":
    main()
