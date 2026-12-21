import { expect,it } from 'vitest'
import { readToolEvidence } from './tool-evidence'
const evidence={tool:'service_info',tool_id:'00000000-0000-4000-8000-000000000001',revision:2,
  executed_at:'2026-12-20T10:00:00Z',result:{service_name:'Support',status:'operational',message:'Available'}}
it('keeps API evidence distinct and accepts legacy responses with no tool results',()=>{
  expect(readToolEvidence(undefined)).toEqual([])
  expect(readToolEvidence([evidence])).toEqual([evidence])
})
it('rejects unknown tool names, private fields, malformed timestamps and multiple results',()=>{
  for(const value of [[{...evidence,tool:'private_orders'}],[{...evidence,executed_at:'not a date'}],
    [{...evidence,result:{...evidence.result,orders:[]}}],[evidence,evidence]]){
    expect(()=>readToolEvidence(value)).toThrow()
  }
})
