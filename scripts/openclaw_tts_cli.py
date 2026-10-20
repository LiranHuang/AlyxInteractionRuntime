#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import urllib.request
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='OpenClaw local TTS client for QQA CosyVoice')
    parser.add_argument('--url', default='http://127.0.0.1:18910/internal/cosyvoice-tts-generate')
    parser.add_argument('--profile', default='alyx_candidate_1')
    parser.add_argument('--contract', default='openclaw_tts')
    parser.add_argument('--timeout-seconds', type=float, default=120)
    parser.add_argument('--output', required=True)
    parser.add_argument('--text', required=True)
    return parser


def main() -> int:
    args = _parser().parse_args()
    request = urllib.request.Request(
        args.url,
        data=json.dumps({
            'contract': args.contract,
            'profile': args.profile,
            'text': args.text,
        }, ensure_ascii=False).encode('utf-8'),
        headers={'Accept': 'application/json', 'Content-Type': 'application/json; charset=utf-8'},
        method='POST',
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=args.timeout_seconds) as response:
        result = json.loads(response.read().decode('utf-8'))
    source = Path(str(result.get('audio_path') or '')).expanduser()
    if not source.is_file() or source.stat().st_size <= 44:
        raise SystemExit('cosyvoice_tts_response_missing_audio')
    target = Path(args.output).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + '.tmp')
    shutil.copyfile(source, temporary)
    temporary.replace(target)
    print(str(target))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
