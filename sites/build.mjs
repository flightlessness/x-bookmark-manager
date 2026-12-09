import { mkdir, readFile, writeFile, copyFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
process.chdir(fileURLToPath(new URL('.', import.meta.url)));
await mkdir('dist/server', { recursive: true });
await mkdir('dist/.openai', { recursive: true });
const assets = {};
for (const name of ['index.html', 'app.js', 'style.css']) {
    assets[name] = await readFile('worker/' + name, 'utf8');
}
const worker = await readFile('worker/server.mjs', 'utf8');
await writeFile('dist/server/index.js', 'const assets = ' + JSON.stringify(assets) + ';\n' + worker);
await copyFile('.openai/hosting.json', 'dist/.openai/hosting.json');
