# CUTOVER_NOTES

- date: 2026-05-01T09:06:27+02:00
- archive_dir: /home/leon/OpenClawWorkspaces/QQAgent/archive/cutover_20260501_090627
- observed_pre_state:
  - 18915 already serving qqagent-unified
  - 18910 already serving qqagent-unified
  - openclaw-message-bridge.service inactive
  - legacy 18913 listener absent before this run
- goal:
  - finalize unified production by switching shared config out of dry-run
  - keep rollback path via archived service files and configs

## rollback commands

```bash
systemctl --user stop qqagent.service || true
cp "/home/leon/OpenClawWorkspaces/QQAgent/archive/cutover_20260501_090627/qqagent.service.current" ~/.config/systemd/user/qqagent.service
cp "/home/leon/OpenClawWorkspaces/QQAgent/archive/cutover_20260501_090627/openclaw-message-bridge.service.current" ~/.config/systemd/user/openclaw-message-bridge.service
cp "/home/leon/OpenClawWorkspaces/QQAgent/archive/cutover_20260501_090627/qqagent.yaml.current" /home/leon/OpenClawWorkspaces/QQAgent/config/qqagent.yaml
systemctl --user daemon-reload
systemctl --user start openclaw-message-bridge.service
systemctl --user start qqagent.service
curl http://127.0.0.1:18910/health
curl http://127.0.0.1:18913/health
```
