import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { AssistantApi, defaults } from './assistant-api'
const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`
const assistant={id:id(2),org_id:id(1),kb_id:id(3),name:'Support',public_id:'Support',status:'DRAFT',revision:1,settings:defaults}
const reply={request_id:id(4),conversation_id:id(5),message_id:id(6),status:'answered',answer:'Friday',
  sources:[{chunk_id:id(7),document_name:'policy.txt',page:1,text:'Open Friday'}],
  usage:{input_tokens:10,output_tokens:2,total_tokens:12},timing:{retrieval_ms:1,generation_ms:2}}
const json=(body:unknown,status=200)=>new Response(JSON.stringify(body),{status})
async function fixture(){
  const transport=vi.fn<typeof fetch>().mockResolvedValueOnce(json({access_token:'a'.repeat(43),refresh_token:'b'.repeat(43),token_type:'bearer',expires_in:900}))
  const session=new DashboardSession(transport);await session.signIn('x','x')
  return {api:new AssistantApi(session,id(1)),transport,signal:new AbortController().signal}
}
it('uses scoped assistant create/update revision contracts without implicit publishing',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockResolvedValueOnce(json(assistant)).mockResolvedValueOnce(json({...assistant,revision:2}))
  await api.create({name:assistant.name,public_id:assistant.public_id,kb_id:assistant.kb_id,settings:defaults},signal)
  expect(JSON.parse(transport.mock.lastCall?.[1]?.body as string)).not.toHaveProperty('status')
  await api.update(assistant.id,{expected_revision:1,settings:{...defaults,language:'ar'}},signal)
  expect(JSON.parse(transport.mock.lastCall?.[1]?.body as string)).toMatchObject({expected_revision:1,settings:{language:'ar'}})
})
it('rejects foreign assistant scopes and malformed revisions',async()=>{
  const {api,transport,signal}=await fixture()
  for(const value of [{...assistant,org_id:id(9)},{...assistant,revision:0}]){
    transport.mockResolvedValueOnce(json(value))
    await expect(api.get(assistant.id,signal)).rejects.toMatchObject({status:502})
  }
})
it('sends server-owned conversation context and stable idempotency on explicit retries',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockRejectedValueOnce(new Error('private diagnostic')).mockResolvedValueOnce(json(reply))
  const body={assistant_id:assistant.id,message:'Question'}
  await expect(api.chat(body,'same-key',signal)).rejects.toMatchObject({status:0})
  expect(await api.chat(body,'same-key',signal)).toEqual(reply)
  const calls=transport.mock.calls.slice(1)
  expect(calls).toHaveLength(2)
  expect(calls[0][1]?.body).toBe(calls[1][1]?.body)
  expect(calls[0][1]?.headers).toMatchObject({'Idempotency-Key':'same-key'})
  expect(JSON.parse(calls[0][1]?.body as string)).not.toHaveProperty('history')
})
it('rejects malformed citations, usage and conversation substitution',async()=>{
  const {api,transport,signal}=await fixture()
  for(const value of [{...reply,sources:[{...reply.sources[0],page:0}]},{...reply,usage:{}},{...reply,conversation_id:id(8)}]){
    transport.mockResolvedValueOnce(json(value))
    await expect(api.chat({assistant_id:assistant.id,message:'Question',conversation_id:reply.conversation_id},'test',signal)).rejects.toMatchObject({status:502})
  }
})
it('represents answer-not-found and unknown usage honestly',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockResolvedValueOnce(json({...reply,status:'answer_not_found',sources:[],usage:{input_tokens:null,output_tokens:null,total_tokens:null}}))
  const value=await api.chat({assistant_id:assistant.id,message:'Unknown'},'test',signal)
  expect(value.sources).toEqual([]);expect(value.usage.total_tokens).toBeNull()
})

it('accepts a tool-grounded answer without fabricated KB citations',async()=>{
  const {api,transport,signal}=await fixture()
  const evidence={tool:'service_info',tool_id:assistant.id,revision:2,executed_at:'2026-12-20T10:00:00Z',
    result:{service_name:'Support',status:'operational',message:'Available'}}
  transport.mockResolvedValueOnce(json({...reply,sources:[],tool_results:[evidence]}))
  const value=await api.chat({assistant_id:assistant.id,message:'Current status?'},'auto',signal)
  expect(value.sources).toEqual([])
  expect(value.tool_results).toEqual([evidence])
})
