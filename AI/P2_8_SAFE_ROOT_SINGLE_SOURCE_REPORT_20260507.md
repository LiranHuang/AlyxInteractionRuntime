# P2.8 Safe Root Single-Source Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.8 safe_root single-source cleanup，明确并收口 `safe_root` 的唯一生效来源，避免 runtime config 与 `security.py` 内部路径推导长期形成双真源误解。

## 2. 本轮读取文件

- `qq_agent_service/app/security.py`
- `qq_agent_service/config/config.yaml`
- `qq_agent_service/app/server.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `qq_agent_service/skills/pdf_reader.py`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_7_SECONDARY_RUNTIME_PATH_CLEANUP_REPORT_20260507.md`
- `README.md`

## 3. safe_root / SAFE_ROOT 搜索结果摘要

### Runtime config hits

- `qq_agent_service/config/config.yaml`
  - `safe_root` 存在，当前值为 `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/`

### Runtime code hits

- `qq_agent_service/app/security.py`
  - `SAFE_ROOT` 常量存在
  - `ensure_safe_path()` 使用 `SAFE_ROOT`
  - `safe_join()` 使用 `SAFE_ROOT`

### Runtime call sites

- `qq_agent_service/app/server.py`
  - import `ensure_safe_path`
  - 启动时调用 `ensure_safe_path(str(BASE))`
- `qq_agent_service/app/router.py`
  - import `refusal_reply`, `should_refuse`

### Other observations

- 未发现 `is_safe*` 命名函数
- 未发现 skills 直接调用 `SAFE_ROOT`
- `config/qqagent.yaml` 中也存在历史 `safe_root`，但不是 runtime truth source

## 4. security.py 当前行为

修改前可确认：

1. 存在：
   - `BASE_DIR = Path(__file__).resolve().parents[1]`
   - `SAFE_ROOT = str(BASE_DIR) + "/"`
2. `SAFE_ROOT` 固定推导为 `qq_agent_service` 根目录
3. `security.py` 在模块加载时读取：
   - `qq_agent_service/config/config.yaml`
   - 但只将其作为 `CONFIG` 用于 `deny_patterns` 和 `refusal_reply`
4. 修改前 `SAFE_ROOT` 并不读取 `config.yaml.safe_root`
5. `ensure_safe_path()` 使用 `os.path.realpath()` 做 path traversal 边界校验
6. `safe_join()` 会在 `SAFE_ROOT` 下拼接并再次经过 `ensure_safe_path()`
7. `should_refuse()` 基于 deny-pattern、path-like token、file-like token 做拒绝判定

因此，修改前的实际文件访问边界 enforcement 在 `security.py` 内部，而不是在 `config.yaml.safe_root`。

## 5. config.yaml.safe_root 当前行为

搜索结果确认：

- `config.yaml.safe_root` 存在于 runtime config
- 修改前没有被当前 `security.py` 消费

明确结论：

config.yaml.safe_root exists as runtime config but is not currently consumed by security.py.

## 6. 当前实际状态判断

本轮基于代码搜索的判断是：

- **D. config 存在但未消费，security.py 是实际生效来源**

不是 A，也不是真正双 enforcement 的 C。

## 7. 本轮选择的 single-source 策略

采用低风险策略：

- Primary configured source: `qq_agent_service/config/config.yaml -> safe_root`
- Runtime security fallback: `Path(__file__).resolve().parents[1]`

理由：

- 不引入循环 import
- 不依赖 backend loader
- 不触发 worker / gateway / LLM 初始化
- config 缺失、字段缺失、路径不存在、解析异常时仍有安全 fallback
- fallback 明确是当前 `qq_agent_service` service root

## 8. 是否修改 security.py

- 已修改

## 9. 实现方式说明

本轮在 `qq_agent_service/app/security.py` 中实现：

1. 保留模块内轻量 YAML 读取，不引入新依赖
2. 新增：
   - `DEFAULT_SAFE_ROOT = BASE_DIR`
   - `_load_safe_root()`
3. `_load_safe_root()` 行为：
   - 优先读取 `CONFIG.get("safe_root")`
   - 若路径存在且是目录，则作为 `SAFE_ROOT`
   - 若配置缺失、路径不存在、不是目录、或读取异常，则记录 warning/info，并 fallback 到 `DEFAULT_SAFE_ROOT`
4. `ensure_safe_path()` / `safe_join()` 签名与调用方保持不变
5. path traversal 防护语义未改变，仍基于 `realpath` 和前缀校验

## 10. 本轮修改文件

- `qq_agent_service/app/security.py`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_8_SAFE_ROOT_SINGLE_SOURCE_REPORT_20260507.md`

## 11. 本轮未修改内容

- 未修改 router 主逻辑
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置
- 未修改 ACL 策略语义
- 未清理 archive 历史快照

## 12. 是否做静态检查

是。

执行：

```bash
python3 -m py_compile qq_agent_service/app/security.py qq_agent_service/app/server.py qq_agent_service/app/openclaw_persistent_backend.py qq_agent_service/skills/pdf_reader.py
```

并执行 safe_root 只读 sanity check：

```bash
python3 - <<'PY'
from qq_agent_service.app import security
print("SAFE_ROOT =", security.SAFE_ROOT)
PY
```

## 13. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.

## 14. 当前风险

1. `qq_agent_service/app/security.py` 现在与 `config.yaml.safe_root` 对齐了，但 `openclaw_persistent_backend.py` 仍使用绝对 `BASE` 路径，这是另一条尚未统一的路径来源。
2. `config/qqagent.yaml` 仍保留 historical `safe_root`，尽管不是 runtime truth source，仍可能误导维护者。
3. 本轮未做 live 文件访问验证，尚未验证所有 skill/file path 场景都与新 single-source 行为一致。
4. 当前 logging 使用标准 `logging`，若宿主未配置日志处理器，warning 可能不会被持久化到 `qqagent.log`。

## 15. 下一步建议

1. 继续做一轮 path-source consistency pass，优先处理 `openclaw_persistent_backend.py` 中的绝对 `BASE`。
2. 对 `config/qqagent.yaml` 和 `docs/rollback.md` 做最小 historical-note 补丁，降低误判成本。
3. 做一次只读文件访问 sanity pass，验证：
   - `security.SAFE_ROOT`
   - `ensure_safe_path(str(BASE))`
   - 一个位于 `qq_agent_service/state/` 下的路径可通过
   - 一个明显越界路径会被拒绝
