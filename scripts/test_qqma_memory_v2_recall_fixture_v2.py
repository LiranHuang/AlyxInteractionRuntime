import json
from pathlib import Path


FIXTURE = Path(__file__).parent / 'fixtures/qqma_memory_v2_recall_verification_v2.json'
REQUIRED_CATEGORIES = {
    'direct_exact', 'paraphrase', 'indirect_implication', 'pronoun_context_ellipsis',
    'owner_profile', 'preference', 'relationship', 'private_fact', 'group_rule',
    'cross_user_ordering', 'cross_group_boundary', 'low_signal', 'unrelated_negative',
}


def test_v2_fixture_is_large_curated_and_auditable():
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    cases = data['cases']
    assert data['version'] == 'qqma_recall_verification_v2'
    assert data['embedding_backend'] == 'ollama:nomic-embed-text'
    assert len(cases) == 259
    assert {case['category'] for case in cases} >= REQUIRED_CATEGORIES
    assert len({case['id'] for case in cases}) == len(cases)
    assert len({case['query'] for case in cases}) == len(cases)
    for case in cases:
        assert case['provenance']['source']
        assert case['documents']
        ids = [doc['id'] for doc in case['documents']]
        assert len(ids) == len(set(ids))
        assert set(case['expected_ids']).isdisjoint(case['negative_ids'])
        assert all(doc.get('source_id') and doc.get('source_type') for doc in case['documents'])
        # Every fixture document is explicitly scoped; this prevents the
        # benchmark loader from silently turning omitted scope into group data.
        assert all(doc.get('group_id') and doc.get('scope') for doc in case['documents'])


def test_negative_corpus_cases_are_explicit_abstention_cases():
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    negatives = [case for case in data['cases'] if case['category'] in {'low_signal', 'unrelated_negative'}]
    assert len(negatives) >= 30
    assert all(not case['expected_ids'] and case['negative_ids'] for case in negatives)
