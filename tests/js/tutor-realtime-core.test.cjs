'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../frontend/js/tutor-realtime-core.js'),'utf8'),{window,TextDecoder,Uint8Array,DOMException});
const core=window.TutorRealtimeCore;
function response(chunks) {
    let index=0,cancelled=false,released=false;
    return {ok:true,headers:new Headers({'content-type':'text/event-stream'}),body:{getReader:()=>({
        async read(){return index<chunks.length?{value:chunks[index++],done:false}:{done:true};},
        async cancel(){cancelled=true;},releaseLock(){released=true;}
    })},cleanup:()=>cancelled&&released};
}
const frame=(type,data)=>`event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
test('UTF-8 and CRLF can split at any byte boundary; done closes the reader',async()=>{
    const bytes=new TextEncoder().encode((frame('delta',{text:'循环。'})+frame('done',{reply:{text:'循环。'}})).replaceAll('\n','\r\n'));
    const result=response(Array.from(bytes,value=>new Uint8Array([value]))),events=[];
    await core.readEvents(result,(type,data)=>events.push([type,data]));
    assert.equal(events[0][1].text,'循环。');assert.equal(events[1][0],'done');assert.equal(result.cleanup(),true);
});
test('cached reply without deltas is valid',async()=>{
    const result=response([new TextEncoder().encode(frame('done',{reply:{text:'完整回答'}}))]);
    const events=[];await core.readEvents(result,(type)=>events.push(type));assert.deepEqual(events,['done']);
});
test('truncated response is never successful and always releases reader',async()=>{
    const result=response([new TextEncoder().encode(frame('delta',{text:'半句话'}))]);
    await assert.rejects(core.readEvents(result,()=>{}),/连接已中断/);assert.equal(result.cleanup(),true);
});
test('provider error after a partial answer fails rather than appending a complete message',async()=>{
    const result=response([new TextEncoder().encode(frame('delta',{text:'部分'})+frame('error',{message:'回答超时'}))]);
    const events=[];await assert.rejects(core.readEvents(result,type=>events.push(type)),/回答超时/);assert.deepEqual(events,['delta']);
});
test('aborted turns cannot deliver late done',async()=>{
    const controller=new AbortController(),events=[];
    const result=response([new TextEncoder().encode(frame('delta',{text:'正在讲'})+frame('done',{reply:{text:'旧回答'}}))]);
    await assert.rejects(core.readEvents(result,type=>{events.push(type);controller.abort();},controller.signal),{name:'AbortError'});
    assert.deepEqual(events,['delta']);assert.equal(result.cleanup(),true);
});
test('wire and output limits reject oversized data',async()=>{
    await assert.rejects(core.readEvents(response([new TextEncoder().encode('x'.repeat(70000))]),()=>{}),/数据过大/);
    await assert.rejects(core.readEvents(response([new TextEncoder().encode(frame('delta',{text:'x'.repeat(32001)}))]),()=>{}),/回答过长/);
});
test('sentences preserve exact text and offsets, avoid splitting C member access and decimals',()=>{
    const text='读取 node.value 和 2.5。再看边界！未结束';
    const partial=core.sentences(text),complete=core.sentences(text,true);
    assert.equal(partial.parts.length,2);assert.equal(partial.rest,'未结束');
    assert.equal(complete.parts.map(part=>part.text).join(''),text);
    for(const part of complete.parts)assert.equal(text.slice(part.start,part.end),part.text);
    assert.equal(core.sentences('x'.repeat(600),true).parts.length,3);
});
function streamedSentences(text) {
    const queued=[];
    for(let end=1;end<=text.length;end++) {
        const parts=Array.from(core.sentences(text.slice(0,end)).parts);
        for(let index=0;index<queued.length;index++) {
            assert.equal(parts[index]?.text,queued[index].text,`queued sentence changed at character ${end}`);
            assert.equal(parts[index]?.start,queued[index].start);
            assert.equal(parts[index]?.end,queued[index].end);
        }
        queued.push(...parts.slice(queued.length));
        // Re-running after a UI update without a new delta cannot queue more text.
        assert.equal(core.sentences(text.slice(0,end)).parts.length,queued.length);
    }
    const complete=Array.from(core.sentences(text,true).parts);
    for(let index=0;index<queued.length;index++)assert.equal(complete[index].text,queued[index].text);
    queued.push(...complete.slice(queued.length));
    assert.equal(queued.map(part=>part.text).join(''),text);
    for(const part of queued)assert.equal(text.slice(part.start,part.end),part.text);
    return queued;
}
test('ASCII C operators are not sentence boundaries, including a streamed ! before =',()=>{
    const text='若 a 是 int 型，a = 25 / 3 % 3。判断 a != 2、!a、a ? b : c，再比较 a >= 2 && a <= 9。';
    const parts=streamedSentences(text);
    assert.equal(parts.length,2);
    assert.ok(parts[1].text.includes('a != 2、!a、a ? b : c'));
    assert.equal(core.sentences('判断 a !').parts.length,0);
    assert.equal(core.sentences('判断 a != 2。').parts.length,1);
});
test('fenced and inline C code are buffered without splitting strings, comments or operators',()=>{
    const text='先看代码。\n```c\nif (a != 0) {\n    printf("你好! 结果是 %d?", 25 / 3 % 3); // 不应抢读！\n}\n```\n再看 `x != 0 ? 25 / 3 : node.value`。';
    const parts=streamedSentences(text);
    assert.equal(parts.filter(part=>part.text.includes('```')).length,1);
    assert.ok(parts.some(part=>part.text.includes('printf("你好! 结果是 %d?"')));
    assert.ok(parts.some(part=>part.text.includes('`x != 0 ? 25 / 3 : node.value`')));
    assert.equal(core.sentences('```c\nprintf("结果！");\n``').parts.length,0);
});
test('LaTeX inline and block expressions stay intact across every stream boundary',()=>{
    const text='先算 $25 / 3 \\ne 3$。\n$$\na = 25 / 3 \\bmod 3\n$$\n然后看 \\(x != 0 ? a : b\\) 与 \\[\nx / y\n\\]。';
    const parts=streamedSentences(text);
    assert.ok(parts.some(part=>part.text.includes('$$\na = 25 / 3 \\bmod 3\n$$')));
    assert.ok(parts.some(part=>part.text.includes('\\[\nx / y\n\\]')));
});
test('length flushing cannot cut a code span or the middle of a multi-character operator',()=>{
    const code='```c\n'+('a != 0 ? 25 / 3 % 3 : node.value; '.repeat(12))+'\n```\n';
    const parts=streamedSentences(code);
    assert.equal(parts.length,1);assert.equal(parts[0].text,code);
    for(const operator of ['!=','/=','//','/*','>>=','&&','?:']) {
        const text='字'.repeat(240)+operator+' 3。';
        const split=streamedSentences(text);
        assert.ok(split.some(part=>part.text.includes(operator)),`${operator} was split`);
    }
});
test('raw C quotes and comments defer Chinese punctuation until a safe boundary',()=>{
    const text='printf("你好。 a != 2! 25 / 3? \\\"继续\\\""); /* 注释！\n不分句。 */ 然后继续。\n// 行注释！不抢读。\na /= 3。';
    const parts=streamedSentences(text);
    assert.ok(parts.some(part=>part.text.includes('printf("你好。 a != 2! 25 / 3? \\\"继续\\\""); /* 注释！\n不分句。 */')));
    assert.ok(parts.some(part=>part.text.includes('// 行注释！不抢读。\n')));
});
test('unclosed code and math do not hang after the final done event flush',()=>{
    for(const text of ['```c\n'+ 'x'.repeat(300),'计算 $25 / 3','计算 \\[25 / 3','printf("未闭合！']) {
        assert.equal(core.sentences(text).parts.length,0);
        const complete=core.sentences(text,true);
        assert.equal(complete.parts.map(part=>part.text).join(''),text);
        assert.equal(complete.rest,'');
    }
});
test('length boundaries never split a UTF-16 surrogate pair during streaming or final flush',()=>{
    for(const text of ['x'.repeat(240)+'😀后续。','x'.repeat(240)+'😀','x'.repeat(481)+'😀后续']) {
        const parts=streamedSentences(text);
        for(const part of parts) {
            assert.equal(/[\uD800-\uDBFF]$/.test(part.text),false);
            assert.equal(/^[\uDC00-\uDFFF]/.test(part.text),false);
        }
        assert.ok(parts.some(part=>part.text.includes('😀')));
    }
    const prefix='x'.repeat(240)+'\uD83D';
    assert.equal(core.sentences(prefix).parts.length,0);
    assert.equal(core.sentences(prefix+'\uDE00').parts.length,0);
    const complete=core.sentences(prefix+'\uDE00',true);
    assert.equal(complete.parts.length,1);
    assert.equal(complete.parts[0].text,'x'.repeat(240)+'😀');
    assert.equal(complete.parts[0].end,242);
});
