# QQAgent cleanup archive manifest

- Archive time: 2026-05-01T12:58:57.557900+00:00
- Archive root: archive/20260501_145857_cleanup
- Files/directories archived: 23

## __pycache__
- Original path: `__pycache__`
- New path: `archive/20260501_145857_cleanup/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/__pycache__' '__pycache__'`

## app/__pycache__
- Original path: `app/__pycache__`
- New path: `archive/20260501_145857_cleanup/app/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/app/__pycache__' 'app/__pycache__'`

## app/adapters/__pycache__
- Original path: `app/adapters/__pycache__`
- New path: `archive/20260501_145857_cleanup/app/adapters/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/app/adapters/__pycache__' 'app/adapters/__pycache__'`

## bridge/__pycache__
- Original path: `bridge/__pycache__`
- New path: `archive/20260501_145857_cleanup/bridge/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/bridge/__pycache__' 'bridge/__pycache__'`

## bridge/adapters/__pycache__
- Original path: `bridge/adapters/__pycache__`
- New path: `archive/20260501_145857_cleanup/bridge/adapters/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/bridge/adapters/__pycache__' 'bridge/adapters/__pycache__'`

## qq_agent_service/__pycache__
- Original path: `qq_agent_service/__pycache__`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/__pycache__' 'qq_agent_service/__pycache__'`

## qq_agent_service/app/__pycache__
- Original path: `qq_agent_service/app/__pycache__`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/app/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/app/__pycache__' 'qq_agent_service/app/__pycache__'`

## qq_agent_service/skills/__pycache__
- Original path: `qq_agent_service/skills/__pycache__`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/skills/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache, runtime will regenerate as needed
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/skills/__pycache__' 'qq_agent_service/skills/__pycache__'`

## qq_agent_workspace/skills/__pycache__
- Original path: `qq_agent_workspace/skills/__pycache__`
- New path: `archive/20260501_145857_cleanup/qq_agent_workspace/skills/__pycache__`
- Category: `pycache_build`
- Reason: Python bytecode cache under non-production workspace copy
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_workspace/skills/__pycache__' 'qq_agent_workspace/skills/__pycache__'`

## config/bridge.yaml.bak
- Original path: `config/bridge.yaml.bak`
- New path: `archive/20260501_145857_cleanup/config/bridge.yaml.bak`
- Category: `backup_files`
- Reason: Backup file, not referenced by active runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/config/bridge.yaml.bak' 'config/bridge.yaml.bak'`

## config/adapters/napcat.yaml.bak
- Original path: `config/adapters/napcat.yaml.bak`
- New path: `archive/20260501_145857_cleanup/config/adapters/napcat.yaml.bak`
- Category: `backup_files`
- Reason: Backup file, not referenced by active runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/config/adapters/napcat.yaml.bak' 'config/adapters/napcat.yaml.bak'`

## logs/mock_napcat.jsonl
- Original path: `logs/mock_napcat.jsonl`
- New path: `archive/20260501_145857_cleanup/logs/mock_napcat.jsonl`
- Category: `mock_test`
- Reason: Mock NapCat log from old test flow, not used by production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/logs/mock_napcat.jsonl' 'logs/mock_napcat.jsonl'`

## logs/mock_napcat.out
- Original path: `logs/mock_napcat.out`
- New path: `archive/20260501_145857_cleanup/logs/mock_napcat.out`
- Category: `mock_test`
- Reason: Mock NapCat output log from old test flow, not used by production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/logs/mock_napcat.out' 'logs/mock_napcat.out'`

## logs/mock_openclaw.jsonl
- Original path: `logs/mock_openclaw.jsonl`
- New path: `archive/20260501_145857_cleanup/logs/mock_openclaw.jsonl`
- Category: `mock_test`
- Reason: Mock OpenClaw log from old test flow, not used by production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/logs/mock_openclaw.jsonl' 'logs/mock_openclaw.jsonl'`

## logs/mock_openclaw.out
- Original path: `logs/mock_openclaw.out`
- New path: `archive/20260501_145857_cleanup/logs/mock_openclaw.out`
- Category: `mock_test`
- Reason: Mock OpenClaw output log from old test flow, not used by production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/logs/mock_openclaw.out' 'logs/mock_openclaw.out'`

## logs/mock_openclaw_server.log
- Original path: `logs/mock_openclaw_server.log`
- New path: `archive/20260501_145857_cleanup/logs/mock_openclaw_server.log`
- Category: `mock_test`
- Reason: Mock OpenClaw server log from old test flow, not used by production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/logs/mock_openclaw_server.log' 'logs/mock_openclaw_server.log'`

## state/mock_napcat.pid
- Original path: `state/mock_napcat.pid`
- New path: `archive/20260501_145857_cleanup/state/mock_napcat.pid`
- Category: `mock_test`
- Reason: PID file for old mock service, not part of current production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/state/mock_napcat.pid' 'state/mock_napcat.pid'`

## state/mock_openclaw.pid
- Original path: `state/mock_openclaw.pid`
- New path: `archive/20260501_145857_cleanup/state/mock_openclaw.pid`
- Category: `mock_test`
- Reason: PID file for old mock service, not part of current production runtime
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/state/mock_openclaw.pid' 'state/mock_openclaw.pid'`

## qq_agent_service/state/weekly_reports_sim_inputs
- Original path: `qq_agent_service/state/weekly_reports_sim_inputs`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_sim_inputs`
- Category: `old_weekly_report_debug`
- Reason: Old simulation inputs, separate from active weekly_reports state
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_sim_inputs' 'qq_agent_service/state/weekly_reports_sim_inputs'`

## qq_agent_service/state/weekly_reports_sim_inputs2
- Original path: `qq_agent_service/state/weekly_reports_sim_inputs2`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_sim_inputs2`
- Category: `old_weekly_report_debug`
- Reason: Old simulation inputs, separate from active weekly_reports state
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_sim_inputs2' 'qq_agent_service/state/weekly_reports_sim_inputs2'`

## qq_agent_service/state/weekly_reports_sim_inputs3
- Original path: `qq_agent_service/state/weekly_reports_sim_inputs3`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_sim_inputs3`
- Category: `old_weekly_report_debug`
- Reason: Old simulation inputs, separate from active weekly_reports state
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_sim_inputs3' 'qq_agent_service/state/weekly_reports_sim_inputs3'`

## qq_agent_service/state/weekly_reports_urltest
- Original path: `qq_agent_service/state/weekly_reports_urltest`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_urltest`
- Category: `old_weekly_report_debug`
- Reason: URL source test artifact, separate from active weekly_reports state
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_urltest' 'qq_agent_service/state/weekly_reports_urltest'`

## qq_agent_service/state/weekly_reports_test_inputs
- Original path: `qq_agent_service/state/weekly_reports_test_inputs`
- New path: `archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_test_inputs`
- Category: `old_weekly_report_debug`
- Reason: Large historical OCR debug corpus, separate from active weekly_reports state
- Recoverable: yes
- Restore command: `mv 'archive/20260501_145857_cleanup/qq_agent_service/state/weekly_reports_test_inputs' 'qq_agent_service/state/weekly_reports_test_inputs'`
