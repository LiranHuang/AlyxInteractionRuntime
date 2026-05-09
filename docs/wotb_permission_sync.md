# WOTB Permission Sync

## 唯一入口

`qq_agent_service/app/wotb_binding.py`

- `sync_permissions_from_wotb_profile(...)` 是唯一权限同步入口。
- `_auto_grant_role_after_bind(...)` 仅作为 thin wrapper，内部直接转发到上面函数。

## 触发场景

- 绑定成功（source=`wotb_bind`）
- 查询绑定用户战绩（source=`query_bound_binding`）
- 强制刷新（source=`force_refresh`）
- 通过查询命中已绑定目标用户（source=`target_user_stats`）

## Role 映射

- `commander / clan commander / leader / owner / commander_1` -> `leader`
- `executive officer / deputy commander / deputy / vice commander / executive_officer` -> `deputy`
- `private / recruit / member / soldier / unknown` -> 不授予管理权限

## Guard 规则

- 仅 `wotb_identity.managed_clan_tags` 内军团允许自动授权。
- 外部军团只记录日志，不授权。
- 不自动降级：`leader` 不会被 `deputy` 覆盖。
- `leader/deputy -> member/private` 仅记录 `revocation_candidate`，不自动撤权。
- `system_master` 不受 WOTB 职位覆盖。

## 日志事件（统一主线）

- `wotb_permission_sync_started`
- `wotb_permission_sync_profile_role_detected`
- `wotb_permission_sync_grant_leader`
- `wotb_permission_sync_grant_deputy`
- `wotb_permission_sync_upgrade_deputy_to_leader`
- `wotb_permission_sync_downgrade_skipped`
- `wotb_permission_sync_revocation_candidate`
- `wotb_permission_sync_not_managed_clan`
- `wotb_permission_sync_noop`
- `wotb_permission_sync_user_profile_updated`
- `wotb_permission_sync_failed`

## 废弃说明

`wotb_role_detect*` 旧事件主线已废弃，不再作为权限同步运行链路。
