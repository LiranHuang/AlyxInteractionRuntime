"""The frozen benchmark must exercise the Nomic-backed recall path."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import qqma_memory_v2_recall_benchmark as benchmark


def test_query_invokes_nomic_path():
    calls = []

    def nomic(text):
        calls.append(text)
        # Deterministic test vector; production benchmark uses Ollama Nomic.
        return [1.0] + [0.0] * (benchmark.VECTOR_DIMENSIONS - 1)

    case = {
        'id': 'smoke', 'category': 'direct', 'query': 'target', 'group_id': 'g1',
        'expected_ids': ['target'], 'negative_ids': ['other'],
        'documents': [
            {'id': 'target', 'text': 'target fact', 'group_id': 'g1', 'subject_user_id': 'u1', 'scope': 'group'},
            {'id': 'other', 'text': 'other fact', 'group_id': 'g1', 'subject_user_id': 'u1', 'scope': 'group'},
        ],
    }
    result = benchmark.evaluate([case], top_k=3, embedder=nomic)
    assert calls, 'benchmark did not invoke its embedding path'
    assert result['embedding_backend'] == 'ollama:nomic-embed-text'
    assert result['case_count'] == 1
