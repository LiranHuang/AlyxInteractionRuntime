#!/usr/bin/env python3
from qq_agent_service.app.qqma_session_mirror import _normalized_output


def main() -> None:
    text, metadata = _normalized_output({
        'id': 'gateway-auth-timeout-1',
        'provider': 'openclaw',
        'model': 'gateway-injected',
        'api': 'openai-responses',
        'text': '[[reply_to:qq-private-ping]]\n⚠️ auth refresh request timed out after 10s',
    })
    assert text == ''
    assert isinstance(metadata, dict)

    normal_text, _ = _normalized_output({
        'id': 'normal-final-1',
        'provider': 'openai',
        'model': 'gpt-5.5',
        'text': '{"reply":"正常回复","safety":"ok"}',
    })
    assert normal_text == '正常回复'


if __name__ == '__main__':
    main()
    print('OK: QQMA mirror gateway error suppression verified')
