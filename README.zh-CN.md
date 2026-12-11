# XPM — Cross-AI Project Memory

[English](README.md) · [快速开始](#快速开始) · [平台接入](#平台接入) · [技术文档](#技术文档)

**面向多智能体协同开发的工程状态与上下文治理。**

**智能体可以更换，工程状态必须延续。**

XPM 是面向大型及超大型多智能体协同开发的 AI 无关型软件工程基础设施。

- **工程状态**跨智能体、跨会话保存当前需求、技术决策、任务归属、检查点、资源占用和验证证据。
- **上下文治理**决定当前任务需要看到什么。XPM 检查知识有效性，保留必要约束，为可选上下文设定单轮预算，并对送出的片段去重。

具备工程访问权限的新智能体可以从全新会话恢复任务，按需取得继续工作所需的上下文。

[**v0.3.0**](https://github.com/muomuomuoyu/xpm-memory/releases/tag/v0.3.0) 支持为任务保存默认检索范围。通用 CLI 提供完整交接流程。Windows 上的 Codex CLI Hooks 实机验收记录来自 v0.2.0，详见[平台接入](#平台接入)。

## AI 智能体热插拔

只要能访问工程和对应的 XPM 状态，新智能体就可以恢复当前需求、检查点、Git 基线、资源占用和相关知识。状态归属工程，独立于模型、供应商、会话、上下文窗口和宿主的记忆服务。接手方通过终端或受支持的集成方式执行 XPM 协议。

原 AI 额度耗尽、上下文窗口达到上限、聊天关闭或服务不可用时，可以切换执行者。换用更合适或成本更低的模型、引入擅长特定任务的智能体、换人交接，或在数月后恢复项目时，也可以沿用同一流程。

**受控接管**切换的是任务的执行者。正在进行的模型推理与尚未结束的工具调用仍由原进程持有。接管前应确认原智能体及相关工具已经停止，核对检查点、源代码基线和资源占用，恢复中断任务，再用新会话接手。已归档的轮次在处理完残留工具和占用后，可以开启关联的新轮次继续。

跨设备或云环境接手时，需要具备访问目标源码工作区及产物、记忆工作树和对应运行时状态的权限。云端智能体需要通过其工作环境访问这些资源。具体步骤见 [CLI 交接流程](docs/usage.md#cross-ai-handoff--takeover)。

## XPM 为什么存在

长期工程会积累技术决策、用户需求、失败方案、模块依赖、并行任务和测试证据。换人或换智能体时，团队需要知道哪些要求仍然有效、哪些结论适用于当前代码、谁在使用资源、哪些工作还待验证。更大的上下文窗口可以容纳更多文字，工程仍需要明确管理状态一致性、资源归属、知识失效和验收。

## XPM 有什么不同

下表比较常见架构的基本职责。具体的文件型或检索型产品也可以增加工程治理功能。

| 对比维度 | 普通 Markdown 记忆 | 向量检索 / RAG 型记忆 | XPM |
| --- | --- | --- | --- |
| 核心目标 | 信息记录 | 相关信息召回 | 工程连续性 |
| 基本管理单位 | 文件与文本 | 文本片段和向量 | 知识、任务、修订、证据 |
| 知识版本管理 | 文件历史或外部工具 | 取决于具体实现 | 版本化工程记录 |
| 知识有效性 | 人工审核或额外工具 | 额外核验机制 | 依赖追踪与有效性检查 |
| 智能体热插拔 | 额外交接流程 | 额外交接流程 | 受控任务接管 |
| 跨品牌交接 | 人工交接或扩展机制 | 历史召回或扩展机制 | 通用工程协议 |
| 多智能体并行 | 外部协调 | 外部协调 | 共享读占用与互斥写占用 |
| 工程验收 | 外部核验 | 外部核验 | 确定性证据门禁 |
| 上下文治理 | 加载策略 | 检索策略 | 分级预算与上下文账本 |
| 故障恢复 | 外部恢复机制 | 取决于具体实现 | 日志化写入与任务恢复 |
| 主要场景 | 项目笔记与指引 | 语义检索与召回 | 长期复杂工程 |

Markdown 承载持久记录，Git 保存版本历史，SQLite 提供索引与运行时协调。语义相关性和工程有效性需要分别判断。恢复工程任务还需要状态、执行者与检查点。工程验收则依赖当前有效的证据。

## 软件工程设计思想

XPM 用确定性的软件工程机制治理非确定性的智能体开发过程。

| 设计思想 | 在 XPM 中的实现 |
| --- | --- |
| 版本控制 | 独立 Git 记忆工作树、知识修订与内容哈希、分支及基准提交关联、历史追溯与修订冲突检查 |
| 配置管理 | 工程规则、版本化的用户要求、可配置的知识分类与按模块划分的检索配置 |
| 任务生命周期 | 任务登记、状态管理、检查点、暂停与恢复、中断处理、交接接管和带回执的归档 |
| 并发控制 | 多进程协调、共享读占用、互斥写占用，以及对声明操作的路径重叠检测 |
| 依赖管理 | 源文件引用与指纹，增量检查变更、重命名和缺失，按分支适用范围检索 |
| 事务恢复 | 预写日志协调 Git 提交和 SQLite 更新。中断后可恢复，检索索引可重建。 |
| 质量保证 | 操作员批准验证策略，证据绑定技术结论或任务及其输入，验收门禁和可追溯的 Git 回执 |
| 上下文治理 | L0–L3 分级上下文、按需读取、单轮注入预算、去重与压缩后恢复 |
| 关注点分离 | 执行者、接入协议、状态管理、持久知识、检索索引、运行时账本和工程资源各司其职。 |

## 工程状态管理

- **持久知识**包括规则、决策、参考资料、失败方案以及交接和会话记录。正式知识具有修订版本和有效性状态，并可关联来源和证据。
- **运行时状态**包括任务、用户要求修订、检查点、资源占用、工具执行记录和回执。参与者可通过 CLI 查看同一份状态。
- **检索**使用 SQLite FTS5 筛选候选知识，缺少 FTS5 时自动回退到词项匹配，索引可以重建。XPM 本地优先，核心运行只依赖带 SQLite 的 Python 和系统 Git，Python 第三方运行时依赖为零。向量索引或 Embedding 可作为未来的可选检索扩展。

## 系统架构

```mermaid
flowchart TB
    A["AI 执行层 · Codex、Claude、Gemini、Antigravity、DeepSeek、本地模型、人类开发者"]
    I["接入层 · 通用 CLI、AGENTS.md、平台 Hooks 与适配器"]
    X["XPM 工程状态 · 任务生命周期、接管、资源协调、知识完整性、上下文、验收证据、恢复"]
    subgraph P["持久化层"]
        K["Git 记忆工作树 · 正式知识与归档"]
        S["SQLite 检索索引 · 可重建"]
        R["SQLite 运行时账本 · 任务、占用、上下文与证据"]
        J["预写恢复日志"]
        K --> S
    end
    F["实际工程资源 · 源代码、资产、文档、测试、构建产物"]
    A --> I --> X
    X --> K
    X --> S
    X --> R
    X --> J
    A -->|"通过编辑器、Git 和 CI/CD 开发"| F
    X -->|"跟踪引用、占用与证据"| F
```

编辑器、Git 与 CI/CD 继续处理实际工程文件。XPM 管理参与者协同所需的状态与证据。实现细节见[架构文档](docs/architecture.md)。

## 多智能体开发工作流

以虚构工程 **Starlight Gateway** 为例。图中的客户端标签表示该接入方式已有的验证证据。

```mermaid
flowchart TD
    C["N · Codex CLI 负责架构与核心代码"]
    K["XPM 保存需求、决策、资源占用与检查点"]
    S["Codex 额度耗尽或会话关闭"]
    A["E/U · 新 Antigravity 会话读取规则、任务、知识与占用"]
    H["确认原智能体及工具已停止，核对基线，恢复后接管"]
    M["Antigravity 完成模块开发并保存检查点"]
    R["P · Claude Code 通过工程协议审查改动"]
    T["C · DeepSeek Harness 通过 CLI 测试、分析失败并优化模块"]
    V["人类开发者审查变更并执行最终验收"]
    X["XPM 持续维护统一工程状态与证据"]
    C --> K --> S --> A --> H --> M --> R --> T --> V --> X
```

**N** 为原生实机验收。**C** 为通用 CLI 流程已验证。**E** 为实验性接入，有适配器测试时另行注明。**U** 为实机验收待完成。**P** 为具备相应能力的客户端可按通用协议接入，具体平台尚无验收记录。

**并行开发示例。** 六个智能体可以分别负责核心架构、前端、后端、数据库、测试和代码审计。分别登记任务，为声明的写入路径申请互斥占用，对只读检查申请共享占用。两项任务需要改动同一资源时，先协调归属，再执行后续写入。通过检查点和回执衔接有依赖的工作。参与者可以各自使用独立会话，由团队分配和调度任务。

## 面向大型及超大型工程

XPM 的设计目标包括长期演进的企业系统、多模块多仓库工程、大型重构、AAA 游戏及 Unity、Unreal Engine、Blender 工作流，以及涉及多语言、多框架的科研与工程研发项目。每个智能体从当前工程状态获得完成本任务所需的上下文，其他知识按需读取。

公开证据覆盖核心回归、局部合成负载和特定客户端工作流。重依赖规模测试、十万级记录验收、跨仓库集群协调、分布式执行及生产压力测试仍待完成。

## 平台接入

| 客户端或接入方式 | 状态 | 入口与验证范围 |
| --- | --- | --- |
| 人类、手动 CLI 或任意具备终端能力的 AI | **C · CLI 流程已验证** | `xpm` 或 `python tools/project_memory.py` 配合 `AGENTS.md`，覆盖任务、检索、占用、交接与回执。 |
| OpenAI Codex CLI | **N · Windows 实机验收** | 项目级 `.codex/hooks.json`，需通过 `/hooks` 授权。Codex CLI 0.153.4 已覆盖任务与工具事件、禁写、冲突拦截、回执、压缩恢复与中断。 |
| Codex Desktop | **E/U · 实验性** | 可生成项目 Hook 配置。客户端中审核和触发 Hooks 仍待实机验收。 |
| Google Antigravity | **E/U · 适配器单测** | `xpm-agy-hook` 的 `PreInvocation`、`SessionStart` 和 `Stop` 已通过适配器测试。IDE 实机验收待完成。 |
| DeepSeek Harness（DSH） | **C · CLI 已验证** | 终端 CLI 使用 `--agent dsh`。未发现原生工作区 Hook 接口。 |
| ChatGPT、Claude / Claude Code、Gemini、DeepSeek、GitHub Copilot、Cursor、本地模型及其他智能体 | **P · 通用协议** | 需要终端或等效接入、协议执行能力及工程访问权限。具体平台尚无验收记录。 |

更多信息见[平台指南](docs/platforms.md)、[功能矩阵](docs/FEATURE_MATRIX.md)和 [Codex Hooks 配置](docs/codex.md)。

## 知识完整性与确定性验收

稳定的知识标识与修订版本让技术决策可追溯。已跟踪的源文件或适用的 Git 基线发生变化时，XPM 会检查受影响的知识，并可在常规检索中排除过期或不适用的记录。受支持的 Hook 路径可以向读过旧版本的会话提示失效。

归档和验收分别记录。已登记的操作员审批具体的验证策略后，XPM 记录证据，并按当前策略、任务或技术结论以及实际工程输入进行复核。证据可来自有范围的可执行断言或已审核的文件指纹。用户和视觉验收使用绑定版本的操作员确认。任务摘要记录参与者报告的工作。晋升技术结论或标记验证通过需要匹配证据，仅凭通用命令退出成功不足以通过。细节见[知识完整性与验收审计](docs/INTEGRITY_TAKEOVER.md)。

## Context Governor 与 Context Ledger

| 层级 | 上下文 |
| --- | --- |
| L0 | 工程规则与当前用户要求 |
| L1 | 活动任务状态与检查点 |
| L2 | 相关摘要、标题及记录 ID |
| L3 | 按需读取记录正文 |

Context Governor 对单轮注入内容实行估算预算。Context Ledger 记录发出的片段与用户要求版本，并在当前上下文代次内跨 Hook、跨轮次去重。必要约束及恢复片段可以超出常规预算。发生压缩后可恢复关键任务状态与要求。跨轮次的代次和会话累计量用于记账。受支持的模型用量可以在请求之后导入。详见[预算执行与用量记账](docs/context-governor.md)。

## 快速开始

需要带 SQLite 的 **Python 3.10+** 以及 **Git 2.42+**。进入源码目录执行 `python -m pip install .`。从源码免安装调用 CLI 可执行 `python -m xpm.cli --help`。Wheel 和升级步骤见[发行页](https://github.com/muomuomuoyu/xpm-memory/releases/tag/v0.3.0)及[安装指南](docs/installation.md)。

在临时目录中创建并关联一个虚构工程。记忆工作树和运行时目录均放在工程目录之外。

```bash
mkdir starlight-gateway
xpm init ./starlight-gateway-memory --runtime ./starlight-gateway-runtime --name "Starlight Gateway" --profile software --link-project ./starlight-gateway
cd starlight-gateway
python tools/project_memory.py doctor
python tools/project_memory.py begin "Review rate limiter design" --agent manual
```

将 `TASK_ID` 替换为 `begin` 返回的任务 ID。保存接手者需要的信息，停止工作时暂停尚未归档的任务。

```bash
python tools/project_memory.py checkpoint TASK_ID --completed "Opened the design review" --remaining "Review refill edge cases"
python tools/project_memory.py handoff TASK_ID
python tools/project_memory.py pause TASK_ID
```

在已关联的同一工程下开启新会话，检查任务。确认原智能体及其工具已停止后，再使用 `--confirm-stopped`。

```bash
python tools/project_memory.py active
python tools/project_memory.py handoff TASK_ID --inspect
python tools/project_memory.py rules
python tools/project_memory.py locks --task TASK_ID
python tools/project_memory.py recover --task TASK_ID --confirm-stopped
python tools/project_memory.py takeover TASK_ID --agent review-agent --session review-session --reason "Continue the design review" --confirm-stopped
python tools/project_memory.py context --task TASK_ID
```

使用 `python tools/project_memory.py read RECORD_ID --task TASK_ID` 读取选中的记录。可填写完整记录 ID 或不产生歧义的八字符前缀。实际完成审查后，再归档结果。

```bash
python tools/project_memory.py finish TASK_ID --status completed --summary "Reviewed the refill edge cases" --tags gateway,review
```

可使用[虚构限流器设计](examples/demo-project/docs/rate-limiter.md)作为审查对象。预置样例见[虚构演示工程](examples/demo-project/README.md)和[数据生成脚本](examples/seed_demo.py)。文件占用、归档轮次接续及更多任务命令见 [CLI 使用说明](docs/usage.md)。

使用 `begin --scope NAME` 为任务保存默认检索范围。查询、接管与关联新轮次会沿用任务记录的检索范围。详见[任务检索范围](docs/usage.md#task-scoped-retrieval)。

## 性能与验证

- **发行版验证。** [v0.2.0 发行说明](https://github.com/muomuomuoyu/xpm-memory/releases/tag/v0.2.0)记录了 113 项源码回归及 4 项已安装 Wheel 自检。[12 项 CI 矩阵](https://github.com/muomuomuoyu/xpm-memory/actions/runs/46873357250)在 Windows、Linux 和 macOS 的 Python 3.10–3.13 上全部通过。客户端实机证据见[平台接入](#平台接入)。
- **上下文回放。** 在包含 8 条合成记录、3 轮对话、1 次压缩和 3 条关键约束的本地回放中，XPM 注入约 **453** 个 Token，全量加载基线为 **3,236** 个，减少 **86.0%**。两组均保留全部关键约束并召回全部预期知识。Token 由 `xpm.search.weight` 启发式估计，回放没有模型实时用量或计费数据。
- **合成检索。** 在 Windows、Python 3.13.3、Git 2.52.0 和启用 FTS5 的 SQLite 3.49.1 下，1,000 条合成记录的混合检索耗时为**中位数 7.87 ms，P95 8.29 ms**。上下文组装耗时中位数为 **8.79 ms**，单次搜索跟踪到的 Python 分配峰值为 **84.9 KiB**。测试范围为隔离的合成文本负载。复现方法和历史结果见[性能基准报告](docs/reports/BENCHMARK_REPORT.md)。

## 限制与路线图

- **本地协调。** 参与协议的工具通过共享的本地运行时交互。分布式调度、跨云状态同步和自主团队编排超出 v0.3.0 的能力范围。
- **证据边界。** 操作员登记和证据检查在本地信任边界内运行。同等文件系统权限的进程可以修改本地状态。Unity、Blender、Maven 和 JavaScript/TypeScript 验证适配器是模拟桩，其证据不能用于通过验收。
- **待开展工作。** Desktop 与 Antigravity 实机验收、重依赖与多仓库负载、资产快照和编辑器未保存状态检测、自动调参及成本归因仍待推进。会话级硬上限与模型请求前的实时 Token 上限尚未实现。详见[功能矩阵](docs/FEATURE_MATRIX.md)。

## 技术文档

- [安装、升级和卸载](docs/installation.md) · [CLI 参考与交接](docs/usage.md) · [故障排除与恢复](docs/troubleshooting.md)
- [系统架构](docs/architecture.md) · [功能矩阵](docs/FEATURE_MATRIX.md) · [上下文治理](docs/context-governor.md)
- [平台接入](docs/platforms.md) · [Codex Hooks](docs/codex.md) · [知识完整性审计](docs/INTEGRITY_TAKEOVER.md)
- [更新日志](CHANGELOG.md) · [Alpha 修复说明](docs/REPAIR_NOTES_v0.2.0a2.md) · [v0.1.0 历史测试报告](docs/reports/TEST_REPORT.md)

## 参与贡献

开发与测试流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。使用隔离的虚构工程复现接入改动，并记录实机验收的客户端、平台和覆盖范围。

## 许可证

[Apache License 2.0](LICENSE)。另见 [NOTICE](NOTICE) 和 [SECURITY.md](SECURITY.md)。
