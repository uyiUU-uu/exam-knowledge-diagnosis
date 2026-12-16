'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function view() {
    const nodes = new Map();
    const context = vm.createContext({
        document: { getElementById(id) {
            if (!nodes.has(id)) nodes.set(id, {value: '1', innerHTML: ''});
            return nodes.get(id);
        }},
        API_BASE:'', loadingHTML:()=>'', currentAuthContext:()=>1,
        errorHTML:text=>'ERROR ' + text, emptyHTML:text=>text
    });
    for (const file of ['app-assessment.js', 'app-knowledge.js', 'app-prescription.js']) {
        vm.runInContext(readFileSync(path.join(__dirname, '../../frontend/js', file), 'utf8'), context, {filename:file});
    }
    return context;
}

test('0.4 and 0.6 belong to the middle category', () => {
    const ui = view();
    assert.equal(ui.masteryColor(0.4), ui.masteryColor(0.6));
    assert.notEqual(ui.masteryColor(0.6), ui.masteryColor(0.6001));
});

test('class weakness count uses all chapter values, independent of the lowest five', async () => {
    const ui = view();
    ui.fetch = async () => ({ok:true, json:async()=>({
        total_students: 8, total_kp: 8, class_avg_mastery: 0.5, weakest_kps: Array(5),
        chapter_stats: {a: [{mastery_level:'薄弱'}], b: [{mastery_level:'一般'}, {mastery_level:'薄弱'}]}
    })});
    ui.renderClassChapterChart = ui.renderWeakestChart = () => {};
    await ui.loadClassStats();
    assert.match(ui.document.getElementById('class-stats').innerHTML, />2<\/div><div class="stat-label">班级均值/);
});

test('a training error must not be rendered as an empty prescription', async () => {
    const ui = view();
    ui.fetch = async () => ({ok:false, json:async()=>({detail:'模型正在训练'})});
    await ui.loadRecommendation();
    assert.equal(ui.document.getElementById('recommend-list').innerHTML, 'ERROR 模型正在训练');
});

test('changing students invalidates an outstanding prescription', async () => {
    const ui = view();
    ui.fetch = async () => ({ok:true, json:async()=>({diagnosis:[]})});
    const pending = ui.loadRecommendation();
    ui.document.getElementById('recommend-select').value = '2';
    await pending;
    assert.equal(ui.document.getElementById('recommend-list').innerHTML, '');
});
