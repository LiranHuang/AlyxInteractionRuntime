# QQA Admin Web

## Surfaces

- `/admin` — canonical Stage 8 schema-driven plugin control plane.
- `/admin/console` — compatibility redirect to `/admin`.
- `/admin/api/*` — local, token-gated operator APIs.

The console is served by app/main.py, while behavior and persistence live in
qq_agent_service/app/admin_console.py. Static assets live under admin_ui/;
the page is not embedded in Python.

## Authentication and exposure

All data and mutation APIs call the canonical ensure_admin_request() guard.
The guard enforces:

- admin feature enabled;
- configured admin token;
- local-only/allowed-host policy;
- bearer or admin-token header authentication.

The browser keeps the entered token in sessionStorage; it is not written to
plugin config, preferences, logs, or page assets.

## Runtime dashboard

The console reports:

- QQA service and active plugin count;
- worker and persistent OpenClaw/QQMA backend status;
- Snowluma/NapCat API readiness and account;
- configured/enabled/schema-driven plugin counts;
- recent ingress, plugin, QQMA, NapCat, and outbound events;
- bounded average/max latency by pipeline node.

Event rows intentionally omit message bodies and credentials.

## Plugin management

The plugin list is built from `qq_agent_service/config/plugins.yaml`. A plugin
may expose `admin_schema()` with settings, status, actions, featured-page
metadata, and resources. The UI renders those schemas dynamically; core does
not hardcode plugin settings pages. WOTB, Niuniu, and Arsenal currently publish
featured workspaces. Arsenal's resource schema exposes token-gated catalog
create/update/delete controls without adding plugin-name branches to the UI.

Mutations:

- accept only schema-declared settings;
- validate types, options, ranges, and group lists;
- update the canonical plugin YAML atomically;
- reset the process-local plugin runtime after a successful write;
- emit an audit event with plugin and changed keys, never values.

Actions must be declared by the plugin schema and implemented by
`admin_action()`. Action forms are generated from schema fields and validate
types, options, ranges, required presence, and non-empty required values before
dispatch. Dangerous actions require explicit browser confirmation. Requests
and outcomes are audited without parameter values. Missing handlers fail closed
at the API and are suppressed from the rendered catalog.

Microsoft Edge browser acceptance covers desktop and 390x844 responsive views.

## Preferences

The default is the light futuristic theme. Theme (light, dark, or system),
accent color, density, and panel visibility are stored in
`qq_agent_service/state/admin_ui/preferences.json`. They contain no secrets.

## Rollback

The previous inline `/admin` page is no longer live or retained in
`app/main.py`. Roll back the Stage 8 frontend and route changes together from
version control; do not expose two competing admin pages. Plugin runtime
behavior and the token-gated APIs remain independent of the static page.
