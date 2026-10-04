from __future__ import annotations

import copy
import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from qq_agent_service.app import arsenal_catalog as catalog
from qq_agent_service.app import arsenal_catalog_update_recording as recording


@contextmanager
def isolated_catalog_state() -> Iterator[None]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        originals: list[tuple[Any, str, Any]] = []

        def patch(module: Any, name: str, value: Any) -> None:
            originals.append((module, name, getattr(module, name)))
            setattr(module, name, value)

        patch(catalog, 'ARSENAL_DIR', root / 'arsenal')
        patch(catalog, 'SHOP_FRONT_PATH', root / 'arsenal' / 'shop_front.json')
        patch(catalog, 'PAYMENT_QR_PATH', root / 'arsenal' / 'payment_qr.json')
        patch(catalog, 'OBSOLETE_CATALOG_PATH', root / 'arsenal' / 'catalog.json')
        patch(catalog, 'CATALOG_PATH', root / 'arsenal' / 'shop_front.json')
        patch(recording, 'RECORDING_ROOT', root / 'recording')
        patch(recording, 'RUNS_ROOT', root / 'recording' / 'runs')
        try:
            yield
        finally:
            for module, name, value in reversed(originals):
                setattr(module, name, value)


def _brennos_rows(*, missing_x5: bool = True, category: str = 'container', series_key: str = 'brennos集装箱系列') -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for quantity in (1, 2, 3, 4, 5, 6, 10, 15):
        row = {
            'sku': f'brennos-{quantity}',
            'name': f'Brennos集装箱 x{quantity}',
            'category': category,
            'price_currency': 'CNY',
            'base_price_cny': quantity,
            'status': 'available',
            'contents': [f'保留内容 {quantity}'],
        }
        if not (missing_x5 and quantity == 5):
            row.update({
                'series_key': series_key,
                'family_key': 'brennos-family',
                'family_label': 'Brennos集装箱系列',
                'family_name': 'Brennos集装箱系列',
            })
        rows.append(row)
    return rows


def test_legacy_x5_hydrates_then_preserves_all_explicit_series_siblings() -> None:
    with isolated_catalog_state():
        rows = _brennos_rows()
        catalog._write_json(catalog.SHOP_FRONT_PATH, {'version': 1, 'products': rows, 'entries': []})
        result = recording.apply_recorded_run('legacy-brennos', scanned_categories=['container'], observed_existing_skus=['brennos-5'])
        assert result['ok'], result
        saved = json.loads(catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8'))
        saved_rows = {row['sku']: row for row in saved['products']}
        assert set(saved_rows) == {row['sku'] for row in rows}
        assert saved_rows['brennos-5']['series_key'] == 'brennos集装箱系列'
        assert saved_rows['brennos-5']['family_key'] == 'brennos-family'
        assert saved_rows['brennos-5']['family_label'] == 'Brennos集装箱系列'
        assert saved_rows['brennos-5']['contents'] == ['保留内容 5']


def test_legacy_hydration_rejects_ambiguous_crosscategory_nonquantity_and_nonfamily_rows() -> None:
    target = {'sku': 'target', 'name': 'Brennos集装箱 x5', 'category': 'container', 'contents': ['unchanged']}
    ambiguous = [target,
                 *_brennos_rows(missing_x5=False, series_key='series-a')[:2],
                 *_brennos_rows(missing_x5=False, series_key='series-b')[2:4]]
    cross_category = [target, *_brennos_rows(missing_x5=False, category='discount')]
    competing_single_member = [target,
                               *_brennos_rows(missing_x5=False, series_key='series-a')[:2],
                               _brennos_rows(missing_x5=False, series_key='series-b')[2]]
    nonquantity = [dict(target, name='Brennos集装箱'), *_brennos_rows(missing_x5=False)]
    nonfamily = [target, _brennos_rows(missing_x5=False)[0]]
    for rows in (ambiguous, competing_single_member, cross_category, nonquantity, nonfamily):
        before = copy.deepcopy(rows)
        assert recording._hydrate_legacy_family_metadata(rows) == before
