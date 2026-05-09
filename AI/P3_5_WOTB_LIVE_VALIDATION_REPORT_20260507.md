# P3.5 WOTB Live Validation + Regression Guard Report (2026-05-07)

## Scope

Branch: `cleanup/qqa-qqma-slimdown`

Goal: validate the unified WOTB query / bind candidate flow after the P3.2 + P3.4 + API-only follow-up, without doing unrelated feature work and without writing a real binding.

## Runtime state used for validation

Validated against the currently running post-restart processes observed on **2026-05-07 17:21 Europe/Berlin**:

- `qqagent.service` -> `uvicorn app.main:app --host 0.0.0.0 --port 18910`
- `qqagent-worker.service` -> `openclaw_gateway_worker_server.js`

Observed process start times at validation time:

- Python runtime PID `39440`, started `17:21`
- Worker PID `39439`, started `17:21`

## Validation method

I used two layers, intentionally separated:

1. **Post-restart log evidence from `qq_agent_service/logs/qqagent.log`**
   - used wherever there was already authoritative runtime proof
   - also captured fresh post-restart WOTB traces from the current code path

2. **Zero-outbound dry-run through `qq_agent_service.skills.wotb_stats.try_handle(...)` with state rollback**
   - used to cover the exact command matrix safely
   - no real QQ outbound
   - no real binding persisted
   - temporary state was restored after each probe

Important path truth confirmed during P3.5:

- active bind store: `/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb/bindings.json`
- active pending bind store: `/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb/pending_bindings.json`
- repo-local `qq_agent_service/state/wotb/pending_bindings.json` is **not** the active pending-bind truth after storage migration

## Commands validated

### 1) `查战绩 MEME____`

**Fresh post-restart log proof**

- `qq_agent_service/logs/qqagent.log:612295` -> `wotb_player_resolve_success`
  - `query_raw: "MEME____"`
  - `selected_nickname: "MEME___"`
  - `selected_server: "asia"`
- `qq_agent_service/logs/qqagent.log:612341` -> `wotb_account_candidates_resolved`
  - `query_canonical: "MEME"`
  - `context: "stats_query"`
  - hydrated top candidates include battles/winrate

**Dry-run reply**

```text
找到多个 MEME____ 账号喵，请带服务器查询：
1. MEME___ / ASIA / 3,921 场 / 62.6%
2. MEMES_ARE_FUNNY / ASIA / 20,165 场 / 54.8%
3. memek_longgar / ASIA / 17,762 场 / 53.5%
4. Meme_enjoyers / ASIA / 7,216 场 / 48.4%
5. meme12 / RU / 58 场 / 58.6%
```

**Conclusion**

- unified resolver: **yes**
- canonicalization `MEME____ -> MEME`: **yes**
- hydrated candidates: **yes**
- `请带服务器查询`: **still appears here, but this is expected for the no-region form**

---

### 2) `查战绩 MEME____ ASIA`

**Fresh post-restart log proof**

- `qq_agent_service/logs/qqagent.log:612344` -> `wotb_player_query_parsed`
  - `query: "MEME____"`
  - `server: "asia"`
- `qq_agent_service/logs/qqagent.log:612383` -> `wotb_account_candidates_resolved`
  - `query_canonical: "MEME"`
  - `preferred_region: "asia"`
  - `candidate_count: 4`
  - all listed top candidates are `region: "asia"`
- `qq_agent_service/logs/qqagent.log:612361`, `612367`, `612372`, `612379`
  - `wotb_query_transport_mode`
  - `mode: "api_only"`
  - `frontend_enabled: false`

**Dry-run reply**

```text
ASIA 仍有多个 MEME____ 候选喵：
1. MEME___ / ASIA / 3,921 场 / 62.6%
2. MEMES_ARE_FUNNY / ASIA / 20,165 场 / 54.8%
3. memek_longgar / ASIA / 17,762 场 / 53.5%
4. Meme_enjoyers / ASIA / 7,216 场 / 48.4%

请回复“查战绩第1个”继续，或发送“查战绩 MEME____ ASIA 第1个”。
```

**Conclusion**

- unified resolver: **yes**
- region filter: **yes, ASIA-only subset**
- hydrated candidates: **yes**
- invalid prompt `请带服务器查询`: **not present**

---

### 3) `查战绩 MEME_ ASIA`

**Fresh post-restart log proof**

- `qq_agent_service/logs/qqagent.log:612386` -> parsed as `query: "MEME_"`, `server: "asia"`
- `qq_agent_service/logs/qqagent.log:612430` -> `wotb_account_candidates_resolved`
  - `query_canonical: "MEME"`
  - `preferred_region: "asia"`
  - `candidate_count: 7`
  - top candidates all ASIA
  - hydrated stats present (`battles`, `winrate`)
- transport logs `612401`, `612408`, `612414`, `612419`, `612426`
  - all `api_only`

**Dry-run reply**

```text
ASIA 仍有多个 MEME_ 候选喵：
1. MEME___ / ASIA / 3,921 场 / 62.6%
2. memek_longgar / ASIA / 17,762 场 / 53.5%
3. MEME_283 / ASIA / 1,527 场 / 65.1%
4. MEME_FV183 / ASIA / 938 场 / 70.0%
5. Meme_Miles / ASIA / 70 场 / 60.0%
```

**Conclusion**

- unified resolver: **yes**
- canonicalization to `MEME`: **yes**
- region filter: **yes**
- hydrated candidates: **yes**
- invalid prompt `请带服务器查询`: **not present**

---

### 4) `查战绩 MEME ASIA`

**Fresh post-restart log proof**

- `qq_agent_service/logs/qqagent.log:612433` -> parsed as `query: "MEME"`, `server: "asia"`
- `qq_agent_service/logs/qqagent.log:612458` -> `wotb_account_candidates_resolved`
  - `candidate_count: 3`
  - all candidates ASIA
  - hydrated stats present

**Dry-run reply**

```text
ASIA 仍有多个 MEME 候选喵：
1. MEMES_ARE_FUNNY / ASIA / 20,165 场 / 54.8%
2. memek_longgar / ASIA / 17,762 场 / 53.5%
3. Meme_enjoyers / ASIA / 7,216 场 / 48.4%
```

**Conclusion**

- unified resolver: **yes**
- region filter: **yes**
- hydrated candidates: **yes**
- invalid prompt `请带服务器查询`: **not present**

---

### 5) `绑定账号 MEME___`

**Fresh post-restart log proof**

- `qq_agent_service/logs/qqagent.log:612128` -> `wotb_account_candidates_resolved`
  - `context: "self_bind"`
  - top candidate `MEME___ / ASIA / 3921 / 62.586%`
  - no binding success event emitted during this validation

**Dry-run reply**

```text
找到多个候选喵：
1. MEME___ / ASIA / 3,921 场 / 62.6%
2. MEMES_ARE_FUNNY / ASIA / 20,165 场 / 54.8%
3. memek_longgar / ASIA / 17,762 场 / 53.5%
4. Meme_enjoyers / ASIA / 7,216 场 / 48.4%
5. meme12 / RU / 58 场 / 58.6%

请回复“绑定第1个”或“绑定 ASIA”继续喵。
```

**Conclusion**

- self-bind candidate flow: **works**
- candidate list is hydrated: **yes**
- this validation **did not finalize a bind**

---

### 6) `代绑账号 @用户 MEME___`

**Fresh post-restart log proof**

- `qq_agent_service/logs/qqagent.log:612464` -> `wotb_delegate_bind_route_claimed`
- `qq_agent_service/logs/qqagent.log:612465` -> `wotb_delegate_bind_requested`
- `qq_agent_service/logs/qqagent.log:612533` -> `wotb_account_candidates_resolved`
  - `context: "proxy_bind"`
  - hydrated candidate list present
- `qq_agent_service/logs/qqagent.log:612534` -> `wotb_delegate_bind_candidates_created`
  - pending delegate confirmation created

**Dry-run reply**

```text
找到多个候选喵：
1. MEME___ / ASIA / 3,921 场 / 62.6%
2. MEMES_ARE_FUNNY / ASIA / 20,165 场 / 54.8%
3. memek_longgar / ASIA / 17,762 场 / 53.5%
4. Meme_enjoyers / ASIA / 7,216 场 / 48.4%
5. meme12 / RU / 58 场 / 58.6%

请回复“代绑第1个”或“代绑 ASIA”继续喵。
```

**Conclusion**

- proxy-bind candidate flow: **works**
- pending confirmation creation: **works**
- this validation **did not finalize a bind**

---

### 7) `代绑第1个`

Because confirming `代绑第1个` as the original operator would write a binding, I validated this safely by:

1. seeding the **real active** pending store path
   - `/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb/pending_bindings.json`
2. seeding a harmless temporary existing binding for a fake actor to bypass unbound-chat fallback
3. invoking the exact selection text `代绑第1个`
4. verifying both pending and bindings files remained byte-for-byte unchanged after the call

**Dry-run result**

```text
只有发起代绑的人可以选择候选喵。
```

**State invariants verified**

- pending file path hit: **yes**
- pending file changed during this probe: **no**
- bindings file changed during this probe: **no**
- permission boundary widened: **no**

**Conclusion**

- `代绑第1个` can hit the active pending-bind store
- non-initiator selection is still blocked correctly
- this probe **did not write a real binding**

## 0-battle fake candidate check

### Current post-restart result

In the fresh post-restart traces generated during this validation, I did **not** observe a `battles: 0` candidate inside the surfaced top candidate blocks for:

- `MEME____`
- `MEME____ ASIA`
- `MEME_ ASIA`
- `MEME ASIA`
- `绑定账号 MEME___`
- `代绑账号 @用户 MEME___`

Notably, the fresh logs now show:

- `MEME____` top candidate -> `MEME___ / ASIA / 3921 / 62.586%`
- `MEME_ ASIA` top list -> all hydrated nonzero top-5 candidates
- `MEME ASIA` top list -> all hydrated nonzero candidates

### Historical note

Earlier pre-current-run dry-run lines in the log did still show a `0`-battle candidate in some lower-ranked result sets. I did **not** see that reproduce in the fresh post-restart validation traces above.

So the honest conclusion is:

- **fresh P3.5 post-restart validation:** no reproduced surfaced `0`-battle fake-candidate issue
- **historical logs:** older traces had shown it before

## Region filter check

Result: **pass**

For region-specified stats queries, the fresh post-restart `wotb_account_candidates_resolved` events show only ASIA candidates in the surfaced result sets:

- `MEME____ ASIA` -> 4 ASIA candidates
- `MEME_ ASIA` -> 7 ASIA candidates
- `MEME ASIA` -> 3 ASIA candidates

## Hydrated candidate check

Result: **pass**

Fresh post-restart surfaced candidates include hydrated:

- `battles`
- `winrate`

and the query transport mode logs are consistently:

- `mode: "api_only"`
- `frontend_enabled: false`

## Invalid prompt check: `请带服务器查询`

Result: **partially expected, not a current bug**

- For **no-region** `查战绩 MEME____`, the prompt still appears and is appropriate.
- For region-specified queries:
  - `查战绩 MEME____ ASIA`
  - `查战绩 MEME_ ASIA`
  - `查战绩 MEME ASIA`

  the bad old behavior did **not** reproduce. They now return region-specific multi-candidate replies instead.

## Real binding write check

Result: **no real binding was written by this P3.5 validation**

What I deliberately avoided:

- no live QQ outbound confirmation step
- no real `代绑第1个` success path as the original operator
- no `wotb_delegate_bind_success` event generated during this validation
- no persisted binding-file mutation kept after dry-run probes

## Permission-boundary check

Result: **pass**

Observed / verified:

- `代绑账号 @用户 MEME___` still goes through proxy-bind routing and pending creation, not direct unsafe bind
- `代绑第1个` remains restricted to the original initiator in the tested pending-hit scenario
- no evidence that auto-bind or delegate-bind permissions were widened during this round

## New bugs found

### 1) Not a functional blocker, but an operational gotcha remains

The live pending-bind truth is the migrated path:

- `/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb/pending_bindings.json`

not the repo-local `qq_agent_service/state/wotb/pending_bindings.json`.

This is important for future debugging because checking the repo-local file alone can produce a false negative.

### 2) No fresh reproduced P3.5 functional regression in the unified query flow

I did **not** reproduce a fresh unified-resolver / region-filter / hydrated-candidate regression in the current post-restart traces.

## Minimal regression guard / dry-run snippet

I did not introduce a new test framework. The minimal reusable check is:

```python
from qq_agent_service.skills import wotb_stats

# exact token coverage
assert wotb_stats._extract_selection_token('查战绩第1个') == '1'
assert wotb_stats._extract_selection_token('代绑第1个') == '1'
assert wotb_stats._extract_selection_token('代绑第１个') == '1'

# direct dry-run checks for exact commands
ctx = {
    'scene': 'private',
    'user_id': 'u1',
    'group_id': '',
    'display_name': 'tester',
    'sender_card': 'tester',
    'nickname': 'tester',
    'message_segments': [],
    'raw_text': '',
    'message_id': '',
    'timestamp': '',
    'dry_run': True,
}

print(wotb_stats.try_handle('查战绩 MEME____ ASIA', {**ctx, 'content': '查战绩 MEME____ ASIA'}))
print(wotb_stats.try_handle('查战绩 MEME_ ASIA', {**ctx, 'content': '查战绩 MEME_ ASIA'}))
```

For the pending-confirmation safety case, the safest guard is the state-rollback probe used above:

- seed active pending path
- call exact `代绑第1个`
- assert pending file unchanged when actor is not the original operator
- assert bindings file unchanged

## Final verdict

### Passes

- unified resolver used for the validated query path
- `MEME____` canonicalizes to a reasonable canonical query (`MEME`)
- ASIA filter is effective for region-specified stats queries
- hydrated candidate stats are present in surfaced replies
- region-specified queries no longer emit the old invalid `请带服务器查询` behavior
- proxy-bind pending creation works
- pending confirmation selection remains permission-bounded
- no real binding was written during validation

### Remaining caution

- keep distinguishing between the no-region prompt and the old bad region-specified prompt
- keep using the migrated pending/bind paths as runtime truth

## Next recommendation

P3.5 is good enough to close from the WOTB unified query-flow side.

Recommended next move:

1. treat **P3.5 as passed with honest caveat: delegate confirm was safety-validated, not success-executed against a real target**
2. if Leon wants one more narrow check later, do a fully isolated fake-user success-path harness for `代绑第1个` with full state rollback
3. then move to **P4: NapCat -> Bridge -> QQAgent -> QQMA latency optimization**
