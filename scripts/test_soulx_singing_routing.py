from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


server = load("soulx_server", ROOT / "scripts/soulx_singer_api_server.py")
plugin = load("soulx_plugin", ROOT / "plugins/soulx_singing/plugin.py")
adapter = load("soulx_adapter", ROOT / "scripts/soulx_singer_adapter.py")


class ContractTests(unittest.TestCase):
    def test_score_requires_explicit_lyric_alignment(self):
        notes, proven = server.validate_score([{"pitch": 60, "duration_seconds": .2, "lyric": "你"}, {"rest": True, "duration_seconds": .1}, {"pitch": 62, "duration_seconds": .2, "lyric": "好"}], "你 好")
        self.assertTrue(proven)
        self.assertTrue(notes[1]["rest"])
        with self.assertRaisesRegex(ValueError, "lyrics_mismatch"):
            server.validate_score([{"pitch": 60, "duration_seconds": .2, "lyric": "你"}], "你好")

    def test_plugin_rejects_legacy_reference_override(self):
        service = plugin.SoulXSingingService({"manage_gpu_services": False})
        with self.assertRaisesRegex(plugin.SoulXSingingError, "request_field_unsupported"):
            service.generate({"contract": "qqma_alyx_singing", "singing_prompt": "x", "lyrics": "你", "score": [{"pitch": 60, "duration_seconds": .2, "lyric": "你"}], "reference_audio_path": "/tmp/old.wav"})

    def test_prompt_metadata_timing_is_compatible(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            wav_path, metadata_path = root / "prompt.wav", root / "prompt.json"
            with wave.open(str(wav_path), "wb") as stream:
                stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(44100); stream.writeframes(b"\\0\\0" * 44100 * 6)
            metadata_path.write_text(json.dumps([{"time": [320, 10687]}]), encoding="utf-8")
            adapter._validate_prompt_bundle(wav_path, metadata_path)


class DirectRouteTests(unittest.TestCase):
    def test_pipeline_invokes_soulx_adapter_once_and_returns_direct_wav(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "generated"; output.mkdir()
            prompt = root / "prompt.wav"
            with wave.open(str(prompt), "wb") as stream:
                stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(44100); stream.writeframes(b"\\0\\0" * 44100)
            metadata = root / "prompt.json"; metadata.write_text(json.dumps([{"time": [0, 900]}]), encoding="utf-8")
            adapter_file = root / "soulx_singer_adapter.py"; adapter_file.write_text("", encoding="utf-8")
            model = root / "model.pt"; model.write_bytes(b"model")
            repo = root / "repo"; repo.mkdir()
            args = SimpleNamespace(output_root=output, soulx_root=repo, soulx_model_file=model, soulx_prompt_wav=prompt, soulx_prompt_metadata=metadata, soulx_adapter=adapter_file, adapter_python=Path("/venv/python"), soulx_import_probe_timeout_seconds=1, deadline_seconds=10)
            pipeline = server.Pipeline(args)
            pipeline.readiness = lambda: {"ready": True}
            calls = []
            def fake_run(command, cwd, deadline):
                calls.append(command)
                with wave.open(command[command.index("--output") + 1], "wb") as stream:
                    stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(44100); stream.writeframes(b"\\0\\0" * 44100)
            pipeline._run = fake_run
            result = pipeline.generate({"contract": "qqma_alyx_singing", "singing_prompt": "x", "lyrics": "你", "score": [{"pitch": 60, "duration_seconds": .2, "lyric": "你"}], "output_dir": str(output), "filename_prefix": "direct"})
            self.assertTrue(result["direct_output"])
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0][1].endswith("soulx_singer_adapter.py"))
            self.assertTrue(Path(result["audio_path"]).is_file())

    def test_health_declares_no_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); repo = root / "repo"; repo.mkdir(); prompt = root / "prompt.wav"; metadata = root / "prompt.json"; model = root / "model.pt"; adapter_file = root / "adapter.py"
            args = SimpleNamespace(soulx_root=repo, soulx_model_file=model, soulx_prompt_wav=prompt, soulx_prompt_metadata=metadata, soulx_adapter=adapter_file, adapter_python=Path("/venv/python"), soulx_import_probe_timeout_seconds=1)
            value = server.Pipeline(args).readiness()
            self.assertFalse(value["fallback"])
            self.assertTrue(value["direct_output"])


if __name__ == "__main__":
    unittest.main()
