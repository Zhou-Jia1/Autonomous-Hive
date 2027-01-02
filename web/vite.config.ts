import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react(), { name: "workspace-entry", configureServer(server) { server.middlewares.use((request, _response, next) => { const path = request.url?.split("?")[0]; const entries: Record<string, string> = { "/assistant/": "/assistant.html", "/security/": "/security.html", "/work-screen/": "/work-screen.html" }; if (path && entries[path]) request.url = request.url!.replace(path, entries[path]); next(); }); } }],
  build: { rollupOptions: { input: { main: 'index.html', report: 'report.html', enterprise: 'enterprise.html', platform: 'platform.html', coding: 'coding.html', assistant: 'assistant.html', security: 'security.html', workScreen: 'work-screen.html',
    zh: 'zh-index.html', zhReport: 'zh-report.html', zhCoding: 'zh-coding.html', zhWorkScreen: 'zh-work-screen.html' } } },
  server: { proxy: {
    "/api": process.env.HIVE_DEV_API_TARGET || "http://127.0.0.1:8000",
    "/legacy": process.env.HIVE_DEV_API_TARGET || "http://127.0.0.1:8000",
    "/console": process.env.HIVE_DEV_API_TARGET || "http://127.0.0.1:8000",
  } },
});
