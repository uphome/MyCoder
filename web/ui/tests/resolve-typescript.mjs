import { existsSync } from 'node:fs'
import { registerHooks } from 'node:module'

// 源码使用 NodeNext 的 .js 导入名。测试直接读取 .ts，只在项目源码内模拟 Rspack 的后缀解析。
const source = new URL('../src/', import.meta.url).href
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(source) && specifier.startsWith('.') && specifier.endsWith('.js')) {
      const file = new URL(specifier.slice(0, -3) + '.ts', context.parentURL)
      if (existsSync(file)) {
        return nextResolve(file.href, context)
      }
    }
    return nextResolve(specifier, context)
  },
})
