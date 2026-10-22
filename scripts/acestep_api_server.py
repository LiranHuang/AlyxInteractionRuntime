#!/usr/bin/env python3
"""Launch ACE-Step without treating its unused bundled 1.7B LM as required."""

from __future__ import annotations

from acestep import model_downloader

UNUSED_BUNDLED_LM = 'acestep-5Hz-lm-1.7B'


def configure_model_components() -> None:
    """Keep ACE-Step's main-model check aligned with QQAgent's 0.6B LM choice."""

    # ACE-Step's default completeness check otherwise downloads the bundled
    # 1.7B LM even though this runtime explicitly selects the separate 0.6B LM.
    model_downloader.MAIN_MODEL_COMPONENTS[:] = [
        component
        for component in model_downloader.MAIN_MODEL_COMPONENTS
        if component != UNUSED_BUNDLED_LM
    ]


def main() -> None:
    configure_model_components()
    from acestep.api_server import main as api_main

    api_main()


if __name__ == '__main__':
    main()
