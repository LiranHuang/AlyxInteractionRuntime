# Pocket Palou Group Scope

- Status: completed
- Base revision: `0a74e3fb7e013be14a2f41da7f6dd2c3a0897b23`
- Supersedes: the mistaken dual-list notification scope recorded here previously.
- Goal: `pocket_palou` is the sole group-membership and feature authority for both Pocket Palou gameplay and every Pocket Palou notification.
- Target: group `1138387946` has `pocket_palou: false`; it receives no gym-success, legendary, or work-completion messages and cannot use Pocket Palou commands.
- Canonical runtime path: gym-success and legendary announcements target only `get_groups_for_feature(FEATURE_NAME)`; work completion directly verifies `is_feature_enabled(group_id, FEATURE_NAME)` before sending saved-group work results.
- Forbidden substitute: a notification-only feature/key/helper, a second target list, or any unrelated group configuration change.
- Acceptance: the target is absent from `get_groups_for_feature('pocket_palou')`; an enabled control group remains eligible for gameplay and all three notification paths; focused tests prove the removed authority has no runtime symbol or config key.
- Verification: `python3 -m pytest -q scripts/test_runtime_group_config.py scripts/test_pocket_palou.py` passes (58 tests); the runtime config probe confirms the target is disabled and absent while control group `111840729` remains enabled and present.
- Lifecycle: retain this stage anchor as the single-authority scope record after verification and canonical commit.
