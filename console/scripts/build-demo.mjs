// Build the self-contained simulator from the same console sources as the live UI.
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { build } from 'vite';

const root = fileURLToPath(new URL('../', import.meta.url));
const output = resolve(process.argv[2] ?? resolve(root, 'output/demo'));
const result = await build({
  root, mode: 'offline', base: './', publicDir: false, configFile: false, envDir: false,
  plugins: [react()],
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    write: false, minify: true, sourcemap: false, target: 'es2022',
    modulePreload: false, cssCodeSplit: false, assetsInlineLimit: 5_000_000,
    rolldownOptions: {
      input: resolve(root, 'src/offline.tsx'),
      output: { codeSplitting: false, format: 'es' },
    },
  },
});
const outputs = (Array.isArray(result) ? result : [result]).flatMap(r => r.output);
const chunk = outputs.find(item => item.type === 'chunk');
const style = outputs.find(item => item.fileName.endsWith('.css'));
// Rolldown can retain the current chunk in its metadata for a lazy import
// already inlined into this file. Reject any dependency the browser must load.
if (outputs.length !== 2 || !chunk || !style || chunk.imports.length || chunk.dynamicImports.some(id => id !== chunk.fileName) ||
    /\bimport\s*\(/.test(chunk.code) || chunk.code.includes(chunk.fileName) ||
    Object.keys(chunk.modules).some(name => /\/(WebSocketTransport|createTransport|main)\.tsx?$/.test(name))) {
  throw new Error('Expected an offline entry, one script, one style and no live transport.');
}
const script = chunk.code.replace(/\r\n?/g, '\n').replace(/<\/script/gi, text => text.replace('/', '\\/'));
const css = String(style.source);
if (/<\/style|@import/i.test(css) || [...css.matchAll(/url\((.+?)\)/g)].some(m => !/^["']?data:/.test(m[1]))) {
  throw new Error('Expected embedded fonts and images only.');
}

const sources = ['LICENSE', 'NOTICE', 'licenses/frontend.txt', 'console/public/licenses/OFL-IBMPlexMono.txt',
  'console/public/licenses/OFL-SpaceGrotesk.txt'];
const notices = (await Promise.all(sources.map(async name =>
  name + '\n\n' + await readFile(resolve(root, '..', name), 'utf8'))))
  .join('\n\n').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const digest = createHash('sha256').update(script).digest('base64');
const page = `<!doctype html>
<html lang="en" data-theme="night">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-${digest}'; connect-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'; worker-src 'none'">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="referrer" content="no-referrer">
  <meta name="theme-color" content="#0b0907">
  <title>Autonomous Hive · Interactive demo</title>
  <style>${css}</style>
</head>
<body>
  <div id="root"></div>
  <noscript>Enable JavaScript to run the simulation.</noscript>
  <dialog id="licenses" aria-labelledby="legal">
    <form method="dialog"><button autofocus>Close</button></form>
    <h2 id="legal">Autonomous Hive · Offline simulation</h2>
    <p>This preview uses the browser simulator from the Alveary console.</p>
    <pre>${notices}</pre>
  </dialog>
  <script type="module">${script}</script>
</body>
</html>
`;
await mkdir(output, { recursive: true });
await writeFile(resolve(output, 'Hive-demo.html'), page);
console.log('Hive-demo.html', Buffer.byteLength(page), 'bytes');
