# QQAgent Group Registry

## Runtime single source of truth

- **Runtime primary config:** `QQAgent/qq_agent_service/config/config.yaml`
- **Legacy root config:** the deleted `config/qqagent.yaml` was a historical mirror; archive snapshots are not runtime configuration.

Runtime code should load config via `qq_agent_service.app.config_service`.

## Registry shape

```yaml
groups:
  registry:
    "1072756612":
      name: "测试群"
      type: "test"
      enabled: true
      features:
        chat: true
        wotb: true
        wotb_compare: true
        wotb_clan_search: true
        chat_gate: true
        group_card_audit: true
        team_match: true
        all_members_counter: true
        group_level: true
        weekly_report: true
        join_request_auto_approve: true
        random_reply: false
        local_docs: true
```

## Group gate rules

- Unknown group: default `false`.
- `is_group_enabled(group_id)` is base group enable check.
- `is_feature_enabled(group_id, feature)` is the only feature gate entry.
- `acl.allowed_groups` is the single base group-message allow list for both inbound reception and outbound delivery; it is not a business-feature allow list.
- `group_message_access_decision(group_id)` is the only runtime decision owner for that ingress/egress rule.
- Feature flags may restrict their own business capability, but must not become a second base message-delivery allow list.

## Add a new official group

1. Add the group id once to `qq_agent_service/config/config.yaml` -> `acl.allowed_groups` to enable base message reception and delivery.
2. Add `groups.registry` metadata and feature flags only for the business capabilities that group needs.
3. Keep new features conservative (default false) until validated.
4. Restart services.

## Enable feature for an existing group

Set the group feature flag under `groups.registry.<group_id>.features.<feature>`.

## Keep root config in sync (optional)

If needed, sync root template/mirror manually or by script. Do not let runtime mixed-read root+runtime configs.

## No hardcoded production group ids

Do not hardcode production group ids in app/skill gate logic.
Group ids should live in runtime config (and docs/tests if needed).
