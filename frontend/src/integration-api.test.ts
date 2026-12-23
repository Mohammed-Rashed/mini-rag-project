import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { IntegrationApi } from './integration-api'
const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`
const key={id:id(2),name:'Store backend',prefix:'0123456789ab',scopes:['chat:write'],assistant_ids:[id(3)],
  created_at:'2026-12-20T18:00:00Z',revoked_at:null,last_used_at:null}
const secret=`mr_live_0123456789ab_${'x'.repeat(43)}`
const json=(body:unknown,status=200)=>new Response(JSON.stringify(body),{status})
async function fixture(){
  const transport=vi.fn<typeof fetch>().mockResolvedValueOnce(json({access_token:'a'.repeat(43),token_type:'bearer',expires_in:900}))
  const session=new DashboardSession(transport);await session.signIn('x','x')
  return {api:new IntegrationApi(session,id(1)),transport,signal:new AbortController().signal}
}
it('lists scoped key metadata only and rejects secrets or malformed entries in lists',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockResolvedValueOnce(json({items:[key],page:1,page_size:20,total_pages:1}))
  expect((await api.list(1,signal)).items).toEqual([key])
  expect(transport.mock.lastCall?.[0]).toBe(`/api/v1/organizations/${id(1)}/api-keys?page=1&page_size=20`)
  transport.mockResolvedValueOnce(json({items:[{...key,api_key:secret}],page:1,page_size:20,total_pages:1}))
  expect((await api.list(1,signal)).items[0]).not.toHaveProperty('api_key')
  for(const bad of [{...key,prefix:'XYZ'},{...key,scopes:['admin']},{...key,assistant_ids:['nope']},{...key,created_at:'yesterday'}]){
    transport.mockResolvedValueOnce(json({items:[bad],page:1,page_size:20,total_pages:1}))
    await expect(api.list(1,signal)).rejects.toMatchObject({status:502})
  }
})
it('creates with chat scope and explicit assistants, returning the one-time secret once',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockResolvedValueOnce(json({...key,api_key:secret},201))
  const issued=await api.create({name:'  Store backend ',assistant_ids:[id(3)]},signal)
  expect(issued.api_key).toBe(secret)
  expect(JSON.parse(transport.mock.lastCall?.[1]?.body as string)).toEqual({name:'Store backend',scopes:['chat:write'],assistant_ids:[id(3)]})
  expect(transport.mock.lastCall?.[1]?.headers).not.toHaveProperty('Idempotency-Key')
})
it('rejects a secret that does not match its prefix and invalid create input without a request',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockResolvedValueOnce(json({...key,api_key:`mr_live_ffffffffffff_${'x'.repeat(43)}`},201))
  await expect(api.create({name:'x',assistant_ids:[id(3)]},signal)).rejects.toMatchObject({status:502})
  const calls=transport.mock.calls.length
  await expect(api.create({name:' ',assistant_ids:[id(3)]},signal)).rejects.toMatchObject({status:422})
  await expect(api.create({name:'x',assistant_ids:[]},signal)).rejects.toMatchObject({status:422})
  await expect(api.create({name:'x',assistant_ids:[id(3),id(3)]},signal)).rejects.toMatchObject({status:422})
  expect(transport.mock.calls.length).toBe(calls)
})
it('revokes by validated id and never repeats the write without a renewed sign-in',async()=>{
  const {api,transport,signal}=await fixture()
  transport.mockResolvedValueOnce(new Response(null,{status:204}))
  await api.revoke(key.id,signal)
  expect(transport.mock.lastCall?.[1]?.method).toBe('DELETE')
  transport.mockResolvedValueOnce(json({},401)).mockResolvedValueOnce(json({},401))  // the write, then the renewal
  await expect(api.revoke(key.id,signal)).rejects.toMatchObject({status:401})
  expect(transport.mock.calls.filter(c=>c[1]?.method==='DELETE')).toHaveLength(2)  // once for each revoke
  await expect(api.revoke('../x',signal)).rejects.toMatchObject({status:400})
})
