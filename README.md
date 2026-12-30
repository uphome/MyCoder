<div align="center">

# MyCoder

**Python 实现的本地编码 agent 框架** —— 日志是唯一事实源，模型看到的每一条消息都能从日志重建。

*把 agent 框架本身讲清楚的实现：六层架构（values → capability → state → runtime → app → web）+ 真实工具集 + DeepSeek 开源 chat-demo Web UI。*

`日志是唯一事实源` · `模型可见 ⟺ 可重建` · `被动状态机 + Inbox` · `决策走钩子`

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![license](https://img.shields.io/badge/license-MIT-4d6bfe)
![web](https://img.shields.io/badge/Web%20UI-DeepSeek%20chat--demo%20fork-39c5cf)

</div>

---

## 这是什么

MyCoder 用一个能运行的编码助手展示模型、工具、会话与并发调度如何协作。
你可以在终端或浏览器里让它读文件、搜代码、改代码和跑测试。不同对话能同时执行，
写文件和运行命令前需要你批准。使用前请阅读[工作区和命令的安全边界](#安全警告)。

Web 端复用 DeepSeek 开源的 [chat-demo](https://github.com/deepseek-ai/chat-demo) 视觉层。
[前端源码](web/ui/) 和构建产物随仓库提交，由 FastAPI 托管，启动时无需安装 Node。
技术细节见[架构说明](docs/architecture.md)和[性能评测](docs/performance.md)。

```console
$ my-coder --fake --workspace . "read README.md and summarize"

════ turn 1 ════
── step 1.1 ──
[req 1 fake-model]
[思考] 用户让我总结 README，先读取文件内容再回答。

[tool 1] read_file({"file_path": "README.md"})
[result]      1: <div align="center">
     2:
     3: # MyCoder
  (…共 N 字符 / M 行)
── step 1.2 ──
[req 2 fake-model]
[思考] 读取步骤已结束，下面展示演示脚本的示例回答。
MyCoder 采用六层架构，模型的记忆和界面上的对话都从会话日志重建。任务完成。
```

`--fake` 是脚本化的假模型：**不联网、不需要 API key**，用来把整条链路（请求 → 工具调用 →
结果回灌 → 收尾）跑给你看。换成真模型只是去掉这个参数。

### 四个核心设计

| 设计 | 一句话 | 换来了什么 |
|---|---|---|
| **日志是唯一事实源** | 所有状态都落 `.sessions/<id>.jsonl`，没有第二份 | 用 `show_memory.py` 重放日志，能看到**每个请求**当时看到的完整消息序列 |
| **模型可见 ⟺ 可重建** | 模型记忆是日志的**纯函数投影**，不是被存下来的 | 崩溃/OOM 后重放日志即可原样续跑 |
| **被动状态机 + Inbox** | agent 从不主动干活，谁跟它说话谁拍醒它 | 排队、插队、并发会话互不干扰 |
| **决策走钩子** | 循环里没有业务 `if`，策略由注册声明与钩子注入 | 加工具/改策略不碰框架代码 |

---

## 30 秒上手

```sh
# ① 安装到项目约定的 conda 环境（Python ≥ 3.11）
conda run -n agent-demo python -m pip install -e ".[dev]"

# ② 离线跑一遍（脚本化假模型，不需要 API key）
conda run --no-capture-output -n agent-demo python -m my_coder.cli \
  --workspace . --fake "read README.md and summarize"

# ③ 启动新版 Web UI（默认 http://127.0.0.1:8000/ui/）
conda run --no-capture-output -n agent-demo python -m my_coder.web \
  --workspace . --fake
```

### 使用真实 DeepSeek API

在仓库根目录的本地 `.env` 写入 `DEEPSEEK_API_KEY=你的密钥`，或在启动服务的终端设置同名环境变量。
已有环境变量优先，配置变更后需要重启。不要提交密钥。缺少密钥时，真实模式会在创建会话前退出并提示配置位置。

在仓库根目录用 PowerShell 运行下面的命令，然后打开 [MyCoder](http://127.0.0.1:8000/ui/)。
如果离线服务占用了同一端口，请先停止它。

```powershell
conda run --no-capture-output -n agent-demo python -m my_coder.web --workspace .
```

输入框旁的“离线演示”表示正在使用脚本模型，真实模式在这里显示模型名。只有发起真实请求才能验证密钥和额度。
终端启动方式为 `conda run --no-capture-output -n agent-demo python -m my_coder.cli --workspace .`。
不带任务参数会进入交互模式，支持多轮对话、`/compact` 和 `/exit`，恢复会话用 `--resume`。

---

## 能做什么

### 十五个工具

| 工具 | 说明 |
|---|---|
| `read_file` / `list_files` | 读文件（行号分页，大文件不会一次读爆上下文）、列目录 |
| `grep` / `glob` | 按内容搜 / 按路径找；跳过 `.git`、`.env` 等隐藏条目 |
| `edit` / `write_file` | 精确字符串替换（零匹配或多匹配都拒绝改）/ 整文件写入 |
| `bash` | 跑命令；非零退出码以 `[exit code: N]` 回给模型，输出上限 8000 字符 |
| `todo_write` | 跨回合的任务清单——模型每次重发整张表，完成一项标一项 |
| `web_search` | 联网搜索：走 **DeepSeek 官方原生搜索**（服务端工具），不自己抓网页 |
| `skill` | 按名字取技能正文（包内 `bundled_skills/` + 工作区 `skills/`），技能是"指令文件"不是新能力 |
| `session_manifest` / `read_turn` | **上下文召回**（见下）：列某个会话的用户话清单 / 按回合号读回原文 |
| `job_list` / `job_output` / `job_kill` | 查看后台任务、读取结果、终止任务 |

`edit` / `write_file` / `bash` 执行前会**停下来等你批准**（CLI 输 `y`，Web 点按钮）；
拒绝不是失败：模型会收到一条"没执行"的结果，自己换方案。工具失败（坏参数、异常、超时）
一律降级成一条 `is_error` 结果，**不会炸掉对话**。

### 在 Web 里工作

| 想做什么 | 操作 |
|---|---|
| 找回对话 | 按 `Ctrl+K` 或 `⌘K`，输入标题、工作区路径或会话 ID。可用空格组合条件，Enter 打开首项，Esc 清空搜索 |
| 切换项目 | 新对话中点文件夹，选择最近目录或输入路径。确认时先校验目录，首次发送时再创建会话。已有对话的工作区固定 |
| 暂时切走 | 未发内容在本标签页按会话保留，侧栏标记“草稿”。刷新或关页会丢失未提交的草稿 |
| 阅读长回复 | 上翻时暂停自动跟随，点输入框上方的向下箭头返回最新消息。点上下文圆环查看 token、缓存命中率或手动压缩 |
| 处理失败 | 连接中断、鉴权失败、余额不足、限流和输出截断会显示不同提示。重开对话仍可看到上一轮的失败原因 |

### 同时运行多个会话

在 `/ui/` 给会话 A 发任务，运行中点“开启新对话”再给 B 发任务。两条流可以在同一页面并行，
停止其中一条不会取消另一条。也可以在不同标签页分别发起任务，侧栏会同步运行、审批、压缩和改名状态。
审批和停止操作留在发起任务的页面。两个会话若选择了同一个目录，仍会读写同一批文件。

同一个会话只允许一条活动流。运行中再次输入会进入该会话的 `steer` 队列，重复打开同一会话的
并发请求会收到 409，避免两条模型流同时写入同一份日志。`--max-open-seats` 默认是 3，
只会释放空闲会话，正在运行的会话不会被 LRU 回收。旧 `/legacy` 页面用于兼容和对照，保留单流行为。

每个会话创建后工作区不可变，工作区选择会写入日志。`.sessions/<id>.jsonl` 是会话事实源，
浏览器刷新或切换会话时会从后端日志重新投影，不依赖浏览器保存一份聊天副本。

### 请求路径和吞吐

模型调用使用异步 HTTP 流。工具循环会在同一回合内并行执行显式声明为无共享副作用的工具，
同步读盘工具通过线程池离开事件循环，网络工具直接 await，不会占住事件循环等待远端响应。
会话日志仍按事件顺序同步落盘，这是恢复和多会话隔离的耐久边界。高频模型请求使用缓存的
消息投影和 token 账，避免长会话在每次请求前重复折叠整份日志。新版前端还会合并同一会话的
重复历史重放请求，快速切换或重复点击不会把相同 JSONL 并行读取多次。

见[性能指标和对比命令](docs/performance.md)，以及[会话体验优化记录和实测数据](docs/notes/implemented/testing/2026-12-30-web-performance.md)。

### 长会话不会撑爆

`compaction` 把旧回合折叠成结构化 checkpoint（四步事务 + `<compacted-summary>` 标签）：
**溢出恢复**（模型报上下文过长 → 压缩后重试）+ **阈值自动压缩**（阈值与判定见 `app/compaction.py` 与 `app/constants.py`）+
**手动压缩**（圆环面板按钮）。token 成本与缓存命中率是日志的投影，不需要第二份记账。

### 压缩丢了细节，还能回到原文

**压缩不是删除**：`replace` 只改"模型看得见什么"（surface 投影），日志一个字不动。
所以召回分三层——**L0 会话目录**（每请求叠在状态栏：有哪些会话、各有多少回合/被压缩过几次）→
**L1 用户话清单**（`session_manifest`：每个回合的用户原话 + 足迹——结论摘录、step 数、
用过的工具、动过的文件、结局、是否已被压缩）→ **L2 回合明细**（`read_turn`：按回合号读回
原文，超限会明说被截断并让你按 `step` 精读，`scope='trace'` 还能带出当时的推理痕迹）。
**不做相关性排序**：语料是自述的时间线，模型看清单自己挑回合；只允许读**同一工作区**的会话。

### 崩溃自愈

进程被 kill / 断电时，日志可能停在"工具已调用、结果未落"之间——这会让之后的请求**永久 400**。
恢复入口会自动补一条 `is_error` 合成结果并留下修复痕迹（`my_coder/state/recovery.py`），
**重放 + 自愈**即可续跑——不需要第二份状态存储（自愈逻辑全在 `state/recovery.py`）。

---

## 架构一眼

```
用户输入 ─▶ Inbox（持久化队列） ─▶ wake 唤醒被动状态机 ─▶ turn/step 两级循环
                 │                                          │
                 └──────────── Session 事件日志 ◀────────────┘
                               唯一事实源，全部状态都是它的投影
```

包结构按**分层**组织，依赖方向只有一条（上层依赖下层，下层不感知上层），
并且由 `tests/test_architecture.py` **机械检查**——下层 `import` 上层当场红：

```
入口   my_coder/cli.py · my_coder/web/                CLI 与 Web 两个宿主
框架   my_coder/runtime/{agent,loop}.py               被动状态机 · turn/step 循环（step = 一次模型请求）
状态   my_coder/state/{session,inbox,prompt,registry,recovery,runtime_status}.py
能力   my_coder/capability/{llm,hooks}.py
值     my_coder/values/{messages,persistence,limits}.py
应用   my_coder/app/{factory,constants,sandbox,workspace,ui,skills,instructions,compaction,recall}.py
       my_coder/tools/（十五个工具）· my_coder/bundled_skills/（随包发布的技能）
```

## 五条不变式

改动任何代码时不能破的规则（细节见 `AGENTS.md`）：

1. **没有状态不进日志**——工具结果、注入、配置变更都要落事件
2. **模型可见 ⟺ 可重建**——只有三类 surface 事件能进模型消息，`derive_messages()` 是纯函数
3. **入队即记账**——inbox 先落 `spliced` 事件再改内存，磁盘日志永远 ≥ 内存状态
4. **决策走钩子/注册声明**——`pre_step` / `request` / `request_error` + 工具注册声明，循环里不写业务 `if`
5. **失败降级为结果**——工具失败变 `is_error` 结果不炸循环；`CancelledError` 沿 await 链单向传播

---

## 安全警告

文件工具被限制在**当前对话的工作区**内（越界返回 `path outside workspace` 错误结果）。
这是**纯用户态的路径边界**（归一化 + 前缀匹配），**不是 OS 级沙箱**：工作区内任意读写、
TOCTOU 竞态、符号链接竞态都不设防。`bash` **没有命令级沙箱**（命令可以删除工作区外的文件），
刹车只有两道：`cwd` 限制 + 审批确认门。

Web 端默认只绑 `127.0.0.1` 且不校验来源——**不要**把它暴露到网络上。仅供本地学习与个人使用。

## 开发

```sh
conda run -n agent-demo python -m ruff check my_coder tests eval
conda run -n agent-demo python -m mypy my_coder
conda run -n agent-demo python -m pytest  # 373 个测试（跳过数量取决于平台）
```

前端改动还要在 `web/ui/` 运行 `pnpm test && pnpm type && pnpm lint && pnpm build`。
三绿才提交。测试按关注点分文件（跨文件 helper 在 `conftest.py`）——其中 `test_architecture.py`
把**依赖方向钉成包结构**：下层 `import` 上层当场红。

## License

MIT —— 声明在 `pyproject.toml` 的 `license` 字段（仓库暂未放 `LICENSE` 文件）。
