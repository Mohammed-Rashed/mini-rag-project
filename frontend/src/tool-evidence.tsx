import { ApiError } from './session'
import { uuid } from './knowledge-api'

export type ToolEvidence = { tool:'service_info'; tool_id:string; revision:number; executed_at:string;
  result:{service_name:string;status:'operational'|'degraded'|'maintenance';message:string} }
export function readToolEvidence(value:unknown):ToolEvidence[]{
  if(value===undefined)return []
  if(!Array.isArray(value)||value.length>1)throw new ApiError(502)
  for(const e of value){
    if(!e||e.tool!=='service_info'||!uuid(e.tool_id)||!Number.isSafeInteger(e.revision)||e.revision<1||
      typeof e.executed_at!=='string'||e.executed_at.length>64||!Number.isFinite(Date.parse(e.executed_at))||
      !e.result||Object.keys(e.result).some(k=>!['service_name','status','message'].includes(k))||
      typeof e.result.service_name!=='string'||!e.result.service_name.trim()||e.result.service_name.length>100||
      !['operational','degraded','maintenance'].includes(e.result.status)||typeof e.result.message!=='string'||
      !e.result.message.trim()||e.result.message.length>500)throw new ApiError(502)
  }
  return value
}

export function ToolEvidenceView({values,arabic=false}:{values:ToolEvidence[];arabic?:boolean}){
  if(!values.length)return null
  const label=arabic?'نتيجة API الخدمة':'Service API result'
  return <section className="tool-evidence" aria-label={label}><h4>{label}</h4>{values.map(e=><article key={`${e.tool_id}:${e.executed_at}`}>
    <p dir="auto"><strong>{e.result.service_name}</strong> · <span className="badge">{e.result.status}</span></p>
    <p className="source-text" dir="auto">{e.result.message}</p>
    <small className="muted">{arabic?'وقت الاستعلام':'Fetched at'}: <time dateTime={e.executed_at}>{new Date(e.executed_at).toLocaleString(arabic?'ar':'en')}</time></small>
  </article>)}</section>
}
