from __future__ import annotations

import re
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = SERVICE_ROOT / 'state/pdf_ingest'


def _extract_pdf_candidates(context: dict | None) -> list[dict[str, Any]]:
    ctx = context or {}
    media = ctx.get('media') if isinstance(ctx.get('media'), dict) else {}
    files = list(media.get('files', []) or [])
    for seg in ctx.get('message_segments', []) or []:
        if isinstance(seg, dict) and seg.get('type') == 'file':
            data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
            if data not in files:
                files.append(data)
    out = []
    for item in files:
        if not isinstance(item, dict):
            continue
        joined = ' '.join(str(v) for v in item.values())
        if '.pdf' in joined.lower() or str(item.get('name', '')).lower().endswith('.pdf'):
            out.append(item)
    return out


def _parser_available() -> bool:
    try:
        import pypdf  # noqa: F401
        return True
    except Exception:
        return False


def _extract_text_from_local_pdf(path: Path) -> str:
    import pypdf
    reader = pypdf.PdfReader(str(path))
    parts = []
    for page in reader.pages[:20]:
        parts.append((page.extract_text() or '').strip())
    return '\n'.join(x for x in parts if x).strip()


def extract_pdf_context(content: str, context: dict | None = None) -> dict | None:
    text = str(content or '').strip()
    if not (text.startswith('读取PDF ') or text.startswith('读取pdf ')):
        return None
    if not _parser_available():
        return {'error': 'missing_parser'}
    raw_path = re.sub(r'^读取[pP][dD][fF]\s+', '', text).strip()
    path = Path(raw_path)
    if not path.exists() or path.suffix.lower() != '.pdf':
        return {'error': 'unreadable_path'}
    extracted = _extract_text_from_local_pdf(path)[:12000]
    if not extracted:
        return {'error': 'empty_text'}
    return {
        'mode': 'local_pdf',
        'source_name': path.name,
        'extracted_text': extracted,
        'prompt': f'用户要你阅读并理解一个本地PDF。文件名：{path.name}\n\n以下是 QQAgent 从 PDF 中提取的文本，请基于它回答，不要假装看到了提取范围之外的内容。\n\n{extracted[:8000]}',
    }


def try_handle(content: str, context: dict | None = None) -> str | None:
    text = str(content or '').strip()
    ctx = context or {}
    pdfs = _extract_pdf_candidates(ctx)
    explicit_local = text.startswith('读取PDF ') or text.startswith('读取pdf ')
    if not pdfs and not explicit_local:
        return None
    if explicit_local:
        info = extract_pdf_context(text, context)
        if not info:
            return '这个 PDF 我暂时还没法读喵。'
        if info.get('error') == 'missing_parser':
            return '当前 QQAgent 侧还没装 PDF 解析依赖喵。等装上 pypdf 后，我就能先提取文本再交给 QQMA 理解。'
        if info.get('error') == 'unreadable_path':
            return '这个 PDF 路径我现在读不到喵。'
        if info.get('error') == 'empty_text':
            return '这个 PDF 里我暂时没提取到可读文本喵。'
        return None
    if not _parser_available():
        return '当前 QQAgent 侧还没装 PDF 解析依赖喵。等装上 pypdf 后，我就能先提取文本再交给 QQMA 理解。'
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    first = pdfs[0]
    name = str(first.get('name', '') or first.get('file', '') or 'unknown.pdf')
    return f'我识别到一个 PDF 附件喵：{name}。附件下载和提取链路还在补，完成后会先由 QQAgent 提取文本，再交给 QQMA 理解。'
