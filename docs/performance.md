# 性能指标

判断框架是否拖慢 API，先分开看**每次请求前的准备时间、流式处理时间、工具等待、并发吞吐和隔离**。
固定模拟延迟可以复查框架变化。真实请求还受网络、模型、输入长度、缓存命中和限流影响，需要单独分组。
[Web 会话优化实测](notes/implemented/testing/2026-12-30-web-performance.md) 给出一份完整样例。

## 用一条命令对照两个版本

在仓库根目录运行，参数 `2bbabd4` 可以换成本地受信任的基线提交。候选是当前工作树，包括尚未提交的代码。
输出目录必须是新路径，复测时更换 `--out`，以便保留旧结果。

```sh
conda run --no-capture-output -n agent-demo python eval/performance/compare_revisions.py 2bbabd4 --out .eval/web-20261230-measured --runs 7 --iterations 1000
```

[对照脚本](../eval/performance/compare_revisions.py) 用 Git 归档在临时目录展开旧版运行代码，两个版本使用同一份评测脚本、
同一个 Python 环境和相同参数。隔轮交换先后顺序，各次测量独立起进程，不切分支。模拟模型与临时日志不需要密钥。
默认 5 轮，每项微基准每轮 200 个样本。上面命令增加采样数，降低微秒级操作受系统调度波动的影响。

- 先打开自动生成的 `comparison.md` 看变化、最差一轮和超线项。自动验收可读取 `comparison.json` 的
  `passed` 和两组 `regressions`。每对原始数据保存在 `benchmark-before-1.json`、
  `benchmark-after-1.json` 和对应的 `concurrency-*.json` 等文件中。报告留在忽略目录，提交文档时附复现命令。
- 每轮先计算均值、p50 和 p95，分别对每个版本的各轮统计量取中位数。p95 用排序后的线性插值，
  `baseline_worst` 和 `candidate_worst` 给出各轮 p95 中的最大值，便于发现偶发卡顿。
- `relative_change = (候选 − 基线) / 基线`。耗时越低越好，吞吐越高越好。基线为零且候选非零时不报虚假百分比。
  默认延迟的任一均值、p50、p95 增长超过 10%，或任一档吞吐下降超过 10%，脚本退出 1。可以显式传 `--max-regression`。
- 缺测、不同参数或软件环境、未完成、串会话、日志不一致都不能算通过。命令出错或报告无效时先检查错误信息。
  相同的 Python 版本和系统标识不能证明硬件相同，横向比较仍需用同一台机器并控制后台负载。

## 分项定位

[微基准](../eval/performance/benchmark.py) 默认从 10,000 条合成历史开始。单独运行时加 `--web-sessions 100` 才会测 Web。
[多会话压测](../eval/performance/concurrency.py) 的 `--iterations` 指每个并发档位的批数，在对照脚本中对应 `--batches`。

```sh
conda run --no-capture-output -n agent-demo python eval/performance/benchmark.py --messages 10000 --iterations 200 --web-sessions 100 --json .eval/web-micro.json
conda run --no-capture-output -n agent-demo python eval/performance/concurrency.py --iterations 20 --delay-ms 50 --json .eval/web-concurrency.json
```

| 微基准 | 每个样本计入的工作 |
|---|---|
| `projection_hot` | 读取已维护的模型历史并返回独立列表，含引用复制 |
| `request_messages` | 生成无额外状态的不可变请求消息元组，旧版先复制列表再冻结 |
| `append_then_projection` | 追加一条用户消息并读取新的独立列表，历史随采样增长 |
| `usage_totals_hot` | 读取会话 token 总账的副本，连续 32 次取每次平均耗时 |
| `in_memory_append` | 纯内存追加，连续 32 次取每次平均耗时 |
| `runtime_status` | 生成没有待办和后台任务时的这两项状态，不含工作区扫描，连续 32 次取每次平均耗时 |
| `stream_assembly` | 合并 2,048 个有正文和推理的固定增量，不含网络或浏览器绘制 |
| `web_append_title_check` | 在未命名的长会话追加用户消息，判断是否应生成标题，不调用标题模型 |
| `web_session_list_hot` | 预热后读取同一工作区下多份日志摘要并校验目录，含文件版本检查，不含 HTTP |

短操作的批量大小记在 `parameters.short_batch`。这三项的 p95 是每批平均耗时的 p95，
无法代表单次极端慢调用。脚本拒绝直接比较不同批量的报告。其他项目仍然逐次计时。

多会话通过进程内 ASGI 调用 `/chat`，覆盖 SSE 生成、真实临时文件写入和会话调度。每档 1、2、3 个独立会话，
每档先预热一批，再按批并发发送。默认每次模型固定等待 50 毫秒，每档测 20 批，一轮共 120 次计时请求。
`levels.*.total_ms` 是单个成功请求从发送到响应体完整返回的耗时，`turns_per_minute` 是成功数乘 60 除以实测批次总秒数。
它不含公网传输和页面绘制。检查 `peak_model_concurrency` 是否达到档位，确认模型等待确实重叠。
汇总的 `concurrency.checks` 中，`min_peak_by_level` 保留每档各轮峰值的最小值，避免用最好的一轮代替全部。
再看 `completion_rate` 是否为 1、`failed`、`isolation_errors`、`log_mismatches` 是否为零。
流中的提交身份、用户消息和回答逐一核对，计时结束后再逐个重放日志。同一会话的重复发送、取消和排队由功能测试覆盖。

### 分清模型等待与框架工作

固定 50 毫秒只表示向事件循环请求等待 50 毫秒，重新获得执行机会可能更晚。压测为每次成功请求
按提交标识配对四个时间点，全部使用同一把单调时钟。观察 `levels` 里的四项分布或报告中的分段表。

| 诊断项 | 时间边界 |
|---|---|
| `before_model_ms` | 发起 ASGI 请求到模拟模型开始等待，包含路由、会话打开、提示词和请求准备 |
| `model_wait_ms` | 模型开始等待到实际恢复执行，包含定时器与事件循环重新调度 |
| `after_model_ms` | 模型恢复到客户端收到完整响应，包含消息记账和 SSE 收尾 |
| `outside_model_ms` | 每个请求先把等待前后相加，再对所有样本计算分位数 |

脚本核对各段样本数和平均值之和。不同阶段的 p95 可能来自不同请求，不能相加或相减。
等待外耗时含进程内客户端，等待段也可能受其他会话阻塞事件循环影响。分段帮助定位，
原有端到端门槛仍然生效。对长尾有疑问时用 `--batches 100` 扩大样本，并保留较小样本报告。

已有两份同参数报告可以用 [compare.py](../eval/performance/compare.py) 单独对比，重复传入 `--pair 基线文件 候选文件` 可追加轮次。

```sh
conda run --no-capture-output -n agent-demo python eval/performance/compare.py .eval/web-20261230-measured/benchmark-before-1.json .eval/web-20261230-measured/benchmark-after-1.json --pair .eval/web-20261230-measured/benchmark-before-2.json .eval/web-20261230-measured/benchmark-after-2.json --json .eval/web-pair.json
```

## 用已有会话判断时间花在哪里

[日志分析](../eval/performance/log_metrics.py) 逐会话读取本地 JSONL，不发起模型请求，不修改源文件。
先按 `models` 区分模拟与真实供应商，再按相似任务、上下文长度和缓存情况比较。每个时间对象含 `samples`、
`avg_ms`、`p50_ms` 和 `p95_ms`。没有样本时统计值为 `null`，不能当成零毫秒。

```sh
conda run --no-capture-output -n agent-demo python eval/performance/log_metrics.py .sessions --json .eval/ux-review-1229/logs.json
```

| 字段 | 如何解读 |
|---|---|
| `requests.prepare_ms` | 本步准备到进入模型流，含消息投影、请求构造和请求头记账 |
| `requests.ttft_ms` | 进入模型流到首个有内容的正文、推理或工具调用增量。只有用量的帧不计 |
| `requests.stream_ms` | 从进入模型流到流结束，包含处理增量的时间 |
| `requests.frame_work_ms` | 框架消费已收到的帧、拼装和派发所花的时间 |
| `requests.client_wait_ms` | 流耗时扣除帧处理，仍包含客户端、网络和模型等待 |
| `requests.finalize_ms` | 流结束到完成响应组装与消息记账 |
| `requests.framework_ms` | 准备、帧处理和收尾之和。优先查看这个指标及其各组成项的 p95 |
| `requests.framework_share` | 有完整计时的请求中，框架时间之和除以准备、整段流和收尾的合计时间 |
| `requests.output_tokens_per_second` | 能配对的输出 token 总数除以相应流的总秒数，包含首帧等待 |
| `requests.total_ms` | 日志中从 `request/header` 到对应 `assistant/message` 的时间，等同 `header_to_message_ms` |
| `requests.infrastructure_overhead_ms` | 上一项减流耗时，最小取零。漏掉写入请求头之前的准备，只作近似参考 |
| `requests.completion_rate` | 收到助手消息的请求占比，同时检查重试、失败、取消和未结束次数 |
| `tools.wait_ms` | 从工具调用到对应结果，包含调度和实际执行 |
| `turns.total_ms` | 从回合开始到结束，可覆盖多次请求和工具执行 |
| `tokens.cache_hit_rate` | 命中 token 占已知命中与未命中 token 总量的比例 |

旧日志只有 `assistant/stream.ms` 时，流指标包含收尾，另记在 `legacy_stream_and_finalize_ms`。
请求头与消息使用日志时间戳，各阶段耗时使用单调时钟，边界不同，不能把两套指标相加。
同样的框架耗时碰上更慢的 API 也会让占比下降。评价优化应同时报告绝对毫秒数、占比、完成率和样本数。
没有真实日志时标注缺测，离线数据只支持对应的本地结论。
