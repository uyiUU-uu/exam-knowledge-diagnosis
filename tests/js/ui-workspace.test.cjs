'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');

function setup(role='teacher',wide=true){
    const ids=new Map(),events=new Map(),frames=[];let storedRole=role,closed=0,resizes=0;
    class Element{
        constructor(tag='div'){this.tagName=tag;this.children=[];this.dataset={};this.style={};this.attributes={};this.textContent='';this.disabled=false;this.visible=true;this.clientWidth=320;this.clientHeight=200;}
        append(...nodes){this.children.push(...nodes);}prepend(...nodes){this.children.unshift(...nodes);}
        querySelector(selector){return this.children.find(n=>'.'+n.className===selector) || null;}
        querySelectorAll(){return this.controls || [];}
        setAttribute(name,value){this.attributes[name]=value;}
        getClientRects(){return this.visible ? [{}] : [];}
        focus(){document.activeElement=this;}
    }
    for(const name of ['section-overview','section-tutor','section-my-diagnosis','main-nav','workspace-content','workspace-context','auth-label','auth-login','auth-register','auth-logout','auth-modal','auth-form'])ids.set(name,new Element());
    const chart=new Element();const document={body:new Element('body'),activeElement:new Element('button'),getElementById:id=>ids.get(id),createElement:tag=>new Element(tag),querySelectorAll:()=>[chart],addEventListener:(name,fn)=>events.set(name,fn)};
    const media={matches:wide,addEventListener:(name,fn)=>events.set('media:'+name,fn)};
    const window={matchMedia:()=>media,addEventListener:(name,fn)=>events.set(name,fn),requestAnimationFrame:fn=>{frames.push(fn);return frames.length;},echarts:{getInstanceByDom:()=>({resize(){resizes++;}})},authClose(){closed++;ids.get('auth-modal').style.display='none';}};
    const localStorage={getItem:key=>{assert.equal(key,'c_edu_role');return storedRole;},setItem(){throw Error('Presentation code must not write account state');}};
    const source=fs.readFileSync(path.join(__dirname,'../../frontend/js/ui-workspace.js'),'utf8');
    const context={window,document,localStorage};vm.createContext(context);vm.runInContext(source,context);
    return {window,document,ids,events,media,chart,frames,get closed(){return closed;},get resizes(){return resizes;},setRole:value=>{storedRole=value;},reload:()=>vm.runInContext(source,context),flush:()=>{for(const fn of frames.splice(0))fn();},Element};
}

test('every existing workspace panel gets one clear title and description, without fabricated metrics',()=>{
    const ui=setup();const intro=ui.ids.get('section-tutor').children[0];
    assert.equal(intro.className,'workspace-intro');assert.equal(intro.children[1].textContent,'AI 讲解课堂');
    assert.match(intro.children[2].textContent,/分步讲解/);assert.equal(ui.ids.get('section-overview').children.length,1);
    ui.reload();assert.equal(ui.ids.get('section-overview').children.length,1);
});
test('logged-in account presentation uses Chinese role labels without changing role state',()=>{
    const ui=setup('student');assert.equal(ui.document.body.dataset.workspaceRole,'student');
    assert.equal(ui.ids.get('auth-label').textContent,'学生学习空间');assert.equal(ui.ids.get('workspace-context').textContent,'学生学习空间');
    assert.equal(ui.ids.get('auth-login').style.display,'none');assert.equal(ui.ids.get('auth-register').style.display,'none');assert.equal(ui.ids.get('auth-logout').style.display,'');
});
test('logout and unknown stored roles return to the visitor presentation',()=>{
    const ui=setup();for(const value of ['',null,'unknown-role']){ui.setRole(value);ui.window.WorkspaceUI.refresh();assert.equal(ui.document.body.dataset.workspaceRole,'visitor');assert.equal(ui.ids.get('auth-login').style.display,'');assert.equal(ui.ids.get('auth-logout').style.display,'none');}
});
test('the visitor landing page offers a clear welcome, then restores the teacher title after login',()=>{
    const ui=setup('');const welcome=ui.ids.get('section-overview').children[0];
    assert.equal(welcome.children[1].textContent,'让每一次作答，都有清晰的下一步');
    ui.setRole('teacher');ui.window.WorkspaceUI.refresh();assert.equal(welcome.children[1].textContent,'教学工作台');
});
test('desktop side navigation and tablet navigation have matching accessible orientations',()=>{
    const ui=setup('teacher',true);assert.equal(ui.ids.get('main-nav').attributes['aria-orientation'],'vertical');
    ui.media.matches=false;ui.events.get('media:change')();assert.equal(ui.ids.get('main-nav').attributes['aria-orientation'],'horizontal');
});
test('layout resize is batched and hidden chart instances are not resized to zero',()=>{
    const ui=setup();ui.window.WorkspaceUI.refresh();ui.events.get('resize')();assert.equal(ui.frames.length,1);
    ui.flush();assert.equal(ui.resizes,1);ui.chart.clientWidth=0;ui.events.get('resize')();ui.flush();assert.equal(ui.resizes,1);
});
test('login modal traps keyboard focus, skips hidden or disabled controls and accepts Escape',()=>{
    const ui=setup('');const form=ui.ids.get('auth-form'),modal=ui.ids.get('auth-modal');
    const first=new ui.Element('input'),hidden=new ui.Element('input'),last=new ui.Element('button');hidden.visible=false;
    form.controls=[first,hidden,last];modal.style.display='flex';let prevented=0;
    const key=(name,shift=false)=>ui.events.get('keydown')({key:name,shiftKey:shift,preventDefault(){prevented++;}});
    last.focus();key('Tab');assert.equal(ui.document.activeElement,first);first.focus();key('Tab',true);assert.equal(ui.document.activeElement,last);
    key('Escape');assert.equal(ui.closed,1);assert.equal(modal.style.display,'none');assert.equal(prevented,3);
});
test('ordinary workspace keypresses are never intercepted when the login modal is closed',()=>{
    const ui=setup();ui.ids.get('auth-modal').style.display='none';let prevented=false;
    ui.events.get('keydown')({key:'Tab',preventDefault(){prevented=true;}});assert.equal(prevented,false);
});
