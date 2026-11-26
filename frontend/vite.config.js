import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 개발 중에는 /api(실시간 위치, SSE)와 /static(차량 아이콘)을 백엔드(uvicorn :8000)로 넘긴다.
// 배포 때는 nginx가 같은 경로를 백엔드로 넘긴다. 브라우저는 시청 서버를 직접 부르지 않는다.
const BACKEND = process.env.ASANBIS_BACKEND || 'http://localhost:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: BACKEND, changeOrigin: true },
      '/static': { target: BACKEND, changeOrigin: true },
    },
  },
})
