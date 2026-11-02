# Postmortem: WoT Blitz News Watcher External Timer Mistake (2026-06-01)

## Summary

The WoT Blitz official-news watcher was first implemented as an external user systemd timer/service (`wotb-news-watch.timer` + `wotb-news-watch.service`). That achieved a quick working result, but it violated the clean-direct-fix principle by creating a second runtime owner for QQA behavior.

## What went wrong

- The requested behavior was a QQA capability: listen for official WoT Blitz news, pass it to QQMA for confidence/translation, and forward through QQA/NapCat.
- I implemented the polling lifecycle outside `qqagent.service`, even though QQA already has startup/shutdown lifecycle hooks and existing background loops.
- This split ownership across:
  - `qqagent.service` for QQA inbound/outbound;
  - `qqagent-worker.service` for QQMA;
  - `wotb-news-watch.timer` for news polling.
- That made deployment/health harder to reason about and introduced an extra place that could be forgotten, disabled, or drift from QQA config.

## Root cause

I optimized for fast validation instead of first identifying the canonical runtime owner. The clean path should have been: keep the watcher business logic in `qq_agent_service/app/wotb_news_watcher.py`, but start/stop its polling loop from QQA's `app/main.py` lifecycle.

## Corrected main path

- `qqagent.service` now owns the news-listening lifecycle.
- `app/main.py` starts a daemon thread named `wotb-news-watch` on FastAPI startup when `wotb_news.enabled` is true.
- Shutdown sets the watcher stop event.
- `qq_agent_service/app/wotb_news_watcher.py` remains the single business module for fetch/dedupe/QQMA review/translation/outbound delivery/essence marking.
- External timer/service files were removed and disabled.

## Removed obsolete path

- Deleted `deploy/systemd/wotb-news-watch.service`.
- Deleted `deploy/systemd/wotb-news-watch.timer`.
- Deleted obsolete manual runner `scripts/wotb_news_watch.py`.
- Removed installed user systemd units and timer symlink from `~/.config/systemd/user/`.
- Verified `systemctl --user list-timers --all wotb-news-watch.timer` reports 0 timers.

## Prevention / skill improvement proposal

For future clean-direct-fix work involving runtime behavior:

1. **Runtime owner gate**: before adding a service/timer/cron, explicitly name the existing runtime owner. If one exists, integrate there unless the user asks for isolation.
2. **No second lifecycle by default**: external timers/services require a justification: different privilege boundary, exact scheduling need, failure isolation requested by user, or no existing lifecycle hook.
3. **Obsolete path removal gate**: if a temporary external runner was used for validation, it must be disabled and removed before claiming completion.
4. **Verification must include lifecycle state**: final checks must prove the canonical service owns the behavior and the obsolete timer/service is absent.
5. **Skill text addition**: add to clean-direct-fix guidance: "For daemon/runtime features, do not create a parallel scheduler/service when the main daemon already has lifecycle hooks; make the daemon own the feature, and delete external runners after validation."
