import { build } from 'esbuild'
import { readFile, writeFile } from 'node:fs/promises'
await build({
  entryPoints: ['src/main.tsx'],
  bundle: true,
  minify: true,
  format: 'iife',
  target: 'es2021',
  legalComments: 'eof',
  define: { 'process.env.NODE_ENV': '"production"' },
  outfile: '../sim/studio/static/studio.js'
})
const notices = await Promise.all(['react', 'react-dom', 'scheduler', 'lucide-react'].map(async name =>
  name + '\n\n' + (await readFile('node_modules/' + name + '/LICENSE', 'utf8')).trim()))
await writeFile('../sim/studio/static/notices.txt', notices.join('\n\n----\n\n') + '\n')
