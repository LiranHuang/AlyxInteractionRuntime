# CUTOVER_NOTES

- time: 2026-05-01T01:14:56+02:00
- old services: openclaw-message-bridge.service, qqagent.service(legacy)
- new service: qqagent.service (QQAgent unified @18910)
- rollback: stop qqagent.service; start openclaw-message-bridge.service; start qqagent.service(legacy); verify 18910/18913
