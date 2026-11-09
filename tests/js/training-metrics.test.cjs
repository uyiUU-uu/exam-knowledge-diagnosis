'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');

// Execute the shipped completion renderers against isolated DOM/HTTP contracts.
// No browser, account, model training, network or project data writes are involved.
function completionUI(evaluation) {
    const elements = new Map(), requests = [];
    let intervalCallback;
    const document = {
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, {innerHTML:'', textContent:'', style:{}, removeAttribute(){}});
            return elements.get(id);
        }
    };
    const status = {
        status:'finished', progress_pct:100, val_auc:null, val_auc_defined:false,
        evaluation:{accuracy:1, rmse:0, ...evaluation}
    };
    const context = {
        document, API_BASE:'http://mock.invalid',
        fetch:async url => {
            assert.equal(url, 'http://mock.invalid/api/training-status/test-job');
            requests.push(url);
            return {json:async()=>status};
        },
        setInterval:callback=>{intervalCallback=callback; return 1;}, clearInterval(){}
    };
    vm.createContext(context);
    for (const filename of ['app-assessment.js', 'app-knowledge.js']) {
        const source=fs.readFileSync(path.join(__dirname, '../../frontend/js', filename), 'utf8');
        vm.runInContext(source, context, {filename});
    }
    return {
        context, document, requests,
        render:async mode => {
            if (mode==='upload') {
                await context.pollTraining('test-job');
                assert.match(document.getElementById('progress-metrics').innerHTML, /Val AUC 未定义/);
                return document.getElementById('upload-result').innerHTML;
            }
            context.pollRebuildJob('test-job');
            await intervalCallback();
            return document.getElementById('graph-edit-status').innerHTML;
        }
    };
}

for (const mode of ['upload', 'rebuild']) {
    test(`${mode} completion labels single-class test AUC as undefined`, async () => {
        const ui=completionUI({auc:null, auc_defined:false});
        const html=await ui.render(mode);
        assert.match(html, /AUC:? 未定义（单类测试集）/);
        assert.doesNotMatch(html, /AUC:? 0\.0%|NaN|undefined/);
        assert.equal(ui.requests.length,1);
    });

    test(`${mode} completion retains an actual zero AUC as 0.0%`, async () => {
        const ui=completionUI({auc:0, auc_defined:true});
        const html=await ui.render(mode);
        assert.match(html, /AUC:? 0\.0%/);
        assert.doesNotMatch(html, /未定义|NaN|undefined/);
    });

    test(`${mode} completion renders a defined nonzero AUC accurately`, async () => {
        const ui=completionUI({auc:0.8125, auc_defined:true});
        assert.match(await ui.render(mode), /AUC:? 81\.3%/);
    });

    test(`${mode} completion leaves absent AUC unavailable rather than inventing zero`, async () => {
        const ui=completionUI({});
        const html=await ui.render(mode);
        assert.match(html, /AUC:? --/);
        assert.doesNotMatch(html, /AUC:? 0\.0%|NaN|undefined/);
    });
}
