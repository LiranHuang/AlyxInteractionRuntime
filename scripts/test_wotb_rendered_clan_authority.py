from plugins.wotb import resolver as wotb_resolver


def test_rendered_clan_authority_replaces_api_clan_and_preserves_matching_role():
    bundle = {
        "clan_info": {"clan_tag": "OLD", "clan_name": "Old Clan", "role": "commander", "role_raw": "commander", "joined_at": 123},
        "_field_sources": {},
    }
    profile = {"clan": {"tag": "OLD", "name": "Old Clan"}}
    wotb_resolver.apply_rendered_clan_authority(bundle, profile, {"clan": {"tag": "NEW", "name": "New Clan"}})
    assert bundle["clan_info"]["clan_tag"] == "NEW"
    assert bundle["clan_info"]["clan_name"] == "New Clan"
    assert bundle["clan_info"]["role"] is None
    assert profile["clan"] == {"tag": "NEW", "name": "New Clan"}
    assert bundle["_field_sources"]["clan_tag"] == "browser_rendered_profile"


def test_rendered_clan_authority_preserves_existing_clan_when_rendered_empty():
    bundle = {"clan_info": {"clan_tag": "HHC-V", "clan_name": "铁血_幻象", "role": "private"}, "_field_sources": {}}
    profile = {"clan": {"tag": "HHC-V"}}
    wotb_resolver.apply_rendered_clan_authority(bundle, profile, None)
    assert bundle["clan_info"]["clan_tag"] == "HHC-V"
    assert bundle["clan_info"]["clan_name"] == "铁血_幻象"
    assert bundle["clan_info"]["role"] == "private"
    assert profile["clan"] == {"tag": "HHC-V"}
    assert bundle["_rendered_clan_source"] == "browser_rendered_profile_empty"
    assert "clan_tag" not in bundle["_field_sources"]


def test_wotb_stats_fills_clan_name_from_rendered_tag(monkeypatch):
    from plugins.wotb import runtime as wotb_stats
    bundle = {"clan_info": {"clan_tag": "HHC-B", "clan_name": ""}, "_field_sources": {}}
    monkeypatch.setattr(wotb_stats, "search_clan_by_tag_or_name", lambda tag, server: [{"server": server, "clan_id": 77307, "tag": tag, "name": "铁血_起源机动队"}])
    monkeypatch.setattr(wotb_stats, "fetch_clan_profile", lambda server, cid: {"tag": "HHC-B", "name": "铁血_起源机动队", "motto": "欢迎加入HHC"})
    wotb_stats._fill_clan_name_from_rendered_tag(bundle, "asia")
    assert bundle["clan_info"]["clan_name"] == "铁血_起源机动队"
    assert bundle["clan_info"]["clan_motto"] == "欢迎加入HHC"
    assert bundle["_field_sources"]["clan_name"] == "clan_profile_by_rendered_tag"
