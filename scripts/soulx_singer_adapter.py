#!/usr/bin/env python3
"""Adapter for SoulX-Singer commit 81aeb3a official cli.inference API.

It translates the AIR lyric-aligned note schema into the official target metadata
schema, then calls cli.inference.build_model() and process() directly.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import wave
from argparse import Namespace
from pathlib import Path
from typing import Any

ADAPTER_ID = "alyx.soulx-singer-api-adapter"
ADAPTER_VERSION = 1
SOULX_COMMIT = "81aeb3ae772c70093c3de74dc23c92d983801ae4"
OFFICIAL_REPOSITORY = "https://github.com/Soul-AILab/SoulX-Singer.git"
OFFICIAL_ENTRY = "cli/inference.py"


def _notes_to_metadata(notes: list[dict[str, Any]], repo: Path) -> list[dict[str, Any]]:
    sys.path.insert(0, str(repo))
    from preprocess.tools.g2p import g2p_transform  # official SoulX helper
    text, durations, pitches, types = [], [], [], []
    for note in notes:
        duration = float(note["duration_seconds"])
        if note.get("rest"):
            text.append("<SP>"); pitches.append("0"); types.append("1")
        else:
            text.append(str(note["lyric"])); pitches.append(str(int(note["pitch"]))); types.append("2")
        durations.append(f"{duration:.6f}")
    phoneme = " ".join(g2p_transform(text, "Mandarin"))
    return [{"index": "alyx_soulx_score", "language": "Mandarin", "time": [0, round(sum(float(x) for x in durations) * 1000)], "duration": " ".join(durations), "text": " ".join(text), "phoneme": phoneme, "note_pitch": " ".join(pitches), "note_type": " ".join(types), "f0": ""}]


def _validate_prompt_bundle(prompt_wav: Path, prompt_metadata: Path) -> None:
    with wave.open(str(prompt_wav), "rb") as stream:
        if stream.getnchannels() != 1 or stream.getframerate() <= 0 or stream.getnframes() <= 0:
            raise SystemExit("soulx_prompt_wav_invalid")
        duration_ms = stream.getnframes() * 1000 / stream.getframerate()
    metadata = json.loads(prompt_metadata.read_text(encoding="utf-8"))
    if not isinstance(metadata, list) or not metadata:
        raise SystemExit("soulx_prompt_metadata_invalid")
    for segment in metadata:
        start, end = segment.get("time", [None, None])
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or start < 0 or end <= start or end > duration_ms + 750:
            raise SystemExit("soulx_prompt_metadata_timing_mismatch")


def _exercise_official_metadata(metadata: list[dict[str, Any]], repo: Path) -> int:
    """Run the real official DataProcessor contract without loading model weights."""
    from soulxsinger.utils.data_processor import DataProcessor
    from soulxsinger.utils.file_utils import load_config

    config = load_config(str(repo / "soulxsinger/config/soulxsinger.yaml"))
    processor = DataProcessor(
        hop_size=int(config.audio.hop_size),
        sample_rate=int(config.audio.sample_rate),
        phoneset_path=str(repo / "soulxsinger/utils/phoneme/phone_set.json"),
        device="cpu",
    )
    processed = processor.process(dict(metadata[0]), None)
    return int(processed["note_pitch"].shape[1])


def verify(repo: Path) -> dict[str, Any]:
    entry = repo / OFFICIAL_ENTRY
    source = entry.read_text(encoding="utf-8", errors="replace") if entry.is_file() else ""
    valid = all(token in source for token in ("def build_model(", "def process(", "target_metadata_path", "prompt_metadata_path", "control"))
    return {"adapter_id": ADAPTER_ID, "adapter_version": ADAPTER_VERSION, "official_repository": OFFICIAL_REPOSITORY, "official_entry": OFFICIAL_ENTRY, "official_api": "cli.inference.build_model+process", "valid": valid}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--model-path", type=Path)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--prompt-wav", type=Path)
    parser.add_argument("--prompt-metadata", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()
    if args.verify:
        print(json.dumps(verify(repo), sort_keys=True)); return 0
    if not all((args.model_path, args.request, args.output, args.prompt_wav, args.prompt_metadata)):
        parser.error("model-path, request, output, prompt-wav, and prompt-metadata are required")
    _validate_prompt_bundle(args.prompt_wav, args.prompt_metadata)
    request = json.loads(args.request.read_text(encoding="utf-8"))
    notes = request.get("score")
    if not isinstance(notes, list) or not notes:
        raise SystemExit("adapter_score_required")
    target_metadata = args.output.parent / f".{args.output.stem}-soulx-target-metadata.json"
    metadata = _notes_to_metadata(notes, repo)
    target_metadata.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    plan = {"official_api": "cli.inference.build_model+process", "official_entry": str(repo / OFFICIAL_ENTRY), "model_path": str(args.model_path), "config": str(repo / "soulxsinger/config/soulxsinger.yaml"), "prompt_wav_path": str(args.prompt_wav), "prompt_metadata_path": str(args.prompt_metadata), "target_metadata_path": str(target_metadata), "phoneset_path": str(repo / "soulxsinger/utils/phoneme/phone_set.json"), "save_dir": str(args.output.parent), "control": "score", "metadata_note_count": len(notes), "metadata_phoneme_count": len(metadata[0]["phoneme"].split())}
    if args.dry_run:
        if len(metadata[0]["duration"].split()) != len(notes) or len(metadata[0]["note_pitch"].split()) != len(notes) or len(metadata[0]["note_type"].split()) != len(notes):
            raise SystemExit("official_soulx_metadata_cardinality_mismatch")
        plan["dataprocessor_note_count"] = _exercise_official_metadata(metadata, repo)
        target_metadata.unlink(missing_ok=True)
        print(json.dumps(plan, sort_keys=True)); return 0
    os.chdir(repo)
    from cli.inference import build_model, process
    from soulxsinger.utils.file_utils import load_config
    config = load_config(plan["config"])
    official_args = Namespace(device="cuda", model_path=plan["model_path"], config=plan["config"], prompt_wav_path=plan["prompt_wav_path"], prompt_metadata_path=plan["prompt_metadata_path"], target_metadata_path=plan["target_metadata_path"], phoneset_path=plan["phoneset_path"], save_dir=plan["save_dir"], auto_shift=True, pitch_shift=0, control="score", fp16=True, use_fp16=True)
    model = build_model(official_args.model_path, config, device="cuda", use_fp16=True)
    process(official_args, config, model)
    generated = args.output.parent / "generated.wav"
    if not generated.is_file():
        raise SystemExit("official_soulx_generated_wav_missing")
    shutil.move(str(generated), str(args.output))
    target_metadata.unlink(missing_ok=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
