#!/usr/bin/env python3
"""Launch ACE-Step without treating its unused bundled 1.7B LM as required."""

from __future__ import annotations

from typing import Any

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


def configure_request_parsing() -> None:
    """Preserve explicit DCW controls omitted by the upstream API builder."""

    from acestep.api.http import release_task_request_builder as request_builder

    original = request_builder.build_generate_music_request
    if getattr(original, '_qqa_dcw_aware', False):
        return

    def build_generate_music_request(*args: Any, **kwargs: Any) -> Any:
        parser = kwargs.get('parser') if 'parser' in kwargs else args[0]
        request = original(*args, **kwargs)
        if parser.get('dcw_enabled') is not None:
            request.dcw_enabled = parser.bool('dcw_enabled')
        for name, parser_method in (
            ('dcw_mode', parser.str),
            ('dcw_scaler', parser.float),
            ('dcw_high_scaler', parser.float),
            ('dcw_wavelet', parser.str),
        ):
            if parser.get(name) is not None:
                setattr(request, name, parser_method(name))
        return request

    build_generate_music_request._qqa_dcw_aware = True  # type: ignore[attr-defined]
    request_builder.build_generate_music_request = build_generate_music_request


def main() -> None:
    configure_model_components()
    configure_request_parsing()
    from acestep.api_server import main as api_main

    api_main()


if __name__ == '__main__':
    main()
