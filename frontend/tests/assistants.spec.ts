import { expect,test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'
const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`
const org={id:id(1),name:'Nour',slug:'nour',role:'OWNER'}
const other={...org,id:id(2),name:'Cedar',slug:'cedar'}
const kb={id:id(3),name:'Policies',public_id:'Policies',status:'ACTIVE',content_epoch:1}
const initial={id:id(4),org_id:org.id,kb_id:kb.id,name:'Support',public_id:'Support',status:'DRAFT',revision:1,
  settings:{language:'en',tone:'professional',fallback:'No supported answer.',top_k:3,score_threshold:null}}
const reply={request_id:id(5),conversation_id:id(6),message_id:id(7),status:'answered',answer:'Open on Friday.',
  sources:[{chunk_id:id(8),document_name:'policy.txt',page:2,text:'The office opens Friday. <img src=x onerror=alert(1)>'}],
  usage:{input_tokens:10,output_tokens:3,total_tokens:13},timing:{retrieval_ms:12,generation_ms:30}}
const pageOf=(items:unknown[])=>({items,page:1,page_size:20,total_pages:items.length?1:0})
async function setup(page:Page,role='OWNER',status='DRAFT'){
  let assistant={...initial,status,settings:{...initial.settings}}
  const writes:{method:string;body:any}[]=[]
  await page.route('**/api/v1/**',async route=>{
    const req=route.request();const path=new URL(req.url()).pathname
    if(path.endsWith('/auth/login'))return route.fulfill({json:{access_token:'a'.repeat(43),refresh_token:'b'.repeat(43),token_type:'bearer',expires_in:900}})
    if(path.endsWith('/me'))return route.fulfill({json:{id:id(9),email:'owner@example.test',memberships:[{...org,role},other]}})
    if(path.endsWith('/knowledge-bases'))return route.fulfill({json:pageOf([kb])})
    if(path.endsWith('/assistants')&&req.method()==='GET')return route.fulfill({json:pageOf([assistant])})
    if(path.endsWith('/assistants')&&req.method()==='POST'){
      const body=req.postDataJSON();writes.push({method:'POST',body});assistant={...assistant,...body,status:'DRAFT',revision:1}
      return route.fulfill({status:201,json:assistant})
    }
    if(path.endsWith(`/assistants/${assistant.id}`)){
      if(req.method()==='PATCH'){
        const body=req.postDataJSON();writes.push({method:'PATCH',body})
        if(body.expected_revision!==assistant.revision)return route.fulfill({status:409,json:{}})
        assistant={...assistant,...body,settings:{...assistant.settings,...body.settings},status:body.status||'DRAFT',revision:assistant.revision+1}
      }
      return route.fulfill({json:assistant})
    }
    if(path.endsWith('/playground/chat'))return route.fulfill({json:reply})
    // EXT-01.3.B: owners/admins also load the tool grants panel.
    if(path.endsWith('/tools'))return route.fulfill({json:pageOf([])})
    if(path.endsWith('/tool-grants'))return route.fulfill({json:{assistant_id:initial.id,items:[]}})
    return route.fulfill({status:404,json:{}})
  })
  await signIn(page,'/app/nour/assistants')
  await expect(page.getByRole('heading',{name:'Support',exact:true})).toBeVisible()
  return writes
}
async function configure(page:Page){
  await page.getByRole('link',{name:'Support'}).click()
  await expect(page.getByLabel('Assistant name',{exact:true})).toHaveValue('Support')
  await expect(page.getByLabel('Knowledge base',{exact:true})).toBeEnabled()
}
/** The two tabs of an assistant: its settings, and the Playground. */
const tabs=(page:Page)=>page.getByRole('navigation',{name:'Support'})
async function playground(page:Page){
  await configure(page)
  await tabs(page).getByRole('link',{name:'Playground'}).click()
  await expect(page).toHaveURL(`/app/nour/playground/${initial.id}`)
  await expect(page.getByLabel('Your message',{exact:true})).toBeVisible()
}
async function send(page:Page,text='When do you open?'){
  await page.getByLabel('Your message',{exact:true}).fill(text)
  await page.getByRole('button',{name:'Send message',exact:true}).click()
}

test('create, edit complete settings and explicitly publish/unpublish saved revisions',async({page})=>{
  const writes=await setup(page)
  await page.getByRole('button',{name:'New assistant',exact:true}).click()
  const form=page.getByRole('form',{name:'Create assistant',exact:true})
  await form.getByLabel('Assistant name').fill('New support')
  await expect(form.getByLabel('Knowledge base',{exact:true})).toHaveValue(kb.id)  // the only one there is
  await form.getByRole('button',{name:'Create assistant',exact:true}).click()
  await expect(page.getByRole('heading',{name:'New support',exact:true})).toBeVisible()
  await expect(page).toHaveURL(`/app/nour/assistants/${initial.id}`)
  await page.getByLabel('Answer language').selectOption('ar')
  await page.getByLabel('Tone',{exact:true}).selectOption('friendly')
  await page.getByLabel('Fallback answer').fill('لا توجد إجابة مدعومة.')
  await page.getByText('Advanced settings',{exact:true}).click()
  await page.getByLabel('Retrieved chunks').fill('5')
  await page.getByLabel('Minimum score (optional)').fill('0.3')
  await expect(page.getByLabel('Reuse identical answers for a few minutes')).not.toBeChecked()
  await page.getByLabel('Reuse identical answers for a few minutes').check()
  await expect(page.getByRole('button',{name:'Publish assistant',exact:true})).toBeDisabled()
  await page.getByRole('button',{name:'Save changes',exact:true}).click()
  await expect(page.getByRole('button',{name:'Publish assistant',exact:true})).toBeEnabled()
  await page.getByRole('button',{name:'Publish assistant',exact:true}).click()
  await expect(page.getByRole('button',{name:'Unpublish assistant',exact:true})).toBeVisible()
  await page.getByRole('button',{name:'Unpublish assistant',exact:true}).click()
  await expect(page.getByRole('button',{name:'Publish assistant',exact:true})).toBeVisible()
  expect(writes[0].body).toMatchObject({name:'New support',public_id:expect.stringMatching(/^Newsupport[\da-f]{6}$/),kb_id:kb.id})
  expect(writes[0].body).not.toHaveProperty('status')
  expect(writes[1].body).toMatchObject({expected_revision:1,settings:{language:'ar',tone:'friendly',top_k:5,score_threshold:.3,answer_cache:true}})
  expect(writes[2].body).toEqual({expected_revision:2,status:'PUBLISHED'})
})

test('a published assistant stays online when its changes are saved, unless a draft is asked for',async({page})=>{
  const writes=await setup(page,'OWNER','PUBLISHED')
  await configure(page)
  await expect(page.getByRole('button',{name:'Save and publish',exact:true})).toBeDisabled()  // nothing to save
  await page.getByLabel('Tone',{exact:true}).selectOption('friendly')
  await expect(tabs(page).getByRole('button',{name:'Playground'})).toBeDisabled()  // it answers from the saved settings
  await page.getByRole('button',{name:'Save and publish',exact:true}).click()
  await expect(page.getByRole('status')).toHaveText('Assistant saved.')
  await expect(page.getByRole('button',{name:'Unpublish assistant',exact:true})).toBeEnabled()
  await page.getByLabel('Tone',{exact:true}).selectOption('concise')
  await page.getByRole('button',{name:'Save as a draft',exact:true}).click()
  await expect(page.getByRole('button',{name:'Publish assistant',exact:true})).toBeEnabled()
  expect(writes.map(w=>[w.body.expected_revision,w.body.settings.tone,w.body.status])).toEqual([[1,'friendly','PUBLISHED'],[2,'concise',undefined]])
})

test('with one assistant the Playground opens it at once, and back leaves it again',async({page})=>{
  await setup(page)
  await page.getByRole('navigation',{name:'Menu'}).getByRole('link',{name:'Playground',exact:true}).click()
  await expect(page).toHaveURL(`/app/nour/playground/${initial.id}`)
  await expect(page.getByLabel('Your message',{exact:true})).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL('/app/nour/assistants')
  await expect(page.getByRole('link',{name:'Support'})).toBeVisible()
})

test('draft chat shares owned conversation and renders citations, excerpts, tokens and latency safely',async({page})=>{
  const writes=await setup(page)
  const bodies:any[]=[]
  await page.route('**/playground/chat',route=>{bodies.push(route.request().postDataJSON());return route.fulfill({json:reply})})
  await playground(page);await send(page)
  await expect(page.getByText(reply.answer,{exact:true})).toBeVisible()
  await page.getByText('policy.txt · Page 2 · Read excerpt',{exact:true}).click()
  await expect(page.getByText(reply.sources[0].text,{exact:true})).toBeVisible()
  await expect(page.locator('img')).toHaveCount(0)
  await expect(page.getByText('Tokens: 13',{exact:false})).toBeVisible()
  await send(page,'And next week?')
  await expect(page.locator('.chat-turns > li')).toHaveCount(2)
  expect(bodies[0]).not.toHaveProperty('conversation_id')
  expect(bodies[0]).not.toHaveProperty('history')
  expect(bodies[1].conversation_id).toBe(reply.conversation_id)
  expect(writes).toHaveLength(0)
})

test('answer-not-found displays literal fallback and unknown tokens without invented sources',async({page})=>{
  await setup(page)
  await page.route('**/playground/chat',route=>route.fulfill({json:{...reply,status:'answer_not_found',answer:'No supported answer.',sources:[],usage:{input_tokens:null,output_tokens:null,total_tokens:null}}}))
  await playground(page);await send(page,'Unknown information?')
  await expect(page.getByText('No supported answer.',{exact:true})).toBeVisible()
  await expect(page.getByText('Tokens: Unknown',{exact:false})).toBeVisible()
  await expect(page.getByRole('region',{name:'Sources',exact:true})).toHaveCount(0)
})

test('explicit retry preserves key/payload and never duplicates the question',async({page})=>{
  await setup(page)
  const calls:{key:string;body:any}[]=[]
  await page.route('**/playground/chat',route=>{
    calls.push({key:route.request().headers()['idempotency-key'],body:route.request().postDataJSON()})
    return calls.length===1?route.abort('failed'):route.fulfill({json:reply})
  })
  await playground(page);await send(page)
  await expect(page.getByRole('button',{name:'Retry request',exact:true})).toBeVisible()
  await page.getByRole('button',{name:'Retry request',exact:true}).click()
  await expect(page.getByText(reply.answer,{exact:true})).toBeVisible()
  expect(calls).toHaveLength(2);expect(calls[0]).toEqual(calls[1])
  await expect(page.locator('.chat-turns > li')).toHaveCount(1)
  await page.getByRole('button',{name:'New conversation',exact:true}).click()
  await expect(page.locator('.chat-turns > li')).toHaveCount(0)
})

test('revision conflict keeps edits and requires explicit reload without patch retry',async({page})=>{
  await setup(page);await configure(page)
  let patches=0
  await page.route(`**/assistants/${initial.id}`,route=>{
    if(route.request().method()==='PATCH'){patches++;return route.fulfill({status:409,json:{detail:'private diagnostic'}})}
    return route.fulfill({json:{...initial,name:'Changed elsewhere',revision:2}})
  })
  await page.getByLabel('Assistant name').fill('My edit')
  await page.getByRole('button',{name:'Save changes',exact:true}).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.getByLabel('Assistant name')).toHaveValue('My edit')
  expect(patches).toBe(1)
  await page.getByRole('button',{name:'Refresh',exact:true}).click()
  await expect(page.getByLabel('Assistant name')).toHaveValue('Changed elsewhere')
})

for(const role of ['VIEWER','EDITOR'])test(`${role} sees appropriate configuration and publishing permissions`,async({page})=>{
  await setup(page,role)
  await expect(page.getByRole('button',{name:'New assistant',exact:true})).toHaveCount(role==='VIEWER'?0:1)
  await page.getByRole('link',{name:'Support'}).click()
  await expect(page.getByLabel('Assistant name')).toHaveValue('Support')
  await expect(page.getByRole('button',{name:'Publish assistant',exact:true})).toHaveCount(0)
  if(role==='VIEWER'){
    await expect(page.getByLabel('Assistant name')).toBeDisabled()
    await expect(page.getByRole('link',{name:'Playground'})).toHaveCount(0)
  }else{
    await page.getByLabel('Assistant name').fill('Sales')
    await expect(page.getByRole('button',{name:'Save changes',exact:true})).toBeEnabled()
  }
})

test('changing org while chat is pending cancels and hides the previous conversation',async({page})=>{
  await setup(page)
  let entered!:()=>void;const started=new Promise<void>(r=>{entered=r})
  let release!:()=>void;const gate=new Promise<void>(r=>{release=r})
  await page.route('**/playground/chat',async route=>{entered();await gate;await route.fulfill({json:reply}).catch(()=>{})})
  await playground(page);await send(page,'Private old-org question');await started
  const theirs={...initial,org_id:other.id,name:'Other assistant'}
  await page.route(`**/organizations/${other.id}/assistants*`,route=>route.fulfill({json:pageOf([theirs])}))
  await page.route(`**/organizations/${other.id}/assistants/*`,route=>route.fulfill({json:theirs}))
  await page.getByLabel('Organization',{exact:true}).selectOption(other.id);release()
  await expect(page.getByRole('heading',{name:'Other assistant',exact:true})).toBeVisible()
  await expect(page.getByText('Private old-org question',{exact:true})).toHaveCount(0)
  await expect(page.getByText(reply.answer,{exact:true})).toHaveCount(0)
})

test('usage admission error is explicit and Arabic mobile chat remains usable',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  await setup(page);await playground(page)
  await page.route('**/playground/chat',route=>route.fulfill({status:503,json:{error:{code:'unavailable',message:'internal configuration'}}}))
  await send(page)
  await expect(page.getByRole('alert')).toContainText('usage enforcement')
  await page.getByRole('button',{name:'New conversation',exact:true}).click()
  await page.route('**/playground/chat',route=>route.fulfill({json:{...reply,answer:'المكتب مفتوح يوم الجمعة.'}}))
  await page.getByRole('button',{name:'العربية'}).click()
  await page.getByLabel('رسالتك',{exact:true}).fill('إمتى المكتب بيفتح؟')
  await page.getByRole('button',{name:'ابعت الرسالة',exact:true}).click()
  await expect(page.getByText('المكتب مفتوح يوم الجمعة.',{exact:true})).toBeVisible()
  await expect(page.locator('html')).toHaveAttribute('dir','rtl')
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  await page.screenshot({path:'test-results/mr27-playground-ar-mobile.png',fullPage:true})
})

test('native tool answer displays public API provenance instead of document citations',async({page})=>{
  await setup(page)
  await page.route('**/playground/chat',route=>route.fulfill({json:{...reply,answer:'The service is operational.',sources:[],tool_results:[{
    tool:'service_info',tool_id:id(11),revision:2,executed_at:'2026-12-20T10:00:00Z',
    result:{service_name:'Support',status:'operational',message:'Available <img src=x onerror=alert(1)>'},
  }]}}))
  await playground(page);await send(page,'Current operational status?')
  const evidence=page.getByRole('region',{name:'Service API result',exact:true})
  await expect(page.getByText('The service is operational.',{exact:true})).toBeVisible()
  await expect(evidence.locator('details')).not.toHaveAttribute('open')
  await expect(page.getByText('Fetched at:',{exact:false})).not.toBeVisible()
  await evidence.locator('summary').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByText('Available <img src=x onerror=alert(1)>',{exact:true})).toBeVisible()
  await expect(page.getByRole('region',{name:'Sources',exact:true})).toHaveCount(0)
  await expect(page.locator('img')).toHaveCount(0)
  await expect(page.getByText('Fetched at:',{exact:false})).toBeVisible()
  await page.getByRole('button',{name:'العربية'}).click()
  await expect(page.getByRole('region',{name:'نتيجة API الخدمة',exact:true})).toBeVisible()
  await page.getByRole('region',{name:'نتيجة API الخدمة',exact:true}).locator('summary').click()
  await expect(page.getByText('Available <img src=x onerror=alert(1)>',{exact:true})).not.toBeVisible()
  await expect(page.getByText('The service is operational.',{exact:true})).toBeVisible()
})

test('catalog tool answer shows the tool name, arguments and projected result as text',async({page})=>{
  await setup(page)
  await page.route('**/playground/chat',route=>route.fulfill({json:{...reply,answer:'Branch 12 is open.',sources:[],tool_results:[{
    tool:'catalog',tool_id:id(12),tool_name:'branch_hours',revision:3,executed_at:'2026-12-21T10:00:00Z',arguments:{branch_code:12},
    result:{branch:'North <img src=x onerror=alert(1)>',open_now:true},truncated:['days'],
  }]}}))
  await playground(page);await send(page,'Is branch 12 open?')
  const evidence=page.getByRole('region',{name:'Tool result',exact:true})
  await expect(page.getByText('Branch 12 is open.',{exact:true})).toBeVisible()
  await expect(evidence.locator('details')).not.toHaveAttribute('open')
  await expect(evidence.getByText('branch_hours',{exact:true})).not.toBeVisible()
  await evidence.locator('summary').click()
  await expect(evidence.getByText('branch_hours',{exact:true})).toBeVisible()
  await expect(evidence.getByText('branch_code=12',{exact:true})).toBeVisible()
  await expect(evidence.getByText(/"branch": "North <img src=x onerror=alert\(1\)>"/)).toBeVisible()
  await expect(evidence.getByText(/Shortened to the configured limits/)).toBeVisible()
  await expect(page.locator('img')).toHaveCount(0)
  await expect(page.getByRole('region',{name:'Sources',exact:true})).toHaveCount(0)
  await evidence.locator('summary').click()
  await expect(evidence.getByText('branch_code=12',{exact:true})).not.toBeVisible()
  await expect(page.getByText('Branch 12 is open.',{exact:true})).toBeVisible()
})

test('invalid model tool provenance is rejected and safe retry retains one operation',async({page})=>{
  await setup(page)
  await page.route('**/playground/chat',route=>route.fulfill({json:{...reply,sources:[],tool_results:[{tool:'private_order_lookup'}]}}))
  await playground(page);await send(page,'Current status?')
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.getByRole('button',{name:'Retry request',exact:true})).toBeVisible()
  await expect(page.getByText(reply.answer,{exact:true})).toHaveCount(0)
})

test('handoff topics and custom phrases appear with handoff and are saved as clean lists (EXT-03.E)',async({page})=>{
  const writes=await setup(page)
  await configure(page)
  await expect(page.getByLabel('files a complaint')).toHaveCount(0)  // only with handoff on
  await page.getByLabel('Hand conversations to staff').check()
  await page.getByLabel('files a complaint').check()
  await page.getByLabel('wants a refund',{exact:false}).check()
  await page.getByLabel('wants a refund',{exact:false}).uncheck()
  await page.getByLabel('wants a refund',{exact:false}).check()
  await page.getByLabel('Your own phrases',{exact:false}).fill('  cancel   my subscription \n\nإلغاء الاشتراك\n')
  await page.getByRole('button',{name:'Save changes',exact:true}).click()
  await expect.poll(()=>writes.length).toBe(1)
  expect(writes[0].body.settings).toMatchObject({handoff:true,handoff_topics:['complaint','refund'],
    handoff_phrases:['cancel my subscription','إلغاء الاشتراك']})
})
