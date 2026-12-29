// Build a self-contained, sample-only player. No auth client or project data in this entry.
import { build } from 'vite';
import react from '@vitejs/plugin-react';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const output = resolve(process.argv[2] ?? resolve(root, 'output/replay'));
const result = await build({
  root, publicDir: false, configFile: false, envFile: false, plugins: [react()],
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    write: false, minify: 'esbuild', sourcemap: false, target: 'es2022',
    lib: { entry: resolve(root,'src/replay/offline.tsx'), name: 'HiveReplay', formats: ['iife'] },
  },
});
const chunks = (Array.isArray(result) ? result : [result]).flatMap(r => r.output);
const js = chunks.find(p => p.type === 'chunk');
const css = chunks.find(p => p.type === 'asset' && p.fileName.endsWith('.css'));
if (chunks.length !== 2 || !js || !css || js.imports.length || js.dynamicImports.length ||
    /\/api\/|MissionReplay\.tsx|\bfetch\s*\(/.test(js.code) || /@import|url\s*\(/i.test(css.source)) {
  throw new Error('The player must have one script and one style with no remote dependencies.');
}
const notices = [];
for (const name of ['react','react-dom','scheduler','lucide-react']) {
  const directory = resolve(root,'node_modules',name);
  const meta = JSON.parse(await readFile(resolve(directory,'package.json'),'utf8'));
  notices.push(name+' '+meta.version+'\n'+await readFile(resolve(directory,'LICENSE'),'utf8'));
}
const licenses = notices.join('\n\n').replaceAll('&','&amp;').replaceAll('<','&lt;');
const html = [
  '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
  '<meta name="viewport" content="width=device-width, initial-scale=1">',
  '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; connect-src \'none\'; base-uri \'none\'; form-action \'none\'">',
  '<meta name="referrer" content="no-referrer"><title>Hive · Mission replay</title>',
  '<style>'+css.source+'</style></head><body><div id="root"></div>',
  '<noscript>此离线演练需要 JavaScript。 Enable JavaScript to play the offline example.</noscript>',
  '<template id="third-party-notices">'+licenses+'</template>',
  '<script>'+js.code.replaceAll(/<\/script/gi,'<\\/script')+'</script></body></html>\n',
].join('\n');
await mkdir(output, { recursive: true });
await writeFile(resolve(output, 'Hive-replay.html'), html, { flag: 'wx' });
console.log('Offline replay written to', output);
