import { build, transform } from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const outDir = path.join(rootDir, 'skydive', 'mcp_app_dist');
fs.mkdirSync(outDir, { recursive: true });

const result = await build({
  entryPoints: [path.join(__dirname, 'src', 'main.js')],
  bundle: true,
  minify: true,
  format: 'esm',
  target: ['es2022'],
  write: false,
});

const jsCode = result.outputFiles[0].text;
const template = fs.readFileSync(path.join(__dirname, 'src', 'template.html'), 'utf-8');
const placeholder = '<!-- INLINE_BUNDLE -->';
if (!template.includes(placeholder)) {
  throw new Error('Missing <!-- INLINE_BUNDLE --> placeholder in template.html');
}

// Escape </script> defensively before inlining, and use a replacer FUNCTION so
// JS tokens like $` / $' / $& in minified bundles are NEVER expanded!
const safeJs = jsCode.replace(/<\/script>/gi, '<\\/script>');
const finalHtml = template.replace(placeholder, () => `<script type="module">\n${safeJs}\n</script>`);

// Post-build sanity checks: ensure exactly one HTML doc and syntactically valid inline JS
const htmlCount = (finalHtml.match(/<html\b/gi) || []).length;
const statusCount = (finalHtml.match(/id="status-text"/g) || []).length;
if (htmlCount !== 1 || statusCount !== 1) {
  throw new Error(`Corrupted HTML bundle detected: htmlCount=${htmlCount}, statusCount=${statusCount}`);
}
const scriptMatch = finalHtml.match(/<script type="module">\n([\s\S]*?)\n<\/script>/);
if (!scriptMatch) {
  throw new Error('Failed to verify inline <script type="module"> block');
}
await transform(scriptMatch[1], { loader: 'js' });

const outPath = path.join(outDir, 'index.html');
fs.writeFileSync(outPath, finalHtml, 'utf-8');
console.log(`Built single-file MCP App: ${outPath} (${(Buffer.byteLength(finalHtml) / 1024).toFixed(1)} KB, verified OK)`);
