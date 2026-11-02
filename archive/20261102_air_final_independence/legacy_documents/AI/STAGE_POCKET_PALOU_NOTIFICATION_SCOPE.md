# Pocket Palou Group Scope

- Status: completed
- Base revision: `b921afde20b208e2e50cc10eef836a8e20ce8720`
- Supersedes: the mistaken dual-list notification scope recorded here previously.
- Goal: `pocket_palou` is the sole group-membership and feature authority for both Pocket Palou gameplay and every Pocket Palou notification.
- Targets: groups `1138387946` and `572532390` have `pocket_palou: false`; neither receives gym-success, legendary, or work-completion messages or can use Pocket Palou commands.
- Canonical runtime path: gym-success and legendary announcements target only `get_groups_for_feature(FEATURE_NAME)`; work completion directly verifies `is_feature_enabled(group_id, FEATURE_NAME)` before sending saved-group work results.
- Forbidden substitute: a notification-only feature/key/helper, a second target list, or any unrelated group configuration change.
- Acceptance: both targets are absent from `get_groups_for_feature('pocket_palou')`; an enabled control group remains eligible for gameplay and all three notification paths; focused tests prove the removed authority has no runtime symbol or config key.
- Verification: `python3 -m pytest -q scripts/test_runtime_group_config.py scripts/test_pocket_palou.py` passes (58 tests); the runtime config probe confirms both targets are disabled and absent while control group `111840729` remains enabled and present.
- Lifecycle: retain this stage anchor as the single-authority scope record after verification and canonical commit.
