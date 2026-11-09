/* Read C symbols aloud without changing the displayed/saved lesson or its UTF-16 positions. */
(() => {
    'use strict';
    const MAX_SOURCE = 32000, MAX_SPOKEN = 160000;
    const operators = {
        '>>=':'右移后赋值', '<<=':'左移后赋值', '++':'自增', '--':'自减',
        '==':'等于', '!=':'不等于', '>=':'大于等于', '<=':'小于等于',
        '&&':'逻辑与', '||':'逻辑或', '+=':'加上后赋值', '-=':'减去后赋值',
        '*=':'乘以后赋值', '/=':'除以后赋值', '%=':'取余后赋值',
        '&=':'按位与后赋值', '|=':'按位或后赋值', '^=':'按位异或后赋值',
        '<<':'左移', '>>':'右移', '->':'箭头成员访问', '+':'加', '-':'减',
        '×':'乘以', '÷':'除以', '≤':'小于等于', '≥':'大于等于', '≠':'不等于',
        '>':'大于', '<':'小于', '!':'逻辑非', '^':'按位异或', '~':'按位取反',
        '|':'按位或', '?':'问号', ':':'冒号', ';':'分号',
        '(':'左括号', ')':'右括号', '[':'左方括号', ']':'右方括号',
        '{':'左花括号', '}':'右花括号'
    };
    const operatorKeys = Object.keys(operators).sort((a,b) => b.length-a.length);
    const literalSymbols = {'/':'斜杠', '\\':'反斜杠', '*':'星号', '%':'百分号',
        '=':'等号', '+':'加号', '-':'减号', '&':'与号', '|':'竖线', '^':'插入符',
        '~':'波浪号', '<':'小于号', '>':'大于号', '!':'感叹号'};
    const latex = {times:'乘以',cdot:'乘以',div:'除以',bmod:'取余',mod:'取余',
        leq:'小于等于',le:'小于等于',geq:'大于等于',ge:'大于等于',neq:'不等于',ne:'不等于'};

    function prepare(value) {
        const source = typeof value === 'string' ? value : '';
        if(source.length > MAX_SOURCE)throw new RangeError('朗读文本过长，请拆成小步骤。');
        const output = [], positions = [0]; let spokenLength = 0, fenced = false, inline = false, bold = '';

        // Each replacement occupies exactly its source span. Interior positions stay at its
        // start; only a completed spoken token advances past the original operator.
        function add(text, start, end, verbatim=false) {
            positions[spokenLength] = Math.max(positions[spokenLength], start);
            if(!text) {positions[spokenLength] = Math.max(positions[spokenLength],end);return;}
            if(spokenLength+text.length > MAX_SPOKEN)throw new RangeError('朗读文本过长，请拆成小步骤。');
            output.push(text);
            for(let n=1;n<=text.length;n++)positions.push(verbatim ? start+n : (n===text.length ? end : start));
            spokenLength += text.length;
        }
        function word(text,start,end) {add(' '+text+' ',start,end);}
        function literal(start,end) {
            for(let n=start;n<end;) {
                const ch=source[n];
                if(literalSymbols[ch]) {word(literalSymbols[ch],n,n+1);n++;}
                else {const length=source.codePointAt(n)>0xffff ? 2 : 1;add(source.slice(n,n+length),n,n+length,true);n+=length;}
            }
        }
        function before(index) {return source.slice(0,index).trimEnd().slice(-1);}
        function after(index) {return source.slice(index).trimStart()[0] || '';}
        function operandLeft(index) {return /[A-Za-z_\d)\]]/.test(before(index));}
        function operandRight(index) {return /^[+\-~!*]*\s*[A-Za-z_\d(]/.test(source.slice(index).trimStart());}
        function closingEmphasis(marker,start,end) {
            for(let at=source.indexOf(marker,start);at>=0 && at<end;at=source.indexOf(marker,at+2))
                if(at>0 && !/\s/.test(source[at-1]) && !/[A-Za-z_\d]/.test(source[at+2] || ''))return true;
            return false;
        }
        function equalName(index) {
            const left=source.slice(0,index).split(/[;；，。:\n]/).pop().trim();
            // Do not call a numerical equality an assignment merely because it contains '='.
            if(/^(?:(?:unsigned|signed|long|short|int|float|double|char|const|volatile)\s+)*\**\s*[A-Za-z_]\w*(?:\s*(?:\[[^\]]*\]|(?:\.|->)[A-Za-z_]\w*))*\s*$/.test(left))return '赋值为';
            if(/\d\s*$/.test(left) || /[+*/%×÷]/.test(left))return '等于';
            return '等号';
        }
        function starName(index) {
            const left=source.slice(Math.max(0,index-100),index);
            if(/\b(?:int|float|double|char|void|size_t|FILE|struct\s+[A-Za-z_]\w*)\s*\**\s*$/.test(left))return '指针符号';
            if(operandLeft(index) && operandRight(index+1))return '乘以';
            if(!operandLeft(index) && /[A-Za-z_(]/.test(after(index+1)))return '解引用';
            return '星号';
        }
        function group(index,end) {
            if(source[index]!=='{')return null;
            let depth=1;
            for(let n=index+1;n<end;n++) {
                if(source[n]==='\\') {n++;continue;}
                if(source[n]==='{') {if(++depth>20)return null;}
                if(source[n]==='}' && --depth===0)return {start:index+1,end:n,next:n+1};
            }
            return null;
        }
        function scan(start,end,depth=0) {
            for(let i=start;i<end;) {
                const rest=source.slice(i,end), lineStart=i===0 || source[i-1]==='\n';
                if(lineStart && /^\s{0,3}(?:```|~~~)/.test(rest)) {
                    const newline=source.indexOf('\n',i), finish=newline<0 ? end : Math.min(end,newline+1);
                    fenced=!fenced;inline=false;add('',i,finish);i=finish;continue;
                }
                if(!fenced && !inline && lineStart) {
                    const marker=/^(?:\s{0,3}#{1,6}\s+|\s{0,3}>\s+|\s{0,3}(?:[-*+]\s+|\d+[.)]\s+))/.exec(rest);
                    if(marker) {add('',i,i+marker[0].length);i+=marker[0].length;continue;}
                }
                if(source[i]==='`') {let n=i+1;while(n<end && source[n]==='`')n++;inline=!inline;add('',i,n);i=n;continue;}
                if(!fenced && !inline && (rest.startsWith('**') || rest.startsWith('__'))) {
                    const marker=rest.slice(0,2);
                    const closing=bold===marker && i>0 && !/\s/.test(source[i-1]);
                    const opening=!/[A-Za-z_\d]/.test(source[i-1] || '') && !/\s/.test(source[i+2] || '') && closingEmphasis(marker,i+2,end);
                    if(closing || opening) {bold=closing ? '' : marker;add('',i,i+2);i+=2;continue;}
                }
                // Markdown link destinations are not instructional code. Keep/read its label only.
                if(!fenced && !inline && source[i]==='[') {
                    const link=/^\[([^\]\n]+)\]\((?:https?:\/\/|mailto:)[^\s)]*\)/.exec(rest);
                    if(link) {add('',i,i+1);scan(i+1,i+1+link[1].length,depth+1);add('',i+1+link[1].length,i+link[0].length);i+=link[0].length;continue;}
                }
                const url=/^(?:https?|ftp):\/\/[^\s<>"'`，。；！？、（）]+/.exec(rest);
                const path=/^(?:[A-Za-z]:[\\/][^\s<>"'`，。；！？、（）]+|\.{1,2}[\\/][^\s<>"'`，。；！？、（）]+|\/[A-Za-z_][\w.-]*(?:\/[\w.-]+)+)/.exec(rest);
                // A left operand takes precedence: `a /b/c` is chained division,
                // not a POSIX path merely because a space precedes its first slash.
                if(url || (path && !operandLeft(i) && (i===0 || /[\s，。；（]/.test(source[i-1])))) {const token=(url || path)[0];literal(i,i+token.length);i+=token.length;continue;}
                if(source[i]==='"' || source[i]==="'") {
                    const quote=source[i];let n=i+1;
                    while(n<end) {if(source[n]==='\\') {n+=2;continue;}if(source[n++]===quote)break;}
                    n=Math.min(n,end);word(quote==='"' ? '双引号' : '单引号',i,i+1);
                    const closed=n>i+1 && source[n-1]===quote;
                    literal(i+1,closed ? n-1 : n);if(closed)word(quote==='"' ? '双引号' : '单引号',n-1,n);i=n;continue;
                }
                if(rest.startsWith('//') || rest.startsWith('/*')) {
                    const block=rest.startsWith('/*'), stop=block ? source.indexOf('*/',i+2) : source.indexOf('\n',i+2);
                    const finish=stop<0 ? end : Math.min(end,stop+(block ? 2 : 0));
                    word(block ? '块注释' : '双斜杠注释',i,i+2);literal(i+2,block && stop>=0 ? Math.min(stop,end) : finish);
                    if(block && stop>=0 && stop+2<=end)add('',stop,stop+2);i=finish;continue;
                }
                if(source[i]==='\\') {
                    const command=/^\\([A-Za-z]+)(?![A-Za-z])/.exec(rest);
                    if(command) {
                        const name=command[1], next=i+command[0].length;
                        if(name==='frac' && depth<20) {
                            const first=group(next,end), second=first && group(first.next,end);
                            if(first && second) {
                                const simple=part=>/^(?:[A-Za-z_]\w*|[+\-]?\d+(?:\.\d+)?)$/.test(source.slice(part.start,part.end).trim());
                                const firstGroup=!simple(first), secondGroup=!simple(second);
                                add('',i,first.start);if(firstGroup)word('左括号',first.start,first.start);
                                scan(first.start,first.end,depth+1);if(firstGroup)word('右括号',first.end,first.end);
                                word('除以',first.end,second.start);if(secondGroup)word('左括号',second.start,second.start);
                                scan(second.start,second.end,depth+1);if(secondGroup)word('右括号',second.end,second.end);
                                add('',second.end,second.next);i=second.next;continue;
                            }
                        }
                        if(latex[name]) {word(latex[name],i,next);i=next;continue;}
                        if(name==='left' || name==='right') {add('',i,next);i=next;continue;}
                        // Unknown commands keep their name, rather than inventing mathematical meaning.
                        word('反斜杠',i,i+1);add(name,i+1,next,true);i=next;continue;
                    }
                    if(/[()[\]]/.test(source[i+1] || '')) {add('',i,i+2);i+=2;continue;}
                    if(source[i+1]==='%') {word('百分号',i,i+2);i+=2;continue;}
                    word('反斜杠',i,i+1);i++;continue;
                }
                if(source[i]==='$' && !fenced && !inline) {add('',i,i+1);i++;continue;}
                // A terminal/prose percentage differs from binary C remainder, including decimals.
                const percent=/^\d+(?:\.\d+)?\s*%(?=\s*(?:$|[，。；！？」）,.;!?)]|的|左右|以上|以下|完成|正确|学生|概率|时))/.exec(rest);
                if(percent) {const number=/^\d+(?:\.\d+)?/.exec(percent[0])[0];word('百分之',i,i);add(number,i,i+number.length,true);add('',i+number.length,i+percent[0].length);i+=percent[0].length;continue;}
                if((source[i]==='-' || source[i]==='+') && !rest.startsWith(source[i]+source[i]) && !rest.startsWith(source[i]+'=') && !rest.startsWith('->') && !operandLeft(i) && operandRight(i+1)) {
                    word(source[i]==='-' ? '负' : '正',i,i+1);i++;continue;
                }
                let token=operatorKeys.find(key=>rest.startsWith(key));
                if(token) {word(operators[token],i,i+token.length);i+=token.length;continue;}
                const ch=source[i];
                if(ch==='/') {word(operandLeft(i) && operandRight(i+1) ? '除以' : '斜杠',i,i+1);i++;continue;}
                if(ch==='%') {word(operandLeft(i) && operandRight(i+1) ? '取余' : '百分号',i,i+1);i++;continue;}
                if(ch==='=') {word(equalName(i),i,i+1);i++;continue;}
                if(ch==='*') {word(starName(i),i,i+1);i++;continue;}
                if(ch==='&') {word(operandLeft(i) ? '按位与' : (operandRight(i+1) ? '取地址' : '与号'),i,i+1);i++;continue;}
                const length=source.codePointAt(i)>0xffff ? 2 : 1;add(source.slice(i,i+length),i,i+length,true);i+=length;
            }
        }
        scan(0,source.length);positions[spokenLength]=source.length;
        const text=output.join('');
        return {text,sourceOffset(index) {
            const finite=Number.isFinite(index) ? Math.floor(index) : 0;
            return positions[Math.min(spokenLength,Math.max(0,finite))];
        }};
    }
    window.TutorSpeech={prepare};
})();
