# Meme Learning Plugin

Top-level AIR plugin for meme candidate capture, pending evidence retention, feedback scoring, lifecycle controls, and persona snippet rendering.

## Boundary

Canonical runtime: `plugins.meme_learning.runtime`.

This plugin owns the AIR-side meme learning runtime:

- candidate storage
- incomplete discovery evidence
- candidate activation/promotion/retirement/quarantine
- feedback score recording
- `PERSONA_MEMES.md` rendering for prompt/persona consumption
- admin schema for future frontend management

It does not own QQ transport, generic sticker delivery, LLM reply generation, or unrelated memory recall.

## Runtime Actions

The internal action endpoint is compatible with the OpenClaw `leon_meme_action` tool:

```text
POST /internal/leon-meme-action
```

Supported actions:

- `upsert_candidates`
- `record_pending_evidence`
- `list`
- `activate`
- `promote`
- `retire`
- `quarantine`
- `record_feedback`

Mutating actions require Leon's owner user id in `actor_user_id`.

## State

State belongs under:

```text
alyx_interaction_runtime/state/plugins/meme_learning/
```

No live chat logs, tokens, or private external state should be committed.
