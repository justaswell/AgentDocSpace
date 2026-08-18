# WIKI 弹窗复制提示词失败修复方案

> 日期：2026-08-18 ｜ 状态：待评审 ｜ 修复执行：reasonix

## 1. 问题

`web/src/views/Docs.vue` 的 `copyWikiPrompt()` 只调用 `navigator.clipboard.writeText()`。该 API 要求**安全上下文**（HTTPS 或 localhost），而管理后台实际部署形态是 `http://<IP>:端口` 访问（非安全上下文）→ 复制必然失败，只弹「复制失败，请手动全选复制」。

开发环境（localhost:5173）属安全上下文，因此冒烟时未暴露；部署后 100% 复现。

## 2. 修复方案（三层降级）

替换 `copyWikiPrompt()`（`Docs.vue` 第 146–153 行），保留第 93 行的 readonly 文本域（作为最终兜底的全选目标，可给该 `el-input` 加 `ref` 便于定位）：

```js
function copyWikiPrompt() {
  const text = wikiPrompt.value
  const ok = () => ElMessage.success('已复制提示词，粘贴给本地 agent 执行')
  const fallback = () => {
    // ② execCommand 降级：http://IP 下可用（模拟选中 + Ctrl+C，无需安全上下文）
    try {
      const tmp = document.createElement('textarea')
      tmp.value = text
      tmp.style.cssText = 'position:fixed;opacity:0'
      document.body.appendChild(tmp)
      tmp.select()
      const done = document.execCommand('copy')
      document.body.removeChild(tmp)
      if (done) return ok()
    } catch { /* 继续兜底 */ }
    // ③ 最终兜底：自动全选提示词文本域 + 提示 Ctrl+C（把"手动全选"变自动）
    const input = document.querySelector('.wiki-prompt-input textarea')
    if (input) input.select()
    ElMessage.warning('复制失败，已帮你全选提示词，请按 Ctrl+C 复制')
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(ok).catch(fallback)
  } else {
    fallback()  // ① 非安全上下文直接走降级
  }
}
```

提示词文本域的 `el-input` 增加 `class="wiki-prompt-input"`（模板第 93 行），供第 ③ 级定位。

## 3. 验证

| 场景 | 预期 |
|---|---|
| localhost 开发环境 | `navigator.clipboard` 路径复制成功（原有行为不变） |
| http://IP 部署环境 | execCommand 路径复制成功，ElMessage.success |
| 极端失败（execCommand 返回 false） | 自动全选文本域 + 提示按 Ctrl+C |
| 回归 | `cd web && npm run build` 通过 |

## 4. 范围

仅改 `web/src/views/Docs.vue` 一个函数 + 一行模板 class；不动后端、不动其他页面。
