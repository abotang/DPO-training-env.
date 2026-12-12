"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const web = path.join(__dirname, "..", "dpo_workbench", "web");
const source = fs.readFileSync(path.join(web, "app.js"), "utf8").replace(/\nstart\(\);\s*$/, "\n");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
assert.ok(html.indexOf('id="analysis-results-panel"') < html.indexOf('id="snapshot-case-form"'), "results precede the generation form");
assert.ok(html.includes('id="analysis-generation-settings"'));

const scrolls = [];
let document;
class Element {
  constructor(tag = "div") {
    this.tagName = tag.toLowerCase(); this.childNodes = []; this.parentElement = null;
    this.dataset = {}; this.attributes = {}; this.listeners = {}; this.className = "";
    this.id = ""; this.value = ""; this.disabled = false; this.open = false; this._text = "";
    const owner = this;
    this.classList = {
      contains(name) { return owner.className.split(/\s+/).includes(name); },
      add(...names) { owner.className = [...new Set([...owner.className.split(/\s+/).filter(Boolean), ...names])].join(" "); },
      remove(...names) { owner.className = owner.className.split(/\s+/).filter(name => !names.includes(name)).join(" "); },
      toggle(name, force) { if (force === undefined) force = !this.contains(name); if (force) this.add(name); else this.remove(name); return force; }
    };
  }
  get children() { return this.childNodes.filter(child => child instanceof Element && child.tagName !== "#text"); }
  get options() { return this.children; }
  add(option) { this.append(option); }
  get firstElementChild() { return this.children[0] || null; }
  get lastChild() { return this.childNodes.at(-1); }
  get isConnected() { return this === document.body || Boolean(this.parentElement?.isConnected); }
  get textContent() { return this._text + this.childNodes.map(child => child.textContent).join(""); }
  set textContent(value) { this.replaceChildren(); this._text = String(value); }
  contains(target) { return this === target || this.childNodes.some(child => child.contains(target)); }
  detach(child) {
    const index = this.childNodes.indexOf(child);
    if (index >= 0) this.childNodes.splice(index, 1);
    child.parentElement = null;
  }
  append(...children) {
    for (const child of children) {
      child.parentElement?.detach(child); child.parentElement = this; this.childNodes.push(child);
    }
  }
  prepend(...children) { for (const child of children.reverse()) this.insertBefore(child, this.childNodes[0] || null); }
  insertBefore(child, before) {
    child.parentElement?.detach(child); child.parentElement = this;
    const index = this.childNodes.indexOf(before);
    if (index < 0) this.childNodes.push(child); else this.childNodes.splice(index, 0, child);
  }
  replaceChildren(...children) {
    if (document?.activeElement && this.childNodes.some(child => child.contains(document.activeElement))) document.activeElement = null;
    this.childNodes.forEach(child => { child.parentElement = null; }); this.childNodes = []; this._text = "";
    this.append(...children);
  }
  setAttribute(name, value) { this.attributes[name] = String(value); if (name === "class") this.className = String(value); }
  hasAttribute(name) { return Object.hasOwn(this.attributes, name); }
  removeAttribute(name) { delete this.attributes[name]; }
  matches(selector) {
    return selector.split(",").some(part => {
      part = part.trim();
      if (part.startsWith("#")) return this.id === part.slice(1);
      if (part.startsWith(".")) return this.classList.contains(part.slice(1));
      const data = /^\[data-([\w-]+)\]$/.exec(part);
      if (data) return data[1].replace(/-([a-z])/g, (_match, letter) => letter.toUpperCase()) in this.dataset;
      return this.tagName === part;
    });
  }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) || null; }
  querySelectorAll(selector) {
    const result = [];
    const visit = node => { for (const child of node.children) { if (child.matches(selector)) result.push(child); visit(child); } };
    visit(this); return result;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); }
  async dispatch(type, properties = {}) {
    const event = { target: this, currentTarget: this, preventDefault() {}, ...properties };
    for (const callback of this.listeners[type] || []) await callback(event);
  }
  scrollIntoView(options) { scrolls.push({ element: this, options }); }
}
const body = new Element("body");
const ids = new Map();
document = {
  body, activeElement: null,
  createElement: tag => new Element(tag), createElementNS: (_ns, tag) => new Element(tag),
  createTextNode: text => { const node = new Element("#text"); node.textContent = text; return node; },
  querySelector(selector) {
    if (selector.startsWith("#")) {
      if (!ids.has(selector)) { const node = new Element(selector.includes("settings") ? "details" : "div"); node.id = selector.slice(1); ids.set(selector, node); body.append(node); }
      return ids.get(selector);
    }
    return body.querySelector(selector);
  },
  querySelectorAll: selector => body.querySelectorAll(selector)
};
class Option extends Element {
  constructor(label, value) { super("option"); this.textContent = label; this.value = value; }
}
const context = vm.createContext({ document, Map, Set, console, setTimeout, assert, scrolls, Element, Option, confirm: () => false });
vm.runInContext(fs.readFileSync(path.join(web, "review.js"), "utf8"), context);
vm.runInContext(source, context);
const handlersStart = source.indexOf('  for (const container of [$("#candidates"), $("#analysis-results")])');
const handlersEnd = source.indexOf('  $("#generate").addEventListener', handlersStart);
vm.runInContext(source.slice(handlersStart, handlersEnd), context);
const continueStart = source.indexOf('  $("#analysis-continue").addEventListener');
const continueEnd = source.indexOf('  $("#analysis-provider").addEventListener', continueStart);
vm.runInContext(source.slice(continueStart, continueEnd), context);

(async () => {
  await vm.runInContext(`(async () => {
    const make = (id, label, time) => ({ id, case_id:'case-a', content:'long content '.repeat(1500), model:'teacher', source:'cloud', label, note:'', created_at:time });
    const detail = {case:{id:'case-a',title:'Review sample',tags:['角色:situation_analysis']},context:{scenario_time:'start'},pairs:[],candidates:[
      make('old-a','bad','2026-01-01T00:00:01Z'),make('old-b','bad','2026-01-01T00:00:02Z'),
      make('old-c','bad','2026-01-01T00:00:03Z'),make('old-d','bad','2026-01-01T00:00:04Z')
    ]};
    state.analysisCaseId='case-a';state.analysisDetail=detail;state.activeId='case-a';state.detail=detail;state.view='capture';
    const main=$('#candidates'), right=$('#analysis-results');
    const render=()=>{renderCandidateFlow(main,detail,true);renderAnalysisResults();};
    const settle=()=>new Promise(resolve=>setTimeout(resolve,0));
    toast=()=>{};
    refreshCase=async()=>{render();};
    api=async(url,options)=>{
      if(options?.method==='PATCH'){
        const candidate=detail.candidates.find(item=>url.endsWith('/'+item.id));
        Object.assign(candidate,options.body);return detail;
      }
      return {markers:[],shapes:[],assignments:[],warnings:[]};
    };
    render();
    assert.equal(right.querySelectorAll('.candidate-card').length,0);
    assert.equal(main.querySelectorAll('.candidate-card').length,0);
    assert.equal(right.querySelector('.candidate-history').open,false);
    assert.ok(right.querySelector('.candidate-history').textContent.includes('已评估 4 份'));
    assert.ok(right.textContent.length<1200,'four long reviewed answers only leave short row excerpts');
    assert.equal($('#analysis-generation-settings').open,false);
    await $('#analysis-continue').dispatch('click');
    assert.equal($('#analysis-generation-settings').open,true,'generation controls remain reachable');

    detail.candidates.push(make('new-a','pending','2026-01-01T00:00:05Z'),make('new-b','pending','2026-01-01T00:00:06Z'));
    render();
    assert.equal(candidateFlowFor('case-a').activeId,'new-b');
    assert.equal(right.querySelectorAll('.candidate-card').length,1);
    assert.equal(main.querySelectorAll('.candidate-card').length,1);
    let card=right.querySelector('.candidate-card');
    assert.equal(card.children[1].className,'candidate-footer','rating and note controls precede long content');
    const textarea=card.querySelector('textarea');
    textarea.value='unsaved reasoning';document.activeElement=textarea;
    await right.dispatch('input',{target:textarea});
    assert.equal(main.querySelector('textarea').value,'unsaved reasoning','both review panes show the latest draft');
    const raw=card.querySelector('.analysis-raw-result');raw.open=true;await raw.dispatch('toggle');
    const preview=card.querySelector('.review-panel');preview.open=false;await preview.dispatch('toggle');
    detail.candidates.push(make('new-c','pending','2026-01-01T00:00:07Z'));
    render();
    assert.equal(right.querySelector('.candidate-card'),card,'polling retains the existing active DOM card');
    assert.equal(document.activeElement,textarea,'polling does not blur an unfinished note');
    assert.equal(textarea.value,'unsaved reasoning');
    assert.equal(candidateFlowFor('case-a').activeId,'new-b','an unrelated arrival does not steal the current card');
    assert.equal(right.querySelector('.candidate-pending-group').querySelectorAll('.candidate-queue-row')[0].dataset.queueCandidateId,'new-c');

    const rate=async label=>{
      const current=right.querySelector('.candidate-card');
      const button=current.querySelectorAll('[data-label]').find(item=>item.dataset.label===label);
      document.activeElement=button;
      await right.dispatch('click',{target:button});await settle();
    };
    await rate('bad');
    assert.equal(detail.candidates.find(item=>item.id==='new-b').note,'unsaved reasoning');
    assert.equal(candidateFlowFor('case-a').activeId,'new-c');
    assert.equal(right.querySelectorAll('.candidate-card').length,1);
    assert.equal(main.querySelector('.candidate-card').dataset.candidateId,'new-c','both workspaces advance together');
    await rate('bad');assert.equal(candidateFlowFor('case-a').activeId,'new-a');
    await rate('neutral');
    assert.equal(right.querySelectorAll('.candidate-card').length,0);
    assert.equal(main.querySelectorAll('.candidate-card').length,0);
    assert.equal(candidateFlowFor('case-a').activeId,null);

    const history=right.querySelector('.candidate-history');history.open=true;await history.dispatch('toggle');
    render();assert.equal(right.querySelector('.candidate-history').open,true,'history expansion survives polling');
    const reviewed=right.querySelector('.candidate-history').querySelectorAll('.candidate-queue-row').find(row=>row.dataset.queueCandidateId==='new-b');
    await reviewed.dispatch('click');
    card=right.querySelector('.candidate-card');
    assert.equal(card.dataset.candidateId,'new-b');
    assert.equal(card.querySelector('.analysis-raw-result').open,true,'raw JSON expansion is restored when revisiting a candidate');
    assert.equal(card.querySelector('.review-panel').open,false,'map collapse is restored when revisiting a candidate');
    assert.equal(right.querySelectorAll('.candidate-card').length,1,'reviewing history opens one full card only');

    const before=scrolls.length;
    document.activeElement=null;
    expectNewCandidates('case-a',detail.candidates,'new-job');
    detail.candidates.push(make('fresh-a','pending','2026-01-01T00:00:08Z'));
    render();
    assert.equal(candidateFlowFor('case-a').activeId,'fresh-a');
    assert.equal(scrolls.length,before+1,'first new generated answer scrolls into view once');
    assert.equal(scrolls.at(-1).options.block,'start');
    assert.equal($('#analysis-generation-settings').open,false);
    render();render();assert.equal(scrolls.length,before+1,'unchanged polls do not scroll again');
    detail.candidates.push(make('fresh-b','pending','2026-01-01T00:00:09Z'));
    render();assert.equal(candidateFlowFor('case-a').activeId,'fresh-a','later responses in the batch do not interrupt review');
    assert.equal(scrolls.length,before+1);

    card=right.querySelector('.candidate-card');
    const draft=card.querySelector('textarea');draft.value='keep this draft';document.activeElement=draft;
    await right.dispatch('input',{target:draft});
    expectNewCandidates('case-a',detail.candidates,'another-job');
    detail.candidates.push(make('fresh-c','pending','2026-01-01T00:00:10Z'));
    render();assert.equal(candidateFlowFor('case-a').activeId,'fresh-a');
    assert.equal(document.activeElement,draft);
    document.activeElement=null;await right.dispatch('focusout',{target:draft});await settle();
    assert.equal(candidateFlowFor('case-a').activeId,'fresh-c','queued auto-focus waits until note editing ends');
    assert.equal(state.notes.get('fresh-a'),'keep this draft');
    assert.equal(scrolls.length,before+2);

    chooseFlowCandidate('case-a','fresh-a');
    card=right.querySelector('.candidate-card');
    assert.equal(card.querySelector('textarea').value,'keep this draft','switching away and back preserves draft text');
    const save=card.querySelector('.save-note');document.activeElement=save;
    await right.dispatch('click',{target:save});await settle();
    assert.equal(candidateFlowFor('case-a').activeId,'fresh-a','saving only a note does not advance');
    assert.equal(detail.candidates.find(item=>item.id==='fresh-a').note,'keep this draft');

    const textDetail={case:{id:'case-text',title:'Text analysis',tags:['角色:situation_analysis','输出格式:纯文本']},
      context:{analysis_output_format:'text',scenario_time:'start'},pairs:[],candidates:[
        {id:'text-a',case_id:'case-text',content:'【整体态势】己方西侧分布；【核心制空区】证据不足，无法定位。',
         model:'teacher',source:'cloud',label:'pending',note:'',created_at:'2026-01-01T00:00:11Z'}]};
    state.analysisCaseId='case-text';state.analysisDetail=textDetail;
    renderCandidateFlow(right,textDetail,true);
    const textCard=right.querySelector('.candidate-card');
    assert.ok(textCard.querySelector('.analysis-text-answer').textContent.includes('己方西侧分布'));
    assert.equal(textCard.querySelector('.analysis-raw-result'),null,'new prose is visible directly, without a raw JSON disclosure');
    assert.equal(textCard.querySelector('.review-panel').open,false,'map review starts collapsed below the readable answer');

    const caseA = {case:{id:'pair-a',title:'Sample A'},pairs:[],candidates:[
      {...make('first','good','1'),content:'<i>literal</i> '+ 'a'.repeat(10000),note:'Saved rationale'},
      {...make('second','bad','2'),content:'b'.repeat(12000)}
    ]};
    const caseB = {case:{id:'pair-b',title:'Sample B'},pairs:[],candidates:[
      make('third','bad','1'),make('fourth','bad','2')
    ]};
    const pick=$('#chosen-select'), reject=$('#rejected-select'), note=$('#pair-note'), savePair=$('#save-pair'), compare=$('#pair-preview');
    const setNote=async value=>{ note.value=value; await note.dispatch('input'); };
    let pendingSave, calls=0;
    api=async(url,options={})=>{
      if(options.method==='POST'){
        calls++;
        await new Promise(resolve=>{pendingSave=resolve;});
        caseA.pairs.push({id:'confirmed',...options.body});
        return caseA;
      }
      if(options.method==='PATCH'){
        calls++;
        const candidate=caseA.candidates.find(item=>url.endsWith('/'+item.id));
        if(options.body.label && candidate.label!==options.body.label) {
          assert.deepEqual(options.body.expected.pair_ids,['confirmed']);
          caseA.pairs=[];
        }
        Object.assign(candidate,options.body);
        return caseA;
      }
      return url.endsWith('/pair-a')?caseA:caseB;
    };
    refreshCase=async id=>{if(id===state.activeId) await selectCase(id,{keepInputs:true});};
    await selectCase('pair-a');
    assert.equal(pick.value,'first','one good answer is preselected');
    assert.equal(reject.value,'second','one bad answer is preselected');
    assert.equal(savePair.disabled,false);
    assert.equal(calls,0,'preselection is not confirmation');
    const comparison=compare.querySelector('details');
    comparison.open=true;
    const texts=comparison.querySelectorAll('pre');
    assert.equal(texts.length,2);
    texts.forEach((el,index)=>assert.equal(el.textContent,caseA.candidates[index].content,'full literal content is available side by side'));
    assert.ok(comparison.textContent.includes('Saved rationale'));
    await setNote('draft A');
    await selectCase('pair-a');
    assert.equal(note.value,'draft A','reopening the same sample keeps the reason');
    assert.ok(compare.querySelector('details').open,'refresh retains the open comparison');
    await selectCase('pair-b');
    assert.equal(savePair.disabled,true,'no winner when both answers are bad');
    assert.equal(note.value,'');
    assert.equal(compare.querySelector('details'),null,'the previous comparison is removed');
    await selectCase('pair-a');
    assert.equal(note.value,'draft A','switching back restores the draft');
    caseA.candidates.push({...make('another','bad','3'),content:'alternate'});
    await refreshCase('pair-a');
    await savePair.dispatch('click');
    assert.equal(calls,1);
    assert.equal(note.disabled,true,'the submitted reason is locked while saving');
    reject.value='another'; await reject.dispatch('change');
    assert.equal(note.disabled,false,'a different draft remains editable while saving');
    assert.equal(note.value,'','a different pair has a separate draft');
    await setNote('draft alternate');
    pendingSave(); await settle();
    assert.equal(note.value,'draft alternate','late save responses preserve newer drafts');
    assert.equal(caseA.pairs[0].note,'draft A');
    assert.equal(savePair.disabled,false);
    reject.value='second'; await reject.dispatch('change');
    assert.equal(note.value,'','only the submitted draft is cleared');
    assert.equal(savePair.disabled,true,'a confirmed pair cannot be submitted again');
    assert.ok(compare.textContent.includes('已确认'));
    await savePair.dispatch('click');
    assert.equal(calls,1,'duplicate confirmation makes no request');
    let confirmations=0;
    confirm=message=>{confirmations++; assert.match(message,/1 对/);return false;};
    chooseFlowCandidate('pair-a','first',true);
    const relabel=async label=>{
      const button=main.querySelectorAll('[data-label]').find(item=>item.dataset.label===label);
      await main.dispatch('click',{target:button});await settle();
    };
    await relabel('neutral');
    assert.equal(confirmations,1);
    assert.equal(calls,1,'cancel keeps the confirmed pair and prevents the PATCH');
    assert.equal(caseA.pairs.length,1);
    await relabel('good');
    assert.equal(confirmations,1,'reapplying the label does not prompt for removal');
    assert.equal(caseA.pairs.length,1);
    chooseFlowCandidate('pair-a','first',true);
    confirm=()=>true;
    await relabel('neutral');
    assert.equal(caseA.pairs.length,0);
    assert.equal(savePair.disabled,true);
  })()`, context);
  await vm.runInContext(`(async () => {
    assert.equal(parseImport('\\uFEFF{"instruction":"库存","chosen":"有","rejected":"空"}').length,1);
    const chat = {prompt:[{role:'user',content:'库存'}],chosen:[{role:'assistant',content:'有'}],rejected:[{role:'assistant',content:'空'}]};
    assert.equal(parseImport(JSON.stringify(chat)).length,1);
    assert.throws(()=>parseImport(JSON.stringify(Array(501).fill(chat))),/500/);
    assert.equal(stageLabel('incomplete',{bad_count:2,candidate_count:2}),'缺少优选回答');
    assert.ok(caseStages({stages:['ready','pending']}).includes('ready'));
    assert.ok(!caseStages({stages:['incomplete']}).includes('pending'));
    const buttons={};
    for (const split of ['bundle','train','eval','all']) {
      const button = new Element('button');
      button.dataset.export=split;
      buttons[split]=button;
      document.body.append(button);
    }
    $('#export-format').value='trl';
    $('#export-ratio').value='0.1';
    const summary={pairs:3,train_pairs:3,eval_pairs:0,cases:2,groups:1,train_groups:1,eval_groups:0,revision:'id-a'};
    api=async()=>summary;
    await updateExportPreview();
    assert.equal(buttons.eval.disabled,true);
    assert.equal(buttons.bundle.disabled,false);
    assert.ok($('#export-preview').textContent.includes('只有一个独立分组'));
    $('#export-format').value='audit';
    updateExportButtons();
    assert.equal(buttons.bundle.hidden,true);
    assert.equal(buttons.all.disabled,false);
    $('#export-format').value='llamafactory';
    let finishOld;
    api=async()=>new Promise(resolve=>{finishOld=resolve;});
    const oldPreview=updateExportPreview();
    assert.equal(buttons.bundle.disabled,true);
    api=async()=>({...summary,groups:2,train_pairs:2,eval_pairs:1,eval_groups:1,revision:'id-b',cyclic_case_ids:['review']});
    await updateExportPreview();
    finishOld(summary);
    await oldPreview;
    assert.equal(buttons.eval.disabled,false);
    assert.equal(buttons.bundle.hidden,false);
    assert.ok($('#export-preview').textContent.includes('33.3%'));
    assert.ok($('#export-preview').textContent.includes('循环偏好'));
    assert.ok($('#export-footnote').textContent.includes('dataset_info.json'));
    let requestURL,filename;
    fetch=async url=>{requestURL=url;return {ok:true,headers:{get:()=>null},blob:async()=>({})};};
    saveBlob=(_,name)=>{filename=name;};
    await downloadExport('bundle');
    assert.ok(requestURL.includes('revision=id-b'));
    assert.equal(filename,'dpo_llamafactory.zip');
  })()`, context);
  console.log("DPO compact candidate evaluation flow tests passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
