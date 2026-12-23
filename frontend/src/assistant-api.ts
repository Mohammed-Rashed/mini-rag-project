import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'
import type { Page } from './knowledge-api'
import { readToolEvidence } from './tool-evidence'
import type { ToolEvidence } from './tool-evidence'

export type AssistantSettings = { language:'en'|'ar'; tone:'professional'|'friendly'|'concise'; fallback:string; top_k:number; score_threshold:number|null; answer_cache?:boolean; handoff?:boolean
  /** EXT-03.E: hand off complaints/refund intents and the org's own phrases (plain text). */
  handoff_topics?:('complaint'|'refund')[]; handoff_phrases?:string[] }
export type Assistant = { id:string; org_id:string; kb_id:string; name:string; public_id:string; status:'DRAFT'|'PUBLISHED'; revision:number; settings:AssistantSettings }
export type Source = { chunk_id:string; text:string; document_name:string; page:number|null }
export type Reply = { request_id:string; conversation_id:string; message_id:string; status:'answered'|'answer_not_found'; answer:string; sources:Source[];tool_results?:ToolEvidence[];
  usage:{ input_tokens:number|null; output_tokens:number|null; total_tokens:number|null }; timing:{retrieval_ms:number; generation_ms:number} }
export type Turn = { assistant_id:string; message:string; conversation_id?:string }
export const fallbacks={en:"I couldn't find an answer in the available documents.",ar:'معنديش إجابة مؤكدة على سؤالك.'}
export const defaults:AssistantSettings={language:'en',tone:'professional',fallback:fallbacks.en,top_k:3,score_threshold:null,answer_cache:false,handoff:false}
const count=(v:unknown)=>typeof v==='number' && Number.isSafeInteger(v) && v>=0
const text=(v:unknown)=>typeof v==='string' && v.trim().length>0
function decode(value:unknown,orgId:string):Assistant {
  const a=value as Assistant
  const s=a?.settings
  if (!a || !uuid(a.id) || a.org_id!==orgId || !uuid(a.kb_id) || !text(a.name) || !text(a.public_id) ||
      !['DRAFT','PUBLISHED'].includes(a.status) || !count(a.revision) || a.revision<1 || !s ||
      !['en','ar'].includes(s.language) || !['professional','friendly','concise'].includes(s.tone) || !text(s.fallback) ||
      !count(s.top_k) || s.top_k<1 || s.top_k>100 || !(s.score_threshold===null || typeof s.score_threshold==='number' && Number.isFinite(s.score_threshold) && Math.abs(s.score_threshold)<=1) ||
      !(s.answer_cache===undefined || typeof s.answer_cache==='boolean') || !(s.handoff===undefined || typeof s.handoff==='boolean') ||
      !(s.handoff_topics===undefined || Array.isArray(s.handoff_topics) && s.handoff_topics.length<=2 && s.handoff_topics.every(v=>v==='complaint'||v==='refund')) ||
      !(s.handoff_phrases===undefined || Array.isArray(s.handoff_phrases) && s.handoff_phrases.length<=20 && s.handoff_phrases.every(v=>typeof v==='string' && v.length<=80))) throw new ApiError(502)
  return a
}
function reply(value:unknown):Reply {
  const r=value as Reply
  const tools=readToolEvidence(r?.tool_results)
  if (!r || !uuid(r.request_id) || !uuid(r.conversation_id) || !uuid(r.message_id) || !text(r.answer) ||
    !['answered','answer_not_found'].includes(r.status) || !Array.isArray(r.sources) || r.sources.length>100 ||
    r.sources.some(s=>!s || !uuid(s.chunk_id) || !text(s.text) || !text(s.document_name) || !(s.page===null || count(s.page) && s.page>0)) ||
    (r.status==='answered')!==(r.sources.length>0||tools.length>0) || !r.usage || [r.usage.input_tokens,r.usage.output_tokens,r.usage.total_tokens].some(v=>v!==null && !count(v)) ||
    !r.timing || [r.timing.retrieval_ms,r.timing.generation_ms].some(v=>typeof v!=='number' || !Number.isFinite(v) || v<0)) throw new ApiError(502)
  return r
}
function part(id:string){ if(!uuid(id)) throw new ApiError(400); return id }
export class AssistantApi {
  readonly prefix:string
  constructor(private session:DashboardSession,private orgId:string){this.prefix=`/organizations/${part(orgId)}`}
  async list(page:number,signal:AbortSignal):Promise<Page<Assistant>>{
    if(!Number.isInteger(page)||page<1||page>100000) throw new ApiError(400)
    const r=await this.session.request(`${this.prefix}/assistants?page=${page}&page_size=20`,'GET',undefined,signal) as Page<unknown>
    if(!r||!Array.isArray(r.items)||r.items.length>20||r.page!==page||r.page_size!==20||!count(r.total_pages))throw new ApiError(502)
    const items=r.items.map(v=>decode(v,this.orgId))
    if(new Set(items.map(a=>a.id)).size!==items.length)throw new ApiError(502)
    return {...r,items}
  }
  async get(id:string,signal:AbortSignal){return decode(await this.session.request(`${this.prefix}/assistants/${part(id)}`,'GET',undefined,signal),this.orgId)}
  async create(body:{name:string;public_id:string;kb_id:string;settings:AssistantSettings},signal:AbortSignal){
    return decode(await this.session.request(`${this.prefix}/assistants`,'POST',body,signal),this.orgId)
  }
  async update(id:string,body:{expected_revision:number;name?:string;kb_id?:string;settings?:AssistantSettings;status?:'DRAFT'|'PUBLISHED'},signal:AbortSignal){
    return decode(await this.session.request(`${this.prefix}/assistants/${part(id)}`,'PATCH',body,signal),this.orgId)
  }
  async chat(body:Turn,key:string,signal:AbortSignal){
    part(body.assistant_id);if(body.conversation_id)part(body.conversation_id)
    const r=reply(await this.session.request(`${this.prefix}/playground/chat`,'POST',body,signal,key))
    if(body.conversation_id && body.conversation_id!==r.conversation_id)throw new ApiError(502)
    return r
  }
}
