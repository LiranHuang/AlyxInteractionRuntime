from __future__ import annotations

from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import memory_offline_organizer
from qq_agent_service.app.memory_offline_organizer import ResourceEnvelope, build_report


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / 'memory'
        root.mkdir()
        (root / '2026-07-27.md').write_text(
            '\n'.join([
                '- LeonYellow 偏好简洁直接回复，关注 QQMA 记忆包。',
                '- user_id=534612161 和 Alyx 共同推进 WOTB 铁血军火库记忆系统。',
                '- user_id=534612161 和 Alyx 共同推进 WOTB 铁血军火库记忆系统。',
            ]),
            encoding='utf-8',
        )
        output = Path(tmp) / 'report.json'
        review_queue = Path(tmp) / 'review.jsonl'
        graph = Path(tmp) / 'l3.sqlite3'
        original_review = memory_offline_organizer.review_queue_path
        original_graph = memory_offline_organizer.graph_db_path
        memory_offline_organizer.review_queue_path = lambda: review_queue  # type: ignore[assignment]
        memory_offline_organizer.graph_db_path = lambda: graph  # type: ignore[assignment]
        try:
            report = build_report(
                root,
                output,
                ResourceEnvelope(max_files=2, max_lines_per_file=20, max_rss_mb=256, spill_location=str(output)),
            )
        finally:
            memory_offline_organizer.review_queue_path = original_review  # type: ignore[assignment]
            memory_offline_organizer.graph_db_path = original_graph  # type: ignore[assignment]
        assert output.exists(), 'offline organizer should write a compact report'
        assert review_queue.exists(), 'profile candidates should enter the review queue'
        assert graph.exists(), 'L3 candidates should materialize into the graph database'
        assert report['owner'] == 'DreamOfflineOrganizer'
        assert report['schema_version'] == 'qqma_memory_offline_report_v2'
        assert report['resource_envelope']['concurrency'] == 1
        assert report['hot_path_policy'] == 'not_prompt_fact_source'
        assert report['writeback_policy'] == 'profile_items[] writeback only after approved review candidate'
        assert report['profile_item_candidates'], 'profile candidates should be reported as offline candidates'
        assert report['l3_graph_candidates'], 'L3 graph candidates should be reported as evidence candidates'
        assert report['quality_enhancement']['llm_default_model'] == 'gpt-5.4-mini'
        assert report['quality_enhancement']['engine'] == 'deterministic_quality_scoring_v1'
        assert report['profile_item_candidates'][0]['quality_score'] > 0
        assert report['profile_item_candidates'][0]['importance'] >= 1
        assert report['profile_item_candidates'][0]['summary']
        assert report['profile_item_candidates'][0]['llm_default_model'] == 'gpt-5.4-mini'
        assert report['profile_candidate_review_status']['pending'] >= 1
        assert report['l3_graph_status']['edges'] >= 1
        assert report['duplicate_text_hashes'], 'duplicate line hashes should be surfaced'
        assert report['l3_graph_candidates'][0]['inject_policy'] == 'candidate_evidence_only_not_profile_override'


if __name__ == '__main__':
    main()
