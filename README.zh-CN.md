# XPM — 跨 AI 项目记忆与上下文治理系统

[English README (README.md)](README.md)

**XPM (Cross-AI Project Memory)** 是一个处于 **Alpha 阶段**（`v0.2.0-alpha`）的轻量级、本地优先、零第三方 Python 依赖的跨 AI 项目记忆管理系统，提供持久化知识库、知识完整性与确定性验收门禁、任务交接、资源占用锁以及极低 Token 消耗的上下文治理能力。

系统将正式知识（`chapter`、`decision`、`failure`）与会话记录以结构化 Markdown 保存在独立的 Git Worktree（`.memory/`）中，配合可重建的 SQLite FTS5 索引（`index.sqlite3`）与事务型运行状态库（`state.sqlite3`）。

> **未发布的整合候选版（0.2.0a1）**：运行时代码保持接管版不变；使用与正式 v0.1.0 标签匹配的迁移夹具，在 Linux 上通过 52 项测试（含新增演示项目回归测试）。此前接管包在用户 Windows 环境同样通过 51 项测试（用户提供的日志）。参阅[整合验收报告](docs/reports/INTEGRATION_REVIEW.md)与[操作者授权流程](docs/INTEGRITY_TAKEOVER.md)。原 v0.1.0 报告仅为历史资料，不构成本候选版验收证明。

## 核心特性

- **极低 Token 消耗的 Context Governor 与 Context Ledger**：
  - 按会话、轮次与上下文代次进行预算分配（`L0` 规则与用户原话、`L1` 检查点、`L2` 摘要与 ID、`L3` 按需全文读取）。
  - 基于 `(memory_id, revision, content_hash)` 的跨 Hook、跨轮次去重，已加载片段不会重复注入。
  - 自动排除不兼容分支的实验性记忆。
- **零第三方 Python 运行时依赖**：仅使用 Python 3.10+ 标准库；系统环境需 Git（`>= 2.42.0`，用于 `git worktree add --orphan`）与 SQLite（支持 FTS5，并在缺失时自动降级）。
- **可恢复的 Git + SQLite 事务**：通过 `pending.json` 预写日志、进程锁（`writer.lock`）和防伪造回执，支持 `recover` 与 `rebuild --damaged` 故障恢复。
- **跨 AI 任务交接与资源占用**：支持共享读锁与互斥写锁（`claim` / `release` / `run`），以及跨 AI 工具（Codex、Antigravity、DeepSeek Harness 或手动 CLI）的 `handoff` / `takeover`。
- **可配置领域模板与同义词**：内置 `software` 与 `gamedev` 分类模板，支持自定义 `TAXONOMY.json`、`ALIASES.json` 以及用于模块隔离检索的 `PROFILES.json`。
- **轻量源资料注册表**：通过 `sources check` / `sources scan` 追踪引用文件变更（文档计算 SHA-256，大型二进制文件仅记录 stat 元数据）。

## 快速开始

### 1. 安装

```bash
# 标准安装（开发模式可用 pip install -e .）
pip install .
```

或无需安装直接运行：

```bash
python -m xpm.cli --help
```

### 2. 初始化并关联项目

建议将记忆 Worktree 与运行目录放在主项目仓库**外部**：

```bash
xpm init /path/to/MyProject_Memory --runtime /path/to/MyProject_Runtime --name "MyProject" --profile software --link-project /path/to/MyProject
```

### 3. 基本工作流

```bash
cd /path/to/MyProject
python tools/project_memory.py doctor
python tools/project_memory.py begin "实现网关限流器" --agent manual
python tools/project_memory.py search "rate limiter"
python tools/project_memory.py read <8位ID前缀> --task <任务ID>
python tools/project_memory.py finish <任务ID> --status completed --summary "完成令牌桶限流器实现" --tags gateway,ratelimit
```

## 平台适配状态

| 平台 | 接入方式 | 当前状态 | 说明 |
|---|---|---|---|
| **通用 / 手动 CLI** | `python tools/project_memory.py` + `AGENTS.md` | **已验证** | 完整支持任务、检索、占用、交接与回执 |
| **Codex CLI** | `.codex/hooks.json`（11 个事件）+ `codex install` | **Hook 与模拟已验证 / 原生信任待授权** | `codex app-server` 可发现全部 11 项；真实执行需在 CLI 中通过 `/hooks` 信任 |
| **Codex Desktop** | 项目级 `.codex/hooks.json` | **实验性** | 配置已生成，客户端内 Hook 审核与触发尚未实机验收 |
| **Google Antigravity** | `xpm/agy_hook.py`（`PreInvocation`, `SessionStart`, `Stop`）+ `AGENTS.md` | **适配器单测已验证 / 实时会话待验收** | 适配器与 opt-out 已通过单元测试，实时 IDE 会话端到端待验收 |
| **DeepSeek Harness (DSH)** | `AGENTS.md` + CLI（`--agent dsh`） | **CLI 已验证 / 无原生 Hooks** | 通过终端 CLI 协同工作，未发现原生工作区 Hook 接口 |

完整功能矩阵与设计细节请参阅 [技术架构文档](docs/architecture.md) 与 [平台适配指南](docs/platforms.md)。

## 实测性能与上下文降幅（Alpha）

- **上下文降幅（`tests/context_comparison.py`）**：在本地确定性负载回放实验（8 条虚构记录、3 轮对话 + 1 次压缩、3 条关键约束）中，XPM 治理模式（`xpm_governed`）估算注入 **453** Token，对比传统全量加载（`3,236` Token）**下降 86.0%**，关键约束保留率 `1.000`、检索召回率 `1.000`。*适用范围说明：该指标基于 `xpm.search.weight` 启发式估算，非真实模型 API 计费数据（`model_measurements: null`）。*
- **检索与内存开销（`tests/benchmark.py --size 1000`）**：在隔离的 1,000 条虚构记录（SQLite FTS5 + Git Worktree）基准测试中，本次接手审计候选版的 Linux 实测混合检索中位耗时 **5.74 ms**（P95 **6.13 ms**），上下文整理 **6.64 ms**，Python 检索峰值内存分配（`tracemalloc`）为 **80.2 KiB**。该实验使用虚构文本记录，不能代替大规模真实依赖测试。

## 文档导航

- [安装与卸载指南](docs/installation.md)
- [使用手册与 CLI 参考](docs/usage.md)
- [技术架构](docs/architecture.md) 与 [功能实现清单](docs/FEATURE_MATRIX.md)
- [AI 平台适配说明](docs/platforms.md)
- [Context Governor 说明](docs/context-governor.md)
- [Codex Hooks 使用与验收](docs/codex.md)
- [故障排查与恢复](docs/troubleshooting.md)
- [测试报告](docs/reports/TEST_REPORT.md) 与 [性能基准报告](docs/reports/BENCHMARK_REPORT.md)

## 虚构演示项目

可使用内置的完全虚构项目 **Starlight Gateway** 体验 XPM（不包含任何真实项目数据）：

```bash
python examples/seed_demo.py --memory /tmp/demo_mem --runtime /tmp/demo_runtime
```

## 许可证

本项目基于 [Apache License 2.0](LICENSE) 开源。另请参阅 [NOTICE](NOTICE) 与 [SECURITY.md](SECURITY.md)。
