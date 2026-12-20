def public_usage(usage):
    values = {public:usage.get(internal) for public, internal in (
        ("input_tokens","prompt_tokens"),("output_tokens","completion_tokens"),("total_tokens","total_tokens"))}
    values = {key:value if type(value) is int and value >= 0 else None for key,value in values.items()}
    if values["total_tokens"] is None and values["input_tokens"] is not None and values["output_tokens"] is not None:
        values["total_tokens"] = values["input_tokens"] + values["output_tokens"]
    return values


def chat_reply(request_id,conversation_id,message_id,answer):
    return {"status":200,"headers":{"Cache-Control":"no-store","X-Prompt-Version":answer.prompt_version},"body":{
        "request_id":str(request_id),"conversation_id":str(conversation_id),"message_id":str(message_id),
        "status":"answered" if answer.found else "answer_not_found","answer":answer.answer,
        "sources":[{"document_name":s.metadata.get("file_name"),"page":s.metadata.get("display_page")} for s in answer.sources],
        "usage":public_usage(answer.usage)}}
