from skills import all_members_counter, deer_checkin, group_card_audit, group_level, image_source_test, join_request_admin, memory_capture, memory_cleanup, pdf_reader, ping, random_reply_admin, summarize, tank_stats, team_match, weekly_legion_report, wotb_stats

SKILLS = [
    memory_cleanup.try_handle,
    memory_capture.try_handle,
    image_source_test.try_handle,
    all_members_counter.try_handle,
    team_match.try_handle,
    tank_stats.try_handle,
    random_reply_admin.try_handle,
    join_request_admin.try_handle,
    group_card_audit.try_handle,
    group_level.try_handle,
    deer_checkin.try_handle,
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
