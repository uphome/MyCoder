# 性能指标

这份文档定义可重复的性能口径。优化前后使用同一台机器、同一 Python 环境、同一参数
各跑一次基线和一次候选版本。记录 p50 与 p95，单次最快值不能作为结论。

## 离线基础设施基准

它不调用真实 API，测量会话投影和 token 账本身的开销。

```sh
conda run --no-capture-output -n agent-demo python eval/performance/benchmark.py \
  --messages 10000 --iterations 200 --json .eval/performance-after.json
```

保存基线后可以让脚本按 p50、p95 和平均值做门禁。

```sh
conda run --no-capture-output -n agent-demo python eval/performance/compare.py \
  .eval/performance-before.json .eval/performance-after.json --max-regression 0.10
```

输出中的指标含义如下。

| 指标 | 含义 | 关注点 |
|---|---|---|
| `projection_hot.p95_ms` | 已有缓存时重建模型消息列表的 p95 | 每次 API 请求前的稳定开销 |
| `append_then_projection.p95_ms` | 追加一条消息并得到新投影的 p95 | 新状态进入下一次 API 请求的开销 |
| `usage_totals_hot.p95_ms` | 读取会话 token 总账的 p95 | Web turn 结束和状态栏刷新开销 |
| `in_memory_append.p95_ms` | 追加事件和更新内存投影的 p95 | 日志事件进入框架的基础成本 |

默认验收口径是候选版本相对基线的 p95 不回退超过 10%，功能测试保持全绿。绝对毫秒数
会随 CPU、Python 版本和调试器变化，不能跨机器直接比较。

## 真实会话日志指标

```sh
conda run --no-capture-output -n agent-demo python eval/performance/log_metrics.py \
  .sessions --json .eval/performance-log.json
```

`log_metrics.py` 只读取日志，不再调用模型。它使用 `request/header`、`assistant/stream`、
`tool/call` 和 `tool/result` 的事件时间戳计算以下指标。

| 指标 | 计算 | 说明 |
|---|---|---|
| `requests.ttft_ms.p95` | 首个有内容增量的时间 | API 首 token 等待，越低越好 |
| `requests.stream_ms.p95` | 模型流从开始到结束 | 远端模型和网络耗时 |
| `requests.total_ms.p95` | request header 到响应汇总 | 用户看到的一次请求总耗时 |
| `requests.infrastructure_overhead_ms.p95` | `total_ms - stream_ms` | 本地提示词、事件、工具编排等开销 |
| `tools.wait_ms.p95` | `tool/call` 到对应 `tool/result` | 工具本身和工具调度等待 |
| `requests.completed / requests.count` | 有结束事件的请求比例 | 取消、错误和悬空请求需要单独调查 |
| `tokens.cache_hit_rate` | 命中 token / 命中与未命中 token | DeepSeek 缓存收益，不等同于延迟 |

`ttft_ms` 统计首个有内容的文本、思维链或工具调用增量。只有最终 usage 的空响应不会
伪造 TTFT。`infrastructure_overhead_ms` 是近似值，事件落盘和系统调度也会计入其中。

会话列表与上下文召回共用带文件版本校验的扫描索引。索引只在进程内缓存，日志被替换、截断
或追加后会重新校验版本，因此不会把旧工作区信息带到新会话。当前缓存没有 TTL，长期驻留且
会话数极多的宿主需要把缓存大小纳入容量监控。

## 多会话压测

使用 fake LLM 或固定响应服务压测基础设施，避免真实 API 波动污染结果。至少记录四个值。

| 指标 | 目标 |
|---|---|
| 并发 1、2、3 个会话的 turns/min | 随并发增加而上升，直到 CPU 或 API 连接池饱和 |
| 每个并发档位的 `requests.total_ms.p95` | 相比单会话增长不超过预设预算 |
| 不同会话的完成率 | 100%，一个会话取消不能影响另一个会话 |
| 同一会话重复发送的 409 或队列命中率 | 只能有一条活动流，不能出现双写日志 |

建议把每个并发档位重复 5 次，报告中位数和最差 p95。真实 API 压测需要遵守供应商
速率限制，不能把供应商限流误判为本地基础设施回退。

## 回归门槛

每个性能 PR 至少附带以下证据。

1. 离线基准的基线 JSON 与候选 JSON。
2. 真实日志指标中的 TTFT、总耗时和基础设施开销 p95。
3. 并发 1、2、3 会话的完成率和总耗时 p95。
4. `ruff`、`mypy`、`pytest` 和前端测试结果。

只看平均值会掩盖偶发卡顿。只看 API 总耗时也无法判断慢点来自模型、网络、工具还是本地
框架，因此这组指标要一起看。
