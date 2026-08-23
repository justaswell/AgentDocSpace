import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    // 端口标准：54930 段（后端 54930，前端管理后台 54931）
    port: 54931,
    proxy: {
      // 本机开发统一代理到 54930（后端 MCP + API）
      '/api': { target: process.env.VITE_API_TARGET || 'http://localhost:54930', changeOrigin: true },
      '/assets': { target: process.env.VITE_API_TARGET || 'http://localhost:54930', changeOrigin: true },
      // MCP streamable-HTTP（长连接/流式响应，供局域网 agent 接入）
      '/mcp': { target: process.env.VITE_API_TARGET || 'http://localhost:54930', changeOrigin: true },
    },
  },
  build: { outDir: 'dist' },
})
