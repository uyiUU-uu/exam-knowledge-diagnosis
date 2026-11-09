/* Bounded SSE decoding and sentence positions shared by the interactive classroom. */
(() => {
    'use strict';
    function sentences(text, flush=false) {
        const parts=[]; let start=0, protectedText=null, lastSpace=0;
        const operator=character=>Boolean(character && /[+\-*/%<>=!&|^~?:]/.test(character));
        const emit=end=>{parts.push({text:text.slice(start,end),start,end});start=end;lastSpace=start;};
        for(let i=0;i<text.length;i++) {
            const character=text[i], next=text[i+1] || '';
            if(protectedText?.kind==='line-comment') {
                if(character!=='\n')continue;
                protectedText=null;
            } else if(protectedText?.kind==='block-comment') {
                if(character==='*' && next==='/'){protectedText=null;i++;}
                continue;
            } else if(protectedText?.kind==='quote') {
                if(character==='\\'){if(next)i++;continue;}
                if(character===protectedText.marker)protectedText=null;
                continue;
            } else if(protectedText?.kind==='latex') {
                if(character==='\\' && next===protectedText.marker){protectedText=null;i++;}
                continue;
            }
            if(character==='`' || character==='$') {
                let end=i+1;while(text[end]===character)end++;
                // A delimiter can be split across deltas. Do not classify a trailing
                // run before we know whether it is `, `` or a fenced code block.
                if(end===text.length && !flush)break;
                const marker=text.slice(i,end);
                if(protectedText?.kind==='delimited') {
                    if(marker===protectedText.marker || (character==='`' && protectedText.marker.length>=3 && marker.length>=protectedText.marker.length))protectedText=null;
                } else if(!protectedText)protectedText={kind:'delimited',marker};
                i=end-1;continue;
            }
            if(protectedText)continue;
            if(character==='\\') {
                if(next==='(' || next==='[')protectedText={kind:'latex',marker:next==='('?')':']'};
                if(next)i++;
                continue;
            }
            if(character==='/' && next==='*'){protectedText={kind:'block-comment'};i++;continue;}
            if(character==='/' && next==='/' && text[i-1]!==':'){protectedText={kind:'line-comment'};i++;continue;}
            if(character==='"' || (character==="'" && !/[\p{L}\p{N}_]/u.test(text[i-1] || ''))) {
                protectedText={kind:'quote',marker:character};continue;
            }
            // ASCII ! and ? are C operators, not reliable prose sentence endings.
            // In particular, a delta ending in ! must not queue it before = arrives.
            const end=/[。！？\n]/.test(character) || (character==='.' && /\s/.test(next) && text[i-1]!=='.');
            if(end){emit(i+1);continue;}
            if(/\s/.test(character) && next && !operator(next) && !operator(text[i-1]))lastSpace=i+1;
            // Hold one character of look-ahead, and never cut an operator run or a
            // protected code/math/string span merely because it crosses 241 chars.
            const insideSurrogatePair=/[\uD800-\uDBFF]/.test(character) && /[\uDC00-\uDFFF]/.test(next);
            if(i-start>=240 && (next || flush) && !insideSurrogatePair && !operator(character) && !operator(next) && !operator(text[i-1]))
                emit(lastSpace-start>=120?lastSpace:i+1);
        }
        if(flush && start<text.length)emit(text.length);
        return {parts,rest:text.slice(start),consumed:start};
    }
    async function readEvents(response,onEvent,signal) {
        if(!response.ok) {
            const body=await response.json().catch(()=>({}));
            const error=new Error(typeof body.detail==='string'?body.detail:`请求失败（HTTP ${response.status}）`);
            error.status=response.status;throw error;
        }
        if(!response.headers.get('content-type')?.includes('text/event-stream') || !response.body?.getReader)
            throw new Error('服务没有返回实时讲解流，请刷新或检查服务版本。');
        const reader=response.body.getReader(), decoder=new TextDecoder();
        let buffer='', finished=false, received=0;
        try {
            while(!finished) {
                if(signal?.aborted)throw new DOMException('已打断','AbortError');
                const {value,done}=await reader.read();
                buffer+=decoder.decode(value || new Uint8Array(),{stream:!done});
                // Normalize only complete CRLF pairs; the final CR can arrive in the next chunk.
                buffer=buffer.replace(/\r\n/g,'\n');
                if(buffer.length>65536)throw new Error('实时讲解数据过大，请重新提问。');
                let boundary;
                while((boundary=buffer.indexOf('\n\n'))>=0) {
                    const frame=buffer.slice(0,boundary);buffer=buffer.slice(boundary+2);
                    const lines=frame.split('\n');
                    const event=lines.find(line=>line.startsWith('event:'))?.slice(6).trim() || 'message';
                    const data=lines.filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart()).join('\n');
                    if(!data)continue;
                    let parsed;try{parsed=JSON.parse(data);}catch{throw new Error('实时讲解数据无法解析。');}
                    if(event==='error')throw new Error(parsed.message || '回答未完成，请重新提问。');
                    if(event==='delta') {
                        if(typeof parsed.text!=='string')throw new Error('讲解片段格式异常。');
                        received+=parsed.text.length;
                        if(received>32000)throw new Error('回答过长，请将问题拆成小步骤。');
                    }
                    if(event==='done') {
                        if(typeof parsed.reply?.text!=='string' || !parsed.reply.text.trim())throw new Error('老师没有返回完整回答。');
                        finished=true;
                    }
                    if(signal?.aborted)throw new DOMException('已打断','AbortError');
                    await onEvent(event,parsed);
                    if(finished)break;
                }
                if(done && !finished)throw new Error('连接已中断，未完成的回答没有作为完整对话保存；请重试。');
            }
        } finally {await reader.cancel().catch(()=>{});reader.releaseLock();}
    }
    window.TutorRealtimeCore={sentences,readEvents};
})();
