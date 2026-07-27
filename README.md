# Message Bridge + QQAgent

> 注意：本文档仅作项目入口说明。当前运行真源优先级是：`qq_agent_service/config/config.yaml` > 当前代码 > 专题文档 > README > 历史决策文档。
>
> 当前生产主链：NapCat -> Bridge `:18910` -> QQAgent `:18913` -> `openclaw_persistent_backend.py` -> persistent node worker server `http://127.0.0.1:18916` -> OpenClaw / QQManagerAgent
>
> 当前 backend 真实状态：
> - `model_backend.mode = persistent`
> - `persistent_backend.enabled = true`
> - `persistent_backend.implementation = node_worker`
> - `persistent_backend.worker_mode = server`
> - `persistent_backend.per_conversation_session = true`
> - `persistent_backend.fallback_to_cli = false`
> - `persistent_backend.fallback_to_default_session = false`
>
> 根目录 `config/qqagent.yaml` 不是运行时真源；如与 `qq_agent_service/config/config.yaml` 冲突，以后者为准。

当前生产链路：

- NapCat -> Message Bridge `:18910` -> QQAgent `:18913` -> OpenClaw persistent backend -> QQManagerAgent
- conversation mode: `hybrid`

## 当前架构

### Message Bridge

负责：
- 接收 NapCat webhook / event
- 统一消息 envelope
- outbound 回发 QQ

关键入口：
- `app/server.py`
- `app/adapters/napcat_adapter.py`

### QQAgent

负责：
- ACL / rate limit
- group feature gate
- fast path
- cache
- per-conversation context
- hybrid conversation routing
- quoted context / current speaker / user profile / affinity / WOTB routing
- persistent backend 调用

关键入口：
- `qq_agent_service/app/server.py`
- `qq_agent_service/app/router.py`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`

### Conversation mode

当前固定为 `hybrid`：
- QQAgent 负责 `group:<group_id>` / `private:<user_id>` conversation_id
- QQAgent 负责 recent/context/cache/busy/rate-limit 隔离
- OpenClaw persistent backend 使用 per-conversation session key
- 不宣称纯 OpenClaw session 独立持久化

详见：
- `docs/conversation_mode.md`
- `docs/backend_decisions.md`
- `docs/qq_tools_design.md`

## 服务与端口

- Message Bridge: `127.0.0.1:18910`
- QQAgent: `127.0.0.1:18913`
- OpenClaw Gateway: `127.0.0.1:18789`

## 运维命令

当前运行路径应使用本仓库 `QQAgent/` workspace，而不是历史 `message_bridge/` workspace。

Historical `message_bridge` paths may still appear in migration/archive material; current runtime paths should use the QQAgent workspace and `qq_agent_service/config/config.yaml`.

### 状态
```bash
cd /home/leon/OpenClawWorkspaces/QQAgent
./scripts/status.sh
curl http://127.0.0.1:18910/health
curl http://127.0.0.1:18913/health
```

### 重启
```bash
cd /home/leon/OpenClawWorkspaces/QQAgent
./scripts/restart.sh
systemctl --user restart openclaw-message-bridge.service
systemctl --user restart qqagent.service
```

### 日志
```bash
cd /home/leon/OpenClawWorkspaces/QQAgent
./scripts/logs.sh
journalctl --user -u openclaw-message-bridge.service -n 200 --no-pager
journalctl --user -u qqagent.service -n 200 --no-pager
```

## 当前运行策略

- 生产 backend: `persistent`
- persistent 实现: `node_worker` + `server`
- per-conversation session: `enabled`
- backend CLI fallback: `disabled by runtime config`
- default session fallback: `disabled by runtime config`
- async placeholder: `disabled`
- fast_path / cache 优先于 LLM
- 不修改 Bridge / NapCat 核心逻辑

## 锁定的周报工作流

当前按下面这条链路固定：

1. QQ 群内分团截图先由 `QQAgent weekly_report` 入库，QQAgent 负责收图、下载、截图校验、进度/贡献榜结构化。
2. QQAgent 收到每周汇报请求后，唤起 `QQManagerAgent` 专用周报 session。
3. QQMA 使用工具读取上周群记忆、用户画像、热点话题、高能发言、周报结构事实，并生成 Alyx 点评。
4. QQMA 只返回严格 JSON，契约见 `qq_agent_service/assets/weekly_report_plugin/weekly_report_content_schema.json`，不直接生成最终实时长图。
5. QQAgent 调用周报组装程序，读取 `qq_agent_service/assets/weekly_report_plugin` 中的视觉资产，按 QQMA JSON 的内容数量动态计算版式、板块高度、卡片数量、条状图长度和整图高度。
6. 每期周报必须生成一张全新的 Alyx 插图作为当期视觉资产；贴纸、气泡、标题牌、分隔条等可从插件库复用。
7. QQAgent 将组装好的最终周报长图发送到主群。

也就是说：
- `QQA / weekly_report` 负责收图、进度识别、动态版式组装、回群发送
- `QQMA` 负责工具收集、热点/画像/高能发言提炼、Alyx 点评 JSON
- `image2` 负责视觉资产库和每期全新 Alyx 插图，不负责实时文字/数字/图表的最终准确渲染

## 当前指令补充

### 基础指令

- `help`
- `-help`
- `帮助`

### 普通群员指令

#### 记忆

- `记住：<内容>`
- `查看记忆`

#### WOTB / 坦克世界闪电战

- `查战绩 <昵称>`
- `查战绩 <昵称> <服务器>`
- `查战绩 @某人`
- `对比 玩家A 和 玩家B`
- `对比我和 @某人`
- `对比 <昵称> <服务器> 和 <昵称> <服务器>`
- `绑定WOTB账号 <昵称>`
- `我的战绩`
- `刷新我的战绩`
- `解绑WOTB账号`

#### 周报收图

- `A团进度 + 图片`
- `B团汇报 + 图片`
- `HHC总部汇报 + 图片`

### 管理员指令

#### WOTB 管理

- `查看已绑定WOTB成员`
- `查看WOTB未活跃成员`
- `查看最近军团变动`
- `生成WOTB成员摘要`
- `强制刷新WOTB资料 <user_id>`
- `删除WOTB绑定 <user_id>`

#### 群名片整改

- `检查群名片格式`
- `预览群名片整改`
- `执行群名片整改`
- `标记不规范群名片`
- `回滚上次群名片整改`

### Master 专属指令

#### 权限管理

- `授权 <user_id>`
- `授权 @某人`
- `授权admin <user_id>`
- `授权admin @某人`
- `撤销 <user_id>`
- `撤销 @某人`
- `列表`

#### 上下文管理

- `重置本群上下文`
- `重置我的私聊上下文`

#### 记忆清理

- `记忆清理预览`
- `执行记忆清理`
- `查看记忆清理报告`
- `恢复上次记忆清理`

#### WOTB 代操作

- `代绑WOTB账号 <user_id> <昵称>`
- `代绑WOTB账号 @某人 <昵称>`
- `换绑WOTB账号 <user_id> <昵称>`
- `换绑WOTB账号 @某人 <昵称>`
- `解除WOTB绑定 <user_id>`
- `解除WOTB绑定 @某人`

#### 周报管理

- 当前 weekly_report 白名单群：
  - `1072756612`
  - `111840729`
  - `469117293`
- `查看本周汇报状态`
- `生成本周汇报`
- `自动生成本周汇报`
- `修正本周 <分团> 进度 <x/10>`

#### 群名片整改

- 当前测试群白名单：
  - `1072756612`
- `检查群名片格式`
- `预览群名片整改`
- `执行群名片整改`
- `标记不规范群名片`
- `回滚上次群名片整改`

## Reset 指令

当前支持：
- `重置本群上下文`
- `重置我的私聊上下文`

当前只保证重置：
- QQAgent 本地 context
- 本地 OpenClaw session mapping

不保证：
- OpenClaw 远端 session 强制 reset

## 配置真源

- 运行时主配置：`qq_agent_service/config/config.yaml`
- 根目录配置：`config/qqagent.yaml` 仅作模板/镜像/部署参考
- 如果两者冲突，以运行时主配置为准

## 推荐继续阅读

- `docs/architecture.md`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `docs/user_profile_affinity_policy.md`
- `docs/doc_consistency_audit_20260506.md`
