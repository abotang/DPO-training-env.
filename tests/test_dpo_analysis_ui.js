"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.join(__dirname, "..", "dpo_workbench", "web");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8");
const source = fs.readFileSync(path.join(root, "app.js"), "utf8").replace(/\nstart\(\);\s*$/, "\n");
const originalPrompt = /<textarea id="analysis-user-prompt"[^>]*>([\s\S]*?)<\/textarea>/.exec(html)?.[1];
assert.ok(originalPrompt, "the analysis editor contains a default instruction");
for (const heading of ["【整体态势】", "【己方防御重心】", "【敌方可能进攻轴线】", "【核心制空区】"]) {
  assert.ok(originalPrompt.includes(heading), `missing Chinese section: ${heading}`);
}
assert.ok(originalPrompt.includes("只输出上述中文文本"));
assert.ok(!originalPrompt.includes("mission_intents"));
assert.ok(html.includes('id="analysis-user-prompt"'));
assert.ok(!/<textarea id="analysis-user-prompt"[^>]*readonly/.test(html), "analysis prompt can be edited for a new round");
assert.ok(html.includes('id="analysis-delete-case"'));
assert.ok(html.includes('id="delete-case"'));
assert.ok(html.includes('id="analysis-frozen-instruction"'));
assert.ok(!html.includes("联合指挥"));
assert.ok(!html.includes('id="create-demo-joint"'));
assert.ok(html.includes('name="enable_thinking"'));
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]);
assert.equal(ids.length, new Set(ids).size, "HTML IDs stay unique");
for (const [, id] of source.matchAll(/\$\("#([A-Za-z0-9_-]+)"/g)) {
  assert.ok(ids.includes(id), `missing HTML binding: ${id}`);
}

const elements = new Map();
function element(key) {
  if (elements.has(key)) return elements.get(key);
  const classes = new Set();
  const result = {
    key, value: "", textContent: "", checked: true, disabled: false,
    children: [], dataset: {}, listeners: {},
    classList: {
      add(...values) { values.forEach(value => classes.add(value)); },
      remove(...values) { values.forEach(value => classes.delete(value)); },
      toggle(value, force) { if (force) classes.add(value); else classes.delete(value); }
    },
    setAttribute() {}, removeAttribute() {},
    replaceChildren(...children) { this.children = children; this.textContent = ""; },
    append(...children) { this.children.push(...children); },
    addEventListener(type, callback) { this.listeners[type] = callback; },
    querySelector(selector) { return element(`${key} ${selector}`); },
    querySelectorAll() { return []; },
    reportValidity() { return true; }, reset() {}, close() {},
    elements: new Proxy({}, { get: (_object, field) => element(`${key} field ${String(field)}`) })
  };
  elements.set(key, result);
  return result;
}
const context = vm.createContext({
  document: { querySelector: element, querySelectorAll: () => [], createElement: tag => element(`created-${tag}-${Math.random()}`) },
  Map, Set, console, setTimeout, clearTimeout, originalPrompt, assert, element, elements,
  confirm: () => true,
  DPOReview: { forgetCandidate() {} },
  FormData: class {
    constructor(form) { this.form = form; }
    *[Symbol.iterator]() { yield* Object.entries(this.form.fields || {}); }
  }
});
vm.runInContext(source, context);

(async () => {
  await vm.runInContext(`(async () => {
    bindEvents();
    toast = () => {};
    refreshBootstrap = async () => {};
    renderAnalysisResults = () => {};
    renderAnalysisStatus = () => {};
    refreshAnalysisCase = async () => {};
    const originalAcceptSnapshot = acceptSnapshot;
    acceptSnapshot = snapshot => { state.snapshot = snapshot; state.snapshotRequestedId = snapshot.id; };
    pollJob = () => {};
    const originalSelectCase = selectCase;
    let navigation = 0;
    selectCase = async () => { navigation += 1; };
    const settle = () => new Promise(resolve => setTimeout(resolve, 0));
    state.providers = [{ id: 'aliyun' }];
    $('#initial-provider').value = 'aliyun';
    $('#analysis-provider').value = 'aliyun';
    $('#initial-count').value = '2';
    $('#analysis-count').value = '2';
    $('#phase-template').value = 'situation_analysis_initial';
    const form = $('#snapshot-case-form');
    form.elements.instruction.value = originalPrompt;
    form.elements.title.value = '';
    form.elements.tags.value = 'first, analysis';
    $('#generalization-group').value = 'layout-family';

    let calls = [];
    api = async (url, options) => { calls.push({url, body: options.body}); throw Error('initial gate failed'); };
    $('#initial-analyze').listeners.click({currentTarget: $('#initial-analyze')});
    await settle();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, '/api/middleware/capture');
    assert.equal(calls[0].body.initial_only, true);
    assert.equal(calls[0].body.generalization_group, 'layout-family');
    $('#initial-only').checked = false;
    calls = [];
    $('#initial-analyze').listeners.click({currentTarget: $('#initial-analyze')});
    await settle();
    assert.equal(calls[0].body.initial_only, false, 'current-stage analysis does not require the initial gate');
    $('#initial-only').checked = true;

    let captured;
    calls = [];
    api = async (url, options) => {
      calls.push({url, body: options?.body});
      if (url === '/api/middleware/capture') return new Promise(resolve => { captured = resolve; });
      if (url === '/api/snapshots/snapshot-a/analysis-case') return {case:{id:'analysis-a',tags:['角色:situation_analysis']}, candidates:[], pairs:[]};
      if (url === '/api/cases/analysis-a/generate') return {job_id:'analysis-job'};
      throw Error('unexpected API ' + url);
    };
    $('#initial-analyze').listeners.click({currentTarget: $('#initial-analyze')});
    form.elements.instruction.value = 'later field mutation';
    $('#generalization-group').value = 'later-group';
    $('#initial-provider').value = 'later-provider';
    captured({snapshot:{id:'snapshot-a'}});
    await settle();
    assert.equal(calls.map(call => call.url).join('|'), '/api/middleware/capture|/api/snapshots/snapshot-a/analysis-case|/api/cases/analysis-a/generate');
    assert.equal(calls[1].body.instruction, originalPrompt);
    assert.equal(calls[2].body.provider_id, 'aliyun');
    assert.equal(calls[2].body.count, 2);
    assert.equal(state.analysisCaseId, 'analysis-a');
    assert.equal(navigation, 0, 'one-click results stay in the right-hand analysis workspace');

    form.elements.instruction.value = originalPrompt;
    calls = [];
    api = async (url, options) => {
      calls.push({url,body:options?.body});
      if (url.endsWith('/analysis-case')) return {case:{id:'analysis-b',tags:['角色:situation_analysis']},candidates:[],pairs:[]};
      return {job_id:'job-b'};
    };
    $('#create-analysis-case').listeners.click({currentTarget: $('#create-analysis-case')});
    await settle();
    assert.equal(calls.length, 1, 'creating a sample alone never calls the cloud model');
    assert.equal(calls[0].url, '/api/snapshots/snapshot-a/analysis-case');

    calls = [];
    $('#analyze-snapshot').listeners.click({currentTarget: $('#analyze-snapshot')});
    await settle();
    assert.equal(calls.length, 2);
    assert.equal(calls[0].url, '/api/snapshots/snapshot-a/analysis-case');
    assert.equal(calls[1].url, '/api/cases/analysis-b/generate');

    form.elements.instruction.value = '增加依据约束，只根据已探测目标判断轴线';
    calls = [];
    $('#analyze-snapshot').listeners.click({currentTarget: $('#analyze-snapshot')});
    await settle();
    assert.equal(calls[0].body.instruction, form.elements.instruction.value, 'edited wording is frozen into a newly created analysis round');
    assert.equal(calls[1].url, '/api/cases/analysis-b/generate');
    form.elements.instruction.value = originalPrompt;

    elements.set('#analysis-user-prompt', form.elements.instruction);
    state.analysisDetail = {case:{id:'analysis-b'},context:{instruction:'旧组已经冻结的提示词'},candidates:[],pairs:[]};
    $('#analysis-use-frozen-prompt').listeners.click();
    assert.equal(form.elements.instruction.value,'旧组已经冻结的提示词','the frozen instruction can be copied into the new editable draft');
    assert.equal($('#analysis-generation-settings').open,true);

    let refreshedCase;
    refreshCase = async id => { refreshedCase = id; };
    state.activeId = 'unrelated-case';
    state.detail = {case:{id:'unrelated-case'},pairs:[]};
    state.analysisDetail = {case:{id:'analysis-b'},pairs:[],candidates:[{id:'candidate-b',label:'pending',note:''}]};
    const card = element('inline-card');
    card.dataset = {caseId:'analysis-b',candidateId:'candidate-b'};
    card.querySelector = () => ({value:'依据来自输入'});
    const label = element('inline-label');
    label.dataset = {label:'good'};
    label.closest = () => card;
    const event = {target:{closest:()=>label}};
    calls = [];
    api = async (url, options) => { calls.push({url,body:options.body}); return {}; };
    $('#analysis-results').listeners.click(event);
    await settle();
    assert.equal(calls[0].url, '/api/candidates/candidate-b');
    assert.equal(calls[0].body.label, 'good');
    assert.deepEqual(calls[0].body.expected, {label:'pending',note:'',pair_ids:[]});
    assert.equal(refreshedCase, 'analysis-b', 'inline labels refresh their own analysis case, not the currently selected sidebar case');

    assert.equal(typeof $('#analysis-delete-case').listeners.click, 'function');
    assert.equal(typeof $('#delete-case').listeners.click, 'function');
    let confirmation = '';
    confirm = message => { confirmation = message; return false; };
    const deleteButton = element('delete-case-test');
    let deletedCalls = [];
    api = async (url, options) => { deletedCalls.push({url,method:options?.method}); return {}; };
    const disposable = {case:{id:'analysis-delete',title:'旧组'},candidates:[{id:'candidate-delete'}],pairs:[{chosen_id:'candidate-delete',rejected_id:'candidate-other'}]};
    state.analysisCaseId = 'analysis-delete';
    state.analysisDetail = disposable;
    state.activeId = 'analysis-delete';
    state.detail = disposable;
    state.snapshot = {id:'snapshot-a'};
    state.notes.set('candidate-delete','bad reason');
    candidateFlowFor('analysis-delete').rawOpen.set('candidate-delete',true);
    await deleteCaseFromWorkbench(deleteButton,'analysis-delete');
    assert.equal(deletedCalls.length,0,'cancelled deletion leaves data intact');
    assert.ok(confirmation.includes('1 份回答、1 对偏好数据'));
    assert.ok(confirmation.includes('态势快照会保留'));
    confirm = () => true;
    api = async () => { throw Error('generation still active'); };
    await deleteCaseFromWorkbench(deleteButton,'analysis-delete');
    assert.equal(state.analysisCaseId,'analysis-delete','server rejection leaves the current round visible');
    assert.equal(state.notes.has('candidate-delete'),true);
    api = async (url, options) => { deletedCalls.push({url,method:options?.method}); return {}; };
    await deleteCaseFromWorkbench(deleteButton,'analysis-delete');
    assert.equal(deletedCalls[0].url,'/api/cases/analysis-delete');
    assert.equal(deletedCalls[0].method,'DELETE');
    assert.equal(state.analysisCaseId,null);
    assert.equal(state.analysisDetail,null);
    assert.equal(state.activeId,null);
    assert.equal(state.detail,null);
    assert.equal(state.candidateFlows.has('analysis-delete'),false);
    assert.equal(state.notes.has('candidate-delete'),false);
    assert.equal(state.snapshot.id,'snapshot-a','deleting a review group keeps the source snapshot');

    const candidateCase = {case:{id:'analysis-candidate'},candidates:[{id:'candidate-c'}],pairs:[{chosen_id:'candidate-c',rejected_id:'candidate-d'}]};
    state.analysisCaseId = 'analysis-candidate';state.analysisDetail = candidateCase;
    state.notes.set('candidate-c','unsaved');
    const cardForDelete = element('card-for-delete');
    cardForDelete.dataset = {caseId:'analysis-candidate',candidateId:'candidate-c'};
    deletedCalls = [];
    await deleteCandidateFromWorkbench(element('delete-candidate-test'),cardForDelete);
    assert.equal(deletedCalls[0].url,'/api/candidates/candidate-c');
    assert.equal(deletedCalls[0].method,'DELETE');
    assert.equal(state.notes.has('candidate-c'),false);
    assert.equal(refreshedCase,'analysis-candidate');

    renderProviderList = () => {};
    renderProviderSelect = () => {};
    resetProviderForm({id:'provider-a',enable_thinking:false});
    assert.equal($('#provider-form').elements.enable_thinking.value, 'false');
    resetProviderForm({id:'provider-a',enable_thinking:null});
    assert.equal($('#provider-form').elements.enable_thinking.value, '');
    const providerForm = $('#provider-form');
    providerForm.fields = {id:'provider-a',name:'test',base_url:'https://example.invalid/v1',model:'model',api_key_env:'',api_key:'',temperature:'0.7',max_tokens:'2048',timeout:'120',enable_thinking:'false'};
    api = async (url, options) => { calls=[{url,body:options.body}];return {provider:{id:'provider-a'},providers:[{id:'provider-a',enable_thinking:options.body.enable_thinking}]}; };
    providerForm.listeners.submit({preventDefault(){},currentTarget:providerForm});
    await settle();
    assert.equal(calls[0].body.enable_thinking, false);
    providerForm.fields.enable_thinking = '';
    providerForm.listeners.submit({preventDefault(){},currentTarget:providerForm});
    await settle();
    assert.equal(calls[0].body.enable_thinking, null);
    renderCaseList = () => {};
    renderDetail = () => {};
    state.analysisCaseId = 'analysis-new';
    state.analysisDetail = {case:{id:'analysis-new'}};
    api = async () => ({case:{id:'analysis-old',tags:['角色:situation_analysis']},candidates:[],pairs:[]});
    await originalSelectCase('analysis-old', {keepInputs:true});
    assert.equal(state.analysisCaseId, 'analysis-new', 'background refresh of an older sidebar case must not replace the new right-hand analysis');
    await originalSelectCase('analysis-old');
    assert.equal(state.analysisCaseId, 'analysis-old', 'explicit user selection may load that analysis into the right-hand result area');

    acceptSnapshot = originalAcceptSnapshot;
    renderCaptureControls = () => {};
    renderSnapshot = () => {};
    renderAnalysisResults = () => {};
    $('#auto-monitor').checked = true;
    state.snapshot = {id:'old-snapshot',scenario_name:'wyp'};
    state.snapshotRequestedId = 'old-snapshot';
    state.snapshots = [state.snapshot];
    state.analysisCaseId = 'old-analysis';
    state.analysisDetail = {context:{snapshot_id:'old-snapshot'}};
    state.snapshotVersion = 10;
    state.monitorVersion = 1;
    state.monitoring = false;
    const nextSnapshot = {id:'new-snapshot',scenario_name:'new game',scenario_time:'2026-12-07 09:00:00'};
    calls = [];
    api = async (url, options) => {
      calls.push({url,body:options?.body});
      if (url === '/api/middleware/live') return {live:{scenario_name:'new game',scenario_time:'2026-12-07 09:00:00',situation:{side:[{activeUnits:[],contacts:[]}]}},initial_ready:true};
      return {snapshot:nextSnapshot};
    };
    await monitorInitialSituation();
    assert.equal(calls[0].url, '/api/middleware/live');
    assert.equal(calls[1].url, '/api/middleware/capture');
    assert.equal(calls[1].body.initial_only, true);
    assert.equal(state.snapshot.id, 'new-snapshot', 'monitor follows the newly loaded scenario');
    assert.equal(state.analysisCaseId, null, 'old analysis result is not shown for the new snapshot');
    assert.equal(state.analysisDetail, null);
    await monitorInitialSituation();
    assert.equal(state.snapshots.length, 2, 'repeated polls do not add a duplicate to the snapshot picker');
    calls = [];
    api = async (url, options) => {
      calls.push({url,body:options?.body});
      if (url === '/api/middleware/live') return {live:{scenario_name:'new game',scenario_time:'2026-12-07 09:05:00',situation:{side:[{activeUnits:[{id:'own'}],contacts:[]}]}},initial_ready:false};
      return {snapshot:{id:'stage-snapshot',scenario_name:'new game',scenario_time:'2026-12-07 09:05:01'}};
    };
    await monitorInitialSituation();
    assert.equal(calls.length,1,'live stage is read without saving every poll');
    assert.equal(state.snapshot.id,'new-snapshot','the frozen training snapshot is unchanged during live updates');
    assert.equal(state.live.live.scenario_time,'2026-12-07 09:05:00');
    $('#save-live-snapshot').listeners.click({currentTarget:$('#save-live-snapshot')});
    await settle();
    assert.equal(calls[1].url,'/api/middleware/capture');
    assert.equal(calls[1].body.initial_only,false);
    assert.equal(state.snapshot.id,'stage-snapshot');
    $('#snapshot-select').listeners.change({target:{value:'old-snapshot'}});
    assert.equal($('#auto-monitor').checked, false, 'manually selecting history pauses automatic follow');
  })()`, context);
  console.log("DPO independent analysis UI tests passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
