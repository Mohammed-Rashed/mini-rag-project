import { ApiError } from './session'
import { when } from './format'
import { uuid } from './knowledge-api'

type ServiceInfoEvidence = { tool:'service_info'; tool_id:string; revision:number; executed_at:string;
  result:{service_name:string;status:'operational'|'degraded'|'maintenance';message:string} }
/** EXT-01.3.C: a granted catalog tool's projected result (declared fields only). */
type CatalogEvidence = { tool:'catalog'; tool_id:string; tool_name:string; revision:number; executed_at:string;
  arguments:Record<string,unknown>; result:Record<string,unknown>; truncated:string[] }
export type ToolEvidence = ServiceInfoEvidence | CatalogEvidence

const time=(v:unknown)=>typeof v==='string'&&v.length<=64&&Number.isFinite(Date.parse(v))
const object=(v:unknown)=>!!v&&typeof v==='object'&&!Array.isArray(v)

function serviceInfo(e:any):boolean{
  return !!e.result&&!Object.keys(e.result).some(k=>!['service_name','status','message'].includes(k))&&
    typeof e.result.service_name==='string'&&!!e.result.service_name.trim()&&e.result.service_name.length<=100&&
    ['operational','degraded','maintenance'].includes(e.result.status)&&typeof e.result.message==='string'&&
    !!e.result.message.trim()&&e.result.message.length<=500
}

function catalog(e:any):boolean{
  return typeof e.tool_name==='string'&&/^[a-z][a-z0-9_]{0,63}$/.test(e.tool_name)&&object(e.arguments)&&
    Object.keys(e.arguments).length<=10&&object(e.result)&&Array.isArray(e.truncated)&&e.truncated.length<=64&&
    e.truncated.every((v:unknown)=>typeof v==='string'&&v.length<=200)&&JSON.stringify(e).length<=40000
}

export function readToolEvidence(value:unknown):ToolEvidence[]{
  if(value===undefined)return []
  if(!Array.isArray(value)||value.length>1)throw new ApiError(502)
  for(const e of value){
    if(!e||!uuid(e.tool_id)||!Number.isSafeInteger(e.revision)||e.revision<1||!time(e.executed_at)||
      !(e.tool==='service_info'?serviceInfo(e):e.tool==='catalog'?catalog(e):false))throw new ApiError(502)
  }
  return value
}

export function ToolEvidenceView({values,arabic=false}:{values:ToolEvidence[];arabic?:boolean}){
  if(!values.length)return null
  const fetched=(e:ToolEvidence)=><small className="muted">{arabic?'وقت الاستعلام':'Fetched at'}: <time dateTime={e.executed_at}>{when(e.executed_at,arabic?'ar':'en')}</time></small>
  return <>{values.map(e=>{
    if(e.tool==='service_info'){
      const label=arabic?'نتيجة API الخدمة':'Service API result'
      return <section key={`${e.tool_id}:${e.executed_at}`} className="tool-evidence" aria-label={label}><details><summary>{label}</summary><article>
        <p dir="auto"><strong>{e.result.service_name}</strong> · <span className="badge">{e.result.status}</span></p>
        <p className="source-text" dir="auto">{e.result.message}</p>{fetched(e)}
      </article></details></section>
    }
    const label=arabic?'نتيجة الأداة':'Tool result'
    const args=Object.entries(e.arguments)
    // Third-party data: rendered only as text, never as HTML or links.
    return <section key={`${e.tool_id}:${e.executed_at}`} className="tool-evidence" aria-label={label}><details><summary>{label}</summary><article>
      <p><strong dir="ltr">{e.tool_name}</strong> · <span className="badge">{arabic?'المراجعة':'Revision'} {e.revision}</span></p>
      {args.length>0 && <p className="small" dir="ltr">{args.map(([k,v])=>`${k}=${JSON.stringify(v)}`).join(', ')}</p>}
      <pre className="source-text" dir="ltr">{JSON.stringify(e.result,null,2)}</pre>
      {e.truncated.length>0 && <p className="small muted">{arabic?'تم الاختصار حسب الحدود المحددة:':'Shortened to the configured limits:'} <span dir="ltr">{e.truncated.join(', ')}</span></p>}
      {fetched(e)}
    </article></details></section>
  })}</>
}
