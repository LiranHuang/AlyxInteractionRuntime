from qq_agent_service.skills import (
    all_members_counter,
    deer_checkin,
    group_card_audit,
    group_level,
    image_source_test,
    ironblood_arsenal,
    ironblood_farm,
    join_request_admin,
    merit_system,
    niuniu_duel,
    pocket_palou,
    pdf_reader,
    ping,
    summarize,
    team_match,
    title_customization,
    weekly_legion_report,
    wotb_stats,
    zombie_base,
)

SKILLS = [
    image_source_test.try_handle,
    all_members_counter.try_handle,
    team_match.try_handle,
    join_request_admin.try_handle,
    group_card_audit.try_handle,
    group_level.try_handle,
    deer_checkin.try_handle,
    title_customization.try_handle,
    ironblood_arsenal.try_handle,
    merit_system.try_handle,
    pocket_palou.try_handle,
    niuniu_duel.try_handle,
    zombie_base.try_handle,
    ironblood_farm.try_handle,
    wotb_stats.try_handle,
    weekly_legion_report.try_handle,
    pdf_reader.try_handle,
    ping.try_handle,
    summarize.try_handle,
]


def route(content: str, context: dict | None = None) -> str | dict | None:
    for handler in SKILLS:
        result = handler(content, context)
        if isinstance(result, dict) and result.get('handled'):
            return result
        if result:
            return result
    return None
