# Stage: Affinity impression display top 10

- Objective: change the 我的好感度 relationship card 【印象】 display from the first 5 ranked visible impressions to the first 10.
- Canonical repository: /mnt/d/OpenClawWorkspaces/QQAgent, branch main.
- Admitted base: f7fbc0f6bf7b440b1ac5a9ee57c97338896666c8.
- Single writer: this task in /mnt/d/OpenClawWorkspaces/.worktrees/qqagent-affinity-impressions-top10 on feature/affinity-impressions-top10.
- Allowed paths: qq_agent_service/app/user_profile_service.py, scripts/test_user_profile_impressions.py, this anchor.
- Non-goals: ranking, filtering, profile schema, persistence, card fields, and unrelated runtime behavior remain unchanged.
- Acceptance: regression test proves ten ordered impressions are shown and the eleventh is omitted; focused affinity tests pass; independent verifier PASS; merged canonical tree is clean and deployed through WSL systemd owner.
