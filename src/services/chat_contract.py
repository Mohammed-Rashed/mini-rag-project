from services.handoff import reply_status


def public_usage(usage):
    values = {public:usage.get(internal) for public, internal in (
        ("input_tokens","prompt_tokens"),("output_tokens","completion_tokens"),("total_tokens","total_tokens"))}
    values = {key:value if type(value) is int and value >= 0 else None for key,value in values.items()}
    if values["total_tokens"] is None and values["input_tokens"] is not None and values["output_tokens"] is not None:
        values["total_tokens"] = values["input_tokens"] + values["output_tokens"]
    return values


def chat_reply(request_id,conversation_id,message_id,answer,*,include_excerpts=False):
    reply={"status":200,"headers":{"Cache-Control":"no-store","X-Prompt-Version":answer.prompt_version},"body":{
        "request_id":str(request_id),"conversation_id":str(conversation_id),"message_id":str(message_id),
        "status":reply_status(answer),"answer":answer.answer,
        "sources":[{"document_name":s.metadata.get("file_name"),"page":s.metadata.get("display_page")} for s in answer.sources],
        "usage":public_usage(answer.usage)}}
    if include_excerpts:
        reply["body"]["sources"]=[{"chunk_id":str(s.id),"text":s.text,"document_name":s.metadata.get("file_name"),
                                    "page":s.metadata.get("display_page")} for s in answer.sources]
        reply["body"]["timing"]={"retrieval_ms":answer.retrieval_ms,"generation_ms":answer.generation_ms}
        if answer.tool_results:
            reply["body"]["tool_results"]=answer.tool_results
    return reply
