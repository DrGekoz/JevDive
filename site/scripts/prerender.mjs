// Renders the page to static HTML so it reads without JavaScript and loads fast.
import { readFileSync, writeFileSync, rmSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { resolve } from 'node:path'

const dist = resolve('dist')
const { render } = await import(pathToFileURL(resolve('dist-ssr/entry-server.js')).href)
const template = readFileSync(resolve(dist, 'index.html'), 'utf8')
if (!template.includes('<!--app-->')) throw new Error('index.html is missing the <!--app--> marker')
writeFileSync(resolve(dist, 'index.html'), template.replace('<!--app-->', render()))
rmSync(resolve('dist-ssr'), { recursive: true, force: true })
console.log('prerendered dist/index.html')
