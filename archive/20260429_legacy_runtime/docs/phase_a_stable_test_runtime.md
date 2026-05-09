# Phase A 稳定测试态运行方案

## 目标

为 `message_bridge` 提供稳定测试态的 `systemd --user` 托管方案，实现：

- 托管 bridge
- 托管 mock_openclaw
- 固化当前测试配置
- 支持登录后自动拉起
- 使用 journalctl 查看运行日志
- 保留现有 `logs/audit.jsonl` 审计日志

---

## 目录与服务文件

### systemd user service 文件
- `deploy/systemd/openclaw-message-bridge.service`
- `deploy/systemd/openclaw-mock-inbound.service`

### 脚本
- `scripts/install_user_services.sh`
- `scripts/bridge_status.sh`
- `scripts/bridge_restart.sh`
- `scripts/bridge_logs.sh`

---

## 服务约定

### bridge
- 入口：`app.server:app`
- 地址：`127.0.0.1:18910`
- Python：`.venv/bin/python`

### mock_openclaw
- 入口：`mock_openclaw:app`
- 地址：`127.0.0.1:18912`
- Python：`.venv/bin/python`

### 共同设置
- `WorkingDirectory=/home/leon/OpenClawWorkspaces/message_bridge`
- `Restart=always`
- `RestartSec=3`

---

## 安装命令

```bash
cd /home/leon/OpenClawWorkspaces/message_bridge
./scripts/install_user_services.sh
```

---

## 启用与启动命令

### enable
```bash
systemctl --user enable openclaw-mock-inbound.service
systemctl --user enable openclaw-message-bridge.service
```

### start
```bash
systemctl --user start openclaw-mock-inbound.service
systemctl --user start openclaw-message-bridge.service
```

### status
```bash
systemctl --user status openclaw-mock-inbound.service
systemctl --user status openclaw-message-bridge.service
```

或使用：
```bash
/home/leon/OpenClawWorkspaces/message_bridge/scripts/bridge_status.sh
```

### restart
```bash
/home/leon/OpenClawWorkspaces/message_bridge/scripts/bridge_restart.sh
```

### logs
```bash
journalctl --user -u openclaw-mock-inbound.service -f
journalctl --user -u openclaw-message-bridge.service -f
```

或使用：
```bash
/home/leon/OpenClawWorkspaces/message_bridge/scripts/bridge_logs.sh
```

---

## health 验证命令

```bash
curl http://127.0.0.1:18910/health
curl http://127.0.0.1:18912/health
```

bridge 返回：
```json
{"status":"ok"}
```

mock_openclaw 返回：
```json
{"status":"ok"}
```

---

## 开机 / 登录后自动启动

`systemctl --user enable ...` 后，用户会话启动时会自动拉起。

如果你希望在无图形登录时也保持用户服务可运行，可再确认 user linger：

```bash
loginctl show-user "$USER" | grep Linger
```

如需开启：
```bash
sudo loginctl enable-linger "$USER"
```

---

## 注意事项

1. 这是稳定测试态，不切真实 OpenClaw agent。
2. `audit.jsonl` 继续保留在：
   - `/home/leon/OpenClawWorkspaces/message_bridge/logs/audit.jsonl`
3. systemd 日志走 `journalctl`，不再依赖手工前台终端。
4. 不修改现有消息逻辑，只托管运行态。
