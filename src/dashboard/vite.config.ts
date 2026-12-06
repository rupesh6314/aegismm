import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const gatewayUrl = process.env.VITE_GATEWAY_URL ?? 'http://127.0.0.1:8090';
const gatewayWs = gatewayUrl.replace(/^http/, 'ws');

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (id.includes('d3-') || id.includes('victory-')) return 'charts-d3';
          if (id.includes('recharts')) return 'recharts-core';
          if (id.includes('lucide-react')) return 'icons';
          return undefined;
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: gatewayUrl,
        changeOrigin: true,
      },
      '/ws': {
        target: gatewayWs,
        ws: true,
      },
    },
  },
});
