'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../frontend/js/tutor-speech.js'),'utf8'),{window});
const prepare=window.TutorSpeech.prepare;
const spoken=text=>prepare(text).text.replace(/\s+/g,' ').trim();

test('whitespace before chained division does not turn C operands into a path',()=>{
    assert.equal(spoken('a /b/c'),'a 除以 b 除以 c');
    assert.equal(spoken('int x = a /b/c;'),'int x 赋值为 a 除以 b 除以 c 分号');
    assert.equal(spoken('(a + b) /c/d'), '左括号 a 加 b 右括号 除以 c 除以 d');
});

test('the reported integer-division question reads division and remainder in both forms',()=>{
    assert.equal(spoken('a = 25 / 3 % 3'),'a 赋值为 25 除以 3 取余 3');
    assert.equal(spoken('25/3=8，8%3=2'),'25 除以 3 等于 8，8 取余 3 等于 2');
    assert.match(spoken('先算 `25 / 3`，再计算 `8 % 3`。'),/25 除以 3.*8 取余 3/);
});
test('longest operator wins after stream fragments have been joined',()=>{
    const chunks=['a =','=', ' b && c !','=', ' d; x /','=', ' 3; p -','>', 'value; x >','>= 1'];
    assert.equal(spoken(chunks.join('')),'a 等于 b 逻辑与 c 不等于 d 分号 x 除以后赋值 3 分号 p 箭头成员访问 value 分号 x 右移后赋值 1');
    assert.match(spoken('x<=3 || x>=9; i++; j--; x+=1; x%=3'),/小于等于.*逻辑或.*大于等于.*自增.*自减.*加上后赋值.*取余后赋值/);
});
test('arithmetic, unary and uncertain C pointers are not all called multiplication',()=>{
    assert.equal(spoken('2 * 3 × 4 ÷ 2'),'2 乘以 3 乘以 4 除以 2');
    assert.equal(spoken('int *p = &a; a = *p'),'int 指针符号 p 赋值为 取地址 a 分号 a 赋值为 解引用 p');
    assert.match(spoken('void **ptr'),/指针符号.*指针符号/);
    assert.equal(spoken('符号 *。'),'符号 星号 。');
});
test('strings, escaped strings and comments do not turn their slashes into division',()=>{
    const text='printf("25/3 %d \\" / "); // a / b\n/* x/y */ char c = \'/\';';
    const result=spoken(text);
    assert.match(result,/双引号 25 斜杠 3 百分号 d/);
    assert.match(result,/反斜杠/);
    assert.match(result,/双斜杠注释 a 斜杠 b/);
    assert.match(result,/块注释 x 斜杠 y/);
    assert.match(result,/单引号 斜杠 单引号/);
    assert.doesNotMatch(result,/除以/);
});
test('URL and path separators are spoken as separators, not arithmetic',()=>{
    const result=spoken('参考 https://example.com/a/b 和 C:\\tmp\\a.c 以及 /usr/include。');
    assert.match(result,/https: 斜杠 斜杠 example.com 斜杠 a 斜杠 b/);
    assert.match(result,/C: 反斜杠 tmp 反斜杠 a.c/);
    assert.match(result,/斜杠 usr 斜杠 include/);
    assert.doesNotMatch(result,/除以/);
});
test('percentage prose is distinct from the C remainder operator and format string',()=>{
    assert.equal(spoken('正确率80%，提升12.5%的学生。'),'正确率 百分之 80，提升 百分之 12.5的学生。');
    assert.equal(spoken('a % b；25 % 3'),'a 取余 b；25 取余 3');
    assert.match(spoken('printf("%d", a);'),/百分号 d/);
});
test('Markdown presentation is omitted but fenced and inline code symbols are preserved',()=>{
    const result=spoken('# 解法\n**第一步**\n```c\na = 25 / 3 % 3;\n```\n再看 `a != 2` 和 [文档](https://example.com/x)。');
    assert.equal(result,'解法 第一步 a 赋值为 25 除以 3 取余 3 分号 再看 a 不等于 2 和 文档。');
    assert.doesNotMatch(result,/星号|反引号|https|```/);
    assert.equal(spoken('user_name = total_count / 3'),'user_name 赋值为 total_count 除以 3');
});
test('common mathematical LaTeX is read explicitly; unsupported commands are not guessed',()=>{
    assert.equal(spoken('$\\frac{25}{3} \\bmod 3$'),'25 除以 3 取余 3');
    assert.equal(spoken('\\(2 \\times 3 \\div 2\\)'),'2 乘以 3 除以 2');
    assert.equal(spoken('\\frac{\\frac{8}{2}}{2}'),'左括号 8 除以 2 右括号 除以 2');
    assert.match(spoken('x \\neq y，x \\leq 3，\\unknown{x}'),/不等于.*小于等于.*反斜杠 unknown/);
});
test('retained UTF-16, repeated content and expanded operators have deterministic positions',()=>{
    const original='😀25/3，25/3', result=prepare(original);
    assert.equal(result.sourceOffset(0),0);assert.equal(result.sourceOffset(1),1);assert.equal(result.sourceOffset(2),2);
    const firstOperator=result.text.indexOf('除以'), secondOperator=result.text.indexOf('除以',firstOperator+2);
    assert.equal(result.sourceOffset(firstOperator),4);assert.equal(result.sourceOffset(secondOperator),9);
    assert.equal(result.sourceOffset(result.text.length),original.length);
    let previous=0;
    for(let n=0;n<=result.text.length;n++) {const offset=result.sourceOffset(n);assert.ok(offset>=previous && offset<=original.length);previous=offset;}
});
test('deleted Markdown/LaTeX boundaries still map back to the corresponding original symbols',()=>{
    const original='**25 / 3**', result=prepare(original);
    assert.equal(result.sourceOffset(0),2);
    const at=result.text.indexOf('除以');assert.equal(result.sourceOffset(at),original.indexOf('/'));
    assert.equal(result.sourceOffset(result.text.length),original.length);
    const fraction='\\frac{25}{3}', converted=prepare(fraction);
    assert.equal(converted.sourceOffset(0),fraction.indexOf('25'));
    assert.equal(converted.sourceOffset(converted.text.indexOf('3')),fraction.indexOf('3'));
    assert.equal(converted.sourceOffset(converted.text.length),fraction.length);
});
test('all maps are monotonic and bounded through escapes, formatting and nested fractions',()=>{
    for(const original of ['# 标题\n**a = 25 / 3**','\\frac{a+b}{3}，80%','"x/y\\n" // 25/3','[参考](https://x/y)\n😀a!=b']) {
        const result=prepare(original);let previous=0;
        for(let n=0;n<=result.text.length;n++) {const offset=result.sourceOffset(n);assert.ok(offset>=previous && offset<=original.length,`${original}: ${n}`);previous=offset;}
        assert.equal(result.sourceOffset(result.text.length+100),original.length);
        assert.equal(result.sourceOffset(-100),result.sourceOffset(0));
        assert.equal(result.sourceOffset(NaN),result.sourceOffset(0));
        assert.equal(result.sourceOffset(Infinity),result.sourceOffset(0));
    }
});
test('empty, unsupported input and length limits cannot create unbounded speech',()=>{
    assert.equal(prepare('').text,'');assert.equal(prepare(null).text,'');assert.equal(prepare({}).sourceOffset(0),0);
    assert.throws(()=>prepare('x'.repeat(32001)),/朗读文本过长/);
    assert.ok(prepare('x'.repeat(32000)).text.length<=160000);
    assert.throws(()=>prepare('['.repeat(32000)),/朗读文本过长/);
});
test('division accepts negative operands and explicit cast/grouping',()=>{
    assert.equal(spoken('25 / -3'),'25 除以 负 3');
    assert.equal(spoken('a / -b'),'a 除以 负 b');
    assert.equal(spoken('25 / (float)3'),'25 除以 左括号 float 右括号 3');
});
test('double C pointers are not paired as Markdown emphasis',()=>{
    assert.equal(spoken('int **p; int **q'),'int 指针符号 指针符号 p 分号 int 指针符号 指针符号 q');
    assert.equal(spoken('__解法__：**25/3**'),'解法：25 除以 3');
});
test('URL punctuation does not swallow a subsequent arithmetic explanation',()=>{
    assert.equal(spoken('https://x/y。25/3'),'https: 斜杠 斜杠 x 斜杠 y。25 除以 3');
    assert.equal(spoken('https://x/y，25/3'),'https: 斜杠 斜杠 x 斜杠 y，25 除以 3');
});
test('composite and nested LaTeX denominators preserve calculation grouping',()=>{
    assert.equal(spoken('\\frac{8}{\\frac{4}{2}}'),'8 除以 左括号 4 除以 2 右括号');
    assert.equal(spoken('\\frac{a+b}{c-d}'),'左括号 a 加 b 右括号 除以 左括号 c 减 d 右括号');
});
