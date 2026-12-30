# Web 前端投影模型

> 视觉层复用 `deepseek-ai/chat-demo`，状态与协议由 MyCoder 提供。浏览器只维护
> 服务端日志的投影，不把 DOM 或浏览器数据库当成第二份会话事实。

## 1. 分层

- `web/ui/src/services/api/mycoder.ts` 负责调用会话、历史、队列、审批、压缩和插队接口。
- `web/ui/src/services/api/ours.ts` 负责把 `/chat` 的 SSE 校验并解析成带判别字段的帧。
- `web/ui/src/services/chat/projection.ts` 负责把历史快照和实时帧转换成统一的消息、工具、checkpoint 结构。
- `web/ui/src/services/chat/store.ts` 负责会话缓存、当前会话、流式任务和面板状态。
- `web/ui/src/components/` 只读取投影渲染 DOM。工具、审批、todo、队列和上下文面板是独立的即时状态。

## 2. 历史投影

打开或切换会话时，前端直接使用 `POST /sessions/{sid}/switch` 返回的历史快照。
手动压缩后用 `GET /history?sid=…` 刷新该会话，避免改动其他标签页的焦点。两条路径按日志顺序恢复消息。

- `user` 行变成用户消息，优先使用服务端的 `rpc_id`，避免本地回显重复。
- `assistant` 行恢复正文、思考块和工具调用。
- `tool_result` 行按 `call_id` 挂回对应工具卡片。
- `checkpoint` 行变成压缩摘要卡，不参与普通回合消息的猜测。

历史投影结束后，队列、todo 和上下文占用从同一个快照恢复。若最后一轮中止、失败或被截断，
`last_issue` 从最近的 `turn/end` 提取原因。新一轮开始后不再展示上一轮的提示。
断流时收到的半截正文只在原页可见，刷新后保留失败原因。模型记忆里不会增加错误提示或未完成的调用。

## 3. 实时投影

`/chat` 以 SSE 输出结构化帧。`projectFrames` 按帧类型更新同一份消息结构：

| 帧 | 投影动作 |
| --- | --- |
| `user_message` | 服务端认领消息后消除本地回显，并把插队消息放到正确位置 |
| `request_start` | 新建一个流式 assistant 消息 |
| `checkpoint` | 根据日志里的 `user/message` 替换操作插入压缩卡片，并标出遮蔽范围 |
| `reasoning` / `chunk` | 追加思考或正文增量 |
| `tool_call` / `tool_result` | 按 `call_id` 创建和闭合工具卡片 |
| `approval_request` | 更新审批面板，不写入普通消息列表 |
| `queue_update` | 更新队列面板，按 placement 由组件决定位置 |
| `todo_update` | 更新 todo dock |
| `turn_end` | 关闭流式消息，刷新上下文占用，清理审批，按 `reason`、`code` 和 `http_status` 解释异常 |
| `session_title` | 更新当前会话标题 |

实时帧和历史行使用相同的 `Message`、`AgentTool` 和 checkpoint 结构。流式过程中只复制
受影响的消息，动画帧结束后仍可从完整投影重绘。

## 4. 本地回显与切会话

发送消息时先用本地生成的 `requestId` 画回显，再把同一个身份随请求提交。服务端回传
`user_message.rpc_id` 后，投影只保留 durable 消息。每个流持有自己的 `sid` 和
`AbortController`，切换会话不会把后续帧写到别的会话。

当前标签页只把活动会话 id 放进 `sessionStorage`，用于恢复界面焦点。会话正文、工具结果、
审批和队列都不放进浏览器存储。草稿按会话分开，仅保存在当前页面内存中。新会话创建较慢时，
只有提交的那份草稿能被清空。服务端拒绝消息时，原文与新输入一起保留。

侧栏搜索只筛选已加载的标题、ID 和工作区。空格分隔的关键词必须全部匹配，路径分隔符统一比较。
工作区选择器从会话列表取最近四个有效的非默认目录，确认时调用 `POST /workspaces/resolve`。
取消弹窗会中止预检，迟到的响应不会修改选择。

新版 `/ui/` 通过 `GET /sessions/activity` 读取服务端的 live seat 投影，在侧栏显示其他标签页的
运行、审批和压缩状态。标签页之间用 `BroadcastChannel` 发送会话 ID 和开始、结束、改名信号，
不传输会话正文、审批凭据或工具结果。观察页用 `GET /sessions?sid=…` 合并相应摘要，
只对当前选中的已结束会话拉取历史。改名时不必再传输整段消息。

若切换响应仍在路上，观察页等切换完成再取新历史。刷新期间可以编辑草稿，发送等快照就绪。
原页保留 SSE、审批和取消权。历史接口返回 404 表示席位已释放或会话已删除，保留可见内容和草稿，
停止重试该历史请求。临时网络故障按退避间隔重试。隐藏页暂停检查，空闲时无周期请求。

## 5. 入口与兼容页面

构建后的 `web/ui/dist/` 由 FastAPI 在 `/ui/` 托管，运行时不需要 Node。根路径 `/` 在有构建
产物时重定向到 `/ui/`。旧的单文件页面保留在 `/legacy`，方便对照同一份服务端日志。
浏览器每次访问会重新验证入口 HTML，未改变时可使用 304。文件名含内容哈希的脚本和样式可以长期缓存。
如果浏览器还保存着早期 `chat-demo` 的本地记录，可在新界面的设置中导出。
