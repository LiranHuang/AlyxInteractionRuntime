from __future__ import annotations

import argparse
import json
from pathlib import Path

from qq_agent_service.app.memory_offline_organizer import (
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_LINES_PER_FILE,
    DEFAULT_MAX_RSS_MB,
    ResourceEnvelope,
    build_report,
)


def main() -> None:
    parser = argparse.ArgumentParser(description='Bounded QQMA offline memory organizer.')
    parser.add_argument('--memory-root', default='/home/leon/OpenClawWorkspaces/QQManagerAgent/memory')
    parser.add_argument('--output', default='/home/leon/OpenClawWorkspaces/QQManagerAgent/reports/qqma_memory_offline_report.json')
    parser.add_argument('--max-files', type=int, default=DEFAULT_MAX_FILES)
    parser.add_argument('--max-lines-per-file', type=int, default=DEFAULT_MAX_LINES_PER_FILE)
    parser.add_argument('--max-rss-mb', type=int, default=DEFAULT_MAX_RSS_MB)
    args = parser.parse_args()
    envelope = ResourceEnvelope(
        max_rss_mb=args.max_rss_mb,
        max_files=args.max_files,
        max_lines_per_file=args.max_lines_per_file,
        spill_location=str(Path(args.output)),
    )
    report = build_report(Path(args.memory_root), Path(args.output), envelope)
    print(json.dumps({
        'status': report['status'],
        'files_scanned': report['files_scanned'],
        'lines_scanned': report['lines_scanned'],
        'profile_candidates': len(report['profile_item_candidates']),
        'l3_candidates': len(report['l3_graph_candidates']),
        'graph_edges': int((report.get('l3_graph_status') or {}).get('edges', 0) or 0),
        'review_pending': int((report.get('profile_candidate_review_status') or {}).get('pending', 0) or 0),
        'output': str(Path(args.output)),
    }, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
