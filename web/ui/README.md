# MyCoder 前端（web/ui）

**来源**：视觉层 fork 自 [deepseek-ai/chat-demo](https://github.com/deepseek-ai/chat-demo)（MIT），
fork 的 commit：`5d5dd754ebc1948e977ddb880a9eb5aa25f37b4c`。

**我们用它做什么**：只取 **UI 层**（组件、主题、Markdown/代码块/公式渲染、多语言）。
后端与协议**完全是我们自己的**（my_coder/）：agent loop、会话日志、压缩、召回、工具、审批、后台任务。
`src/services/api/ours.ts` 直接解析 MyCoder 的 `/chat` 事件流。
`src/services/chat/projection.ts` 把实时事件和历史快照投影成同一套消息，服务端的
`.sessions/*.jsonl` 是会话事实源。浏览器仅保存界面偏好和当前标签页选中的会话 ID。
旧版浏览器记录可从设置中的数据页导出。详见[前端投影模型](../../docs/subsystems/web-projection.md)。

**许可**：上游 LICENSE 原样保留在 LICENSE。修改过的部分同样按 MIT 处理。

## 构建

```sh
pnpm install
pnpm type
pnpm lint
pnpm test         # 协议测试使用 Node 22.18+ 的原生 TypeScript 支持，已用 Node 24 验证
pnpm build        # 产物在 dist/，由 FastAPI 在 /ui 托管（运行期零构建、零 Node）
pnpm dev          # http://localhost:8090，默认代理到 http://127.0.0.1:8000
```

构建产物随源码保存在 `dist/`。开发时可以用 `MYCODER_API_ORIGIN` 指定本地代理的后端地址。
