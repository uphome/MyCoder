// 由同一个 Node 进程加载全部协议测试，避免 test-isolation 在不同 Node 版本之间改名。
await import('./resolve-typescript.mjs')
await import('./chat-projection.test.mjs')
await import('./chat-stream.test.mjs')
await import('./chat-store.test.mjs')
await import('./chat-sessions.test.mjs')
