from __future__ import annotations

from pathlib import Path
import os
import subprocess


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'alyx_interaction_runtime' / 'node_helpers' / 'air_environment.js'


def evaluate(canonical: str, legacy: str, fallback: str = '') -> str:
    code = (
        "import { airEnvironmentValue } from './alyx_interaction_runtime/node_helpers/air_environment.js';"
        f"process.stdout.write(airEnvironmentValue('ALYX_TEST', 'ALYX_TEST', {fallback!r}));"
    )
    environment = {**os.environ, 'ALYX_TEST': canonical, 'ALYX_TEST': legacy}
    return subprocess.run(['node', '--input-type=module', '--eval', code], cwd=ROOT, env=environment, check=True, capture_output=True, text=True).stdout


def main() -> None:
    assert HELPER.is_file()
    assert evaluate('canonical', 'legacy') == 'canonical'
    assert evaluate('', 'legacy') == 'legacy'
    assert evaluate('', '', 'fallback') == 'fallback'
    print('OK: AIR worker environment names take precedence with private legacy fallback')


if __name__ == '__main__':
    main()
