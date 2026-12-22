import { useCallback, useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { AssistantApi, defaults } from './assistant-api'
import type { Assistant, AssistantSettings, Reply, Turn } from './assistant-api'
import { KnowledgeApi } from './knowledge-api'
import { errorText, Pager, useCollection, useMutation } from './KnowledgeWorkspace'
import { assistantCopy } from './assistant-copy'
import { ToolEvidenceView } from './tool-evidence'
import { ToolGrants } from './ToolsPanel'

type Labels=typeof assistantCopy.en
type Failure=(error:unknown)=>void
type FormBody={name:string;public_id:string;kb_id:string;settings:AssistantSettings}
const noPolling=()=>false

export function AssistantWorkspace({session,organization,locale,initialPlayground,onFailure}:{
  session:DashboardSession;organization:Organization;locale:'en'|'ar';initialPlayground:boolean;onFailure:Failure;
}){
  const api=useMemo(()=>new AssistantApi(session,organization.id),[session,organization.id])
  const knowledge=useMemo(()=>new KnowledgeApi(session,organization.id),[session,organization.id])
  const [selected,setSelected]=useState<string|null>(null)
  const t=assistantCopy[locale]
  return selected ? <AssistantDetail key={selected} id={selected} api={api} knowledge={knowledge} role={organization.role} session={session} organization={organization} locale={locale}
    t={t} initialPlayground={initialPlayground} onBack={()=>setSelected(null)} onFailure={onFailure}/> :
    <AssistantList api={api} knowledge={knowledge} role={organization.role} t={t} initialPlayground={initialPlayground} onSelect={setSelected} onFailure={onFailure}/>
}

function AssistantList({api,knowledge,role,t,initialPlayground,onSelect,onFailure}:{
  api:AssistantApi;knowledge:KnowledgeApi;role:string;t:Labels;initialPlayground:boolean;onSelect:(id:string)=>void;onFailure:Failure;
}){
  const [page,setPage]=useState(1)
  const [creating,setCreating]=useState(false)
  const read=useCallback((signal:AbortSignal)=>api.list(page,signal),[api,page])
  const list=useCollection(read,noPolling,onFailure)
  const mutation=useMutation(onFailure)
  return <section className="assistant-section" aria-label={t.title}>
    <div className="section-heading"><h2>{initialPlayground?t.playground:t.title}</h2><button disabled={list.loading||mutation.busy} onClick={list.refresh}>{t.refresh}</button></div>
    {list.loading && <p role="status">{t.loading}</p>}
    {list.error!=null && <p role="alert" className="alert">{errorText(list.error,t)}</p>}
    {mutation.error!=null && <p role="alert" className="alert">{errorText(mutation.error,t,true)}</p>}
    {list.data && <>{list.data.items.length ? <ul className="kb-list">{list.data.items.map(a=><li className="card" key={a.id}>
      <div><h3>{a.name}</h3><span className="badge">{a.status}</span> <small>{t.revision} {a.revision}</small></div>
      <button disabled={mutation.busy} onClick={()=>onSelect(a.id)}>{initialPlayground?t.test:t.open}</button>
    </li>)}</ul> : <section className="card empty"><h3>{t.empty}</h3><p>{role==='VIEWER'?t.viewerHint:t.emptyHint}</p></section>}
      <Pager page={page} pages={list.data.total_pages} change={setPage} t={t} disabled={mutation.busy||list.loading}/>
      {role!=='VIEWER' && !initialPlayground && <button className="create-assistant" disabled={mutation.busy} onClick={()=>setCreating(!creating)}>{creating?t.cancel:t.create}</button>}
    </>}
    {creating && <AssistantForm knowledge={knowledge} t={t} busy={mutation.busy} editable={role!=='VIEWER'} onFailure={onFailure}
      onSave={body=>void mutation.run(signal=>api.create(body,signal),value=>onSelect(value.id),t.saved)}/>}
  </section>
}

function AssistantDetail({id,api,knowledge,role,session,organization,locale,t,initialPlayground,onBack,onFailure}:{
  id:string;api:AssistantApi;knowledge:KnowledgeApi;role:string;session:DashboardSession;organization:Organization;locale:'en'|'ar';t:Labels;initialPlayground:boolean;onBack:()=>void;onFailure:Failure;
}){
  const [assistant,setAssistant]=useState<Assistant|null>(null)
  const [error,setError]=useState<unknown>(null)
  const [revision,setRevision]=useState(0)
  const [dirty,setDirty]=useState(false)
  const [tab,setTab]=useState(initialPlayground?'playground':'configuration')
  const mutation=useMutation(onFailure)
  useEffect(()=>{
    const controller=new AbortController()
    setAssistant(null);setError(null)
    void api.get(id,controller.signal).then(value=>{if(!controller.signal.aborted)setAssistant(value)})
      .catch(problem=>{if(!controller.signal.aborted){setError(problem);onFailure(problem)}})
    return ()=>controller.abort()
  },[api,id,revision])
  return <section className="assistant-section" aria-label={t.configuration}>
    <div className="section-heading"><button onClick={onBack}>{t.back}</button><button disabled={mutation.busy} onClick={()=>{mutation.reset();setRevision(v=>v+1)}}>{t.refresh}</button></div>
    {error!=null && <p role="alert" className="alert">{errorText(error,t)}</p>}
    {!assistant && error==null && <p role="status">{t.loading}</p>}
    {mutation.error!=null && <p role="alert" className="alert">{errorText(mutation.error,t,true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {assistant && <><div className="section-heading"><h2>{assistant.name}</h2><span className="badge">{assistant.status} · {t.revision} {assistant.revision}</span></div>
      <div className="row-actions assistant-tabs"><button disabled={mutation.busy} aria-pressed={tab==='configuration'} onClick={()=>setTab('configuration')}>{t.configuration}</button>
        {role!=='VIEWER' && <button disabled={mutation.busy||dirty} aria-pressed={tab==='playground'} onClick={()=>setTab('playground')}>{t.playground}</button>}</div>
      {tab==='configuration' ? <>
        <AssistantForm key={`${assistant.id}:${assistant.revision}`} initial={assistant} knowledge={knowledge} t={t} busy={mutation.busy} editable={role!=='VIEWER'} onFailure={onFailure} onDirty={setDirty}
          onSave={body=>void mutation.run(signal=>api.update(assistant.id,{expected_revision:assistant.revision,name:body.name,kb_id:body.kb_id,settings:body.settings},signal),setAssistant,t.saved)}/>
        {['OWNER','ADMIN'].includes(role) && <button className="publish-button" disabled={mutation.busy||dirty} onClick={()=>void mutation.run(signal=>api.update(assistant.id,
          {expected_revision:assistant.revision,status:assistant.status==='PUBLISHED'?'DRAFT':'PUBLISHED'},signal),setAssistant,t.published)}>{assistant.status==='PUBLISHED'?t.unpublish:t.publish}</button>}
        {['OWNER','ADMIN'].includes(role) && <ToolGrants session={session} organization={organization} assistantId={assistant.id} locale={locale} onFailure={onFailure}/>}
      </> : role!=='VIEWER' && <Playground key={`${assistant.id}:${assistant.revision}`} api={api} assistant={assistant} t={t} onFailure={onFailure}/>}
    </>}
  </section>
}

function AssistantForm({initial,knowledge,t,busy,editable,onSave,onFailure,onDirty}:{
  initial?:Assistant;knowledge:KnowledgeApi;t:Labels;busy:boolean;editable:boolean;onSave:(body:FormBody)=>void;onFailure:Failure;onDirty?:(value:boolean)=>void;
}){
  const [name,setName]=useState(initial?.name||'')
  const [publicId,setPublicId]=useState(initial?.public_id||'')
  const [kbId,setKbId]=useState(initial?.kb_id||'')
  const [settings,setSettings]=useState<AssistantSettings>({...initial?.settings||defaults})
  const [page,setPage]=useState(1)
  const read=useCallback((signal:AbortSignal)=>knowledge.knowledgeBases(page,signal),[knowledge,page])
  const bases=useCollection(read,noPolling,onFailure)
  useEffect(()=>{onDirty?.(!!initial && (name!==initial.name||kbId!==initial.kb_id||JSON.stringify(settings)!==JSON.stringify(initial.settings)))},[name,kbId,settings,initial,onDirty])
  const change=<K extends keyof AssistantSettings>(key:K,value:AssistantSettings[K])=>setSettings(s=>({...s,[key]:value}))
  // EXT-03.E: one phrase per line; the raw text keeps what is being typed, the settings keep clean phrases.
  const [phrases,setPhrases]=useState((initial?.settings.handoff_phrases??[]).join('\n'))
  const topics=settings.handoff_topics??[]
  const toggleTopic=(topic:'complaint'|'refund',on:boolean)=>change('handoff_topics',on?[...topics.filter(v=>v!==topic),topic]:topics.filter(v=>v!==topic))
  function submit(e:FormEvent){e.preventDefault();onSave({name:name.trim(),public_id:publicId.trim(),kb_id:kbId,settings})}
  return <form className="card assistant-form" onSubmit={submit} aria-label={initial?t.configuration:t.create}>
    <p className="muted">{initial?t.editedHint:t.draftHint}</p>
    {bases.error!=null && <p role="alert" className="alert">{errorText(bases.error,t)} <button type="button" onClick={bases.refresh}>{t.tryAgain}</button></p>}
    {bases.data?.items.length===0 && !initial && <p className="notice">{t.noKb}</p>}
    <fieldset disabled={!editable||busy||bases.loading||!bases.data}>
      <label htmlFor="assistant-name">{t.name}</label><input id="assistant-name" required maxLength={100} value={name} onChange={e=>setName(e.target.value)}/>
      <label htmlFor="assistant-public-id">{t.publicId}</label><input id="assistant-public-id" dir="ltr" required pattern="[A-Za-z0-9]+" maxLength={63} value={publicId} disabled={!!initial} onChange={e=>setPublicId(e.target.value)}/>
      <label htmlFor="assistant-kb">{t.kb}</label><select id="assistant-kb" required value={kbId} onChange={e=>setKbId(e.target.value)}>
        <option value="">{t.kb}</option>{initial && !bases.data?.items.some(k=>k.id===initial.kb_id) && <option value={initial.kb_id}>{t.currentKb} · {initial.kb_id}</option>}
        {bases.data?.items.map(k=><option key={k.id} value={k.id}>{k.name}</option>)}
      </select>
      <div aria-label={t.kbPage}><Pager page={page} pages={bases.data?.total_pages||0} change={setPage} t={t} disabled={bases.loading}/></div>
      <div className="settings-grid"><div><label htmlFor="answer-language">{t.language}</label><select id="answer-language" value={settings.language} onChange={e=>change('language',e.target.value as AssistantSettings['language'])}>
        <option value="en">{t.english}</option><option value="ar">{t.arabic}</option></select></div>
        <div><label htmlFor="answer-tone">{t.tone}</label><select id="answer-tone" value={settings.tone} onChange={e=>change('tone',e.target.value as AssistantSettings['tone'])}>
          <option value="professional">{t.professional}</option><option value="friendly">{t.friendly}</option><option value="concise">{t.concise}</option></select></div>
        <div><label htmlFor="assistant-top-k">{t.topK}</label><input id="assistant-top-k" type="number" min={1} max={100} step={1} required value={settings.top_k} onChange={e=>change('top_k',Number(e.target.value))}/></div>
        <div><label htmlFor="assistant-threshold">{t.threshold}</label><input id="assistant-threshold" type="number" min={-1} max={1} step="any" value={settings.score_threshold??''} onChange={e=>change('score_threshold',e.target.value===''?null:Number(e.target.value))}/></div>
      </div>
      <label className="check"><input type="checkbox" checked={settings.answer_cache===true} onChange={e=>change('answer_cache',e.target.checked)}/>
        <span>{t.answerCache}</span></label>
      <small className="muted">{t.answerCacheHint}</small>
      <label className="check"><input type="checkbox" checked={settings.handoff===true} onChange={e=>change('handoff',e.target.checked)}/>
        <span>{t.handoff}</span></label>
      <small className="muted">{t.handoffHint}</small>
      {settings.handoff===true && <fieldset className="handoff-topics">
        <legend>{t.handoffTopics}</legend>
        <label className="check"><input type="checkbox" checked={topics.includes('complaint')} onChange={e=>toggleTopic('complaint',e.target.checked)}/>
          <span>{t.topicComplaint}</span></label>
        <label className="check"><input type="checkbox" checked={topics.includes('refund')} onChange={e=>toggleTopic('refund',e.target.checked)}/>
          <span>{t.topicRefund}</span></label>
        <label htmlFor="assistant-phrases">{t.handoffPhrases}</label>
        <textarea id="assistant-phrases" rows={3} dir="auto" value={phrases} onChange={e=>{
          setPhrases(e.target.value)
          change('handoff_phrases',e.target.value.split('\n').map(v=>v.trim().replace(/\s+/g,' ')).filter(Boolean).slice(0,20).map(v=>v.slice(0,80)))
        }}/>
        <small className="muted">{t.handoffPhrasesHint}</small>
      </fieldset>}
      <label htmlFor="assistant-fallback">{t.fallback}</label><textarea id="assistant-fallback" required maxLength={500} rows={3} value={settings.fallback} onChange={e=>change('fallback',e.target.value)}/>
      {editable && <button className="primary" disabled={!kbId}>{busy?t.loading:initial?t.save:t.create}</button>}
    </fieldset>
  </form>
}

function Playground({api,assistant,t,onFailure}:{api:AssistantApi;assistant:Assistant;t:Labels;onFailure:Failure}){
  const [message,setMessage]=useState('')
  const [conversation,setConversation]=useState<string|undefined>()
  const [turns,setTurns]=useState<{question:string;reply?:Reply}[]>([])
  const [pending,setPending]=useState<{body:Turn;key:string}|null>(null)
  const mutation=useMutation(onFailure)
  function run(operation:{body:Turn;key:string}){
    void mutation.run(signal=>api.chat(operation.body,operation.key,signal),reply=>{
      setConversation(reply.conversation_id);setPending(null)
      setTurns(rows=>rows.map((row,index)=>index===rows.length-1?{...row,reply}:row))
    },'')
  }
  function send(e:FormEvent){
    e.preventDefault();if(!message.trim()||pending)return
    const body:Turn={assistant_id:assistant.id,message:message.trim(),...(conversation?{conversation_id:conversation}:{})}
    const operation={body,key:crypto.randomUUID()}
    setPending(operation);setTurns(rows=>[...rows,{question:body.message}]);setMessage('');run(operation)
  }
  return <section className="card playground" aria-label={t.playground}>
    <div className="section-heading"><h3>{t.playground}</h3><button disabled={mutation.busy} onClick={()=>{
      setConversation(undefined);setTurns([]);setPending(null);setMessage('');mutation.reset()
    }}>{t.newChat}</button></div><p className="muted">{t.draftHint}</p><p className="muted">{t.chatHint}</p>
    <ol className="chat-turns" aria-label={t.playground}>{turns.map((turn,index)=><li key={index}>
      <p className="chat-user" dir="auto">{turn.question}</p>{turn.reply && <article className="chat-answer">
        {turn.reply.status==='answer_not_found' && <p className="badge">{t.notFound}</p>}<p className="answer-text" dir="auto">{turn.reply.answer}</p>
        <small className="muted">{t.tokens}: {turn.reply.usage.total_tokens??t.unknown} · {t.retrieval}: {turn.reply.timing.retrieval_ms.toFixed(0)} ms · {t.generation}: {turn.reply.timing.generation_ms.toFixed(0)} ms</small>
        <ToolEvidenceView values={turn.reply.tool_results||[]} arabic={t.playground==='تجربة المحادثة'}/>
        {turn.reply.sources.length>0 && <section aria-label={t.sources}><h4>{t.sources}</h4>{turn.reply.sources.map((source,i)=><details key={`${source.chunk_id}:${i}`}>
          <summary>{source.document_name}{source.page!==null?` · ${t.page} ${source.page}`:''} · {t.excerpt}</summary><p className="source-text" dir="auto">{source.text}</p>
        </details>)}</section>}
      </article>}</li>)}</ol>
    {mutation.busy && <p role="status">{t.loading}</p>}
    {mutation.error!=null && <div role="alert" className="alert"><p>{mutation.error instanceof ApiError && mutation.error.status===503?t.chatUnavailable:
      mutation.error instanceof ApiError && mutation.error.status===409?t.chatConflict:
      mutation.error instanceof ApiError && [403,404,429].includes(mutation.error.status)?errorText(mutation.error,t):t.chatFailed}</p>
      {pending && <button disabled={mutation.busy} onClick={()=>run(pending)}>{t.retryRequest}</button>}</div>}
    <form onSubmit={send}><label htmlFor="playground-message">{t.question}</label><textarea id="playground-message" rows={3} maxLength={1000} required disabled={mutation.busy||!!pending} value={message} onChange={e=>setMessage(e.target.value)}/>
      <button className="primary" disabled={mutation.busy||!!pending||!message.trim()}>{t.send}</button></form>
  </section>
}
