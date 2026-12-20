import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { expect, it } from 'vitest'
import { baseUrl, curlSnippet, laravelSnippets, nodeSnippet, PLACEHOLDER_ASSISTANT, PLACEHOLDER_URL } from './snippets'

const assistant='7980fb38-c90b-42b3-8749-ff058d728596'
it('accepts only plain http(s) base URLs',()=>{
  expect(baseUrl('https://api.example.com/')).toBe('https://api.example.com')
  expect(baseUrl('http://127.0.0.1:5173/sanad/')).toBe('http://127.0.0.1:5173/sanad')
  for(const bad of ['javascript:alert(1)','ftp://x','https://u:p@x.com','https://x.com/?a=1','https://x.com/#h',"https://x.com/a'b",'not a url'])
    expect(baseUrl(bad)).toBeNull()
})
it('fills URL and assistant into every snippet and never includes a secret',()=>{
  const all=[curlSnippet('https://api.example.com/',assistant),nodeSnippet('https://api.example.com',assistant),...laravelSnippets('https://api.example.com',assistant)]
  for(const s of all) expect(s.code).not.toMatch(/mr_live_[a-f0-9]{12}_/)
  expect(all[0].code).toContain(`'https://api.example.com/api/v1/chat'`)
  expect(all[0].code).toContain(`"assistant_id":"${assistant}"`)
  expect(all.find(s=>s.id==='env')?.code).toContain(`SANAD_ASSISTANT_ID=${assistant}`)
  expect(()=>curlSnippet('https://x.com',"'; rm -rf /")).toThrow()
  expect(()=>curlSnippet("https://x.com/'",assistant)).toThrow()
})
it('docs/examples/laravel matches the Laravel snippets (UPDATE_EXAMPLES=1 rewrites them)',()=>{
  const root=resolve(__dirname,'../../docs/examples/laravel')
  for(const s of laravelSnippets(PLACEHOLDER_URL,PLACEHOLDER_ASSISTANT)){
    const file=resolve(root,s.id==='env'?'.env.example':s.id==='config'?'config/services.sanad.php':s.id==='routes'?'routes/web.sanad.php':s.file)
    if(process.env.UPDATE_EXAMPLES==='1'){ mkdirSync(dirname(file),{recursive:true}); writeFileSync(file,s.code) }
    expect(existsSync(file),file).toBe(true)
    expect(readFileSync(file,'utf8').replace(/\r\n/g,'\n')).toBe(s.code)
  }
})
