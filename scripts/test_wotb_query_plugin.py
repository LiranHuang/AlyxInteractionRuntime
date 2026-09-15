#!/usr/bin/env python3
"""Compatibility wrapper for the Stage 3 unified WOTB plugin test."""
from __future__ import annotations

from test_wotb_plugin import (  # noqa: F401
    test_configured_plugin_order_and_legacy_exclusion,
    test_non_wotb_ping_plugin_still_routes,
    test_plugin_host_routes_wotb_through_canonical_chain,
    test_wotb_admin_schema,
    test_wotb_plugin_claims_query_and_binding_commands,
)


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_wotb_plugin_claims_query_and_binding_commands()
    test_plugin_host_routes_wotb_through_canonical_chain()
    test_non_wotb_ping_plugin_still_routes()
    test_wotb_admin_schema()
    print('OK: unified WOTB plugin verified')
