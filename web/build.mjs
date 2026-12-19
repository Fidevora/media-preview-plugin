import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import esbuild from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const outHtml = path.resolve(__dirname, '../ui/app.html');
const cssPath = path.resolve(__dirname, 'src/style.css');
const entryJs = path.resolve(__dirname, 'src/app.js');

const css = fs.readFileSync(cssPath, 'utf8');
const built = await esbuild.build({
  entryPoints: [entryJs],
  bundle: true,
  format: 'iife',
  platform: 'browser',
  target: ['es2020'],
  minify: true,
  write: false,
});

const js = built.outputFiles[0].text;
// Prevent literal "</script>" inside bundled code from closing the script tag
const safeJs = js.replace(/<\/script>/gi, '<\\/script>');

const html = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>视频与音频本地预览</title>
  <style>${css}</style>
</head>
<body>
  <div id="root"></div>
  <script>${safeJs}</script>
</body>
</html>
`;

fs.mkdirSync(path.dirname(outHtml), { recursive: true });
fs.writeFileSync(outHtml, html, 'utf8');
console.log(`Built ${outHtml} (${(Buffer.byteLength(html, 'utf8') / 1024).toFixed(1)} KB)`);
