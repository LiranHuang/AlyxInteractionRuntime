# Alyx Runtime release bundle

This directory is the future public-release boundary for **Alyx Runtime**. Its
first component is a dry-run-only planner: it validates one inbound platform
and one LLM integration against `capabilities.yaml`, then renders a secret-free
plan and environment template into a caller-provided directory.

It does not contact providers, log in, install packages, change systemd units,
restart services, or mutate GitHub. It also does not read current QQAgent
production configuration.

Each plan now also renders `alyx-runtime.runtime-config.yaml`: a secret-free,
path-neutral external configuration candidate referenced by the rendered
environment file. It is deliberately **not** a bootable service configuration.
The future installer must supply the selected adapter, bridge, credentials,
explicit ACL policy, plugin manifest, and service environment. In particular,
do not point a running production process at this file merely because it
parses: `ALYX_RUNTIME_CONFIG_PATH` replaces the whole runtime YAML rather than
merging with the production configuration.

## Capability status

| Inbound | Status | Production deployment |
| --- | --- | --- |
| SnowLuma | Implemented baseline | Yes, after the production installer slice is implemented |
| NapCat | Planned | No; a dedicated OneBot contract and adapter are still required |

| LLM integration | Persona policy | Status | Production deployment |
| --- | --- | --- | --- |
| OpenClaw | Native persona | Implemented baseline | Yes, after the production installer slice is implemented |
| Codex | Native persona | Experimental | No; Codex app-server must not be used as a production transport |
| DeepSeek harness | Injected persona | Planned | No |
| WorkBuddy | Native persona | Planned | No |
| Generic API | Injected persona | Planned | No |

An injected-persona adapter must persist the user-selected persona document at
the rendered `ALYX_RUNTIME_PERSONA_PATH` and attach it to every provider
request. Native-persona integrations own that lifecycle themselves, so the
runtime must not inject a second persona.

## Dry-run plan

```bash
python release/alyx-runtime/alyx_release.py \
  --inbound snowluma \
  --llm openclaw \
  --output-root /tmp/alyx-runtime-plan
```

For planning an API-backed path with a custom persona location:

```bash
python release/alyx-runtime/alyx_release.py \
  --inbound napcat \
  --llm generic_api \
  --persona-path state/persona/assistant.md \
  --output-root /tmp/alyx-runtime-plan
```

The second command is a planning artifact, not deployment: the plan records
the required integration work and refuses `--mode deploy` until the selected
capabilities have real adapters and acceptance evidence.
