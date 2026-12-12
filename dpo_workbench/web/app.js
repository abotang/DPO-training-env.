"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = {
  token: "", cases: [], providers: [], stats: {}, activeId: null, requestedId: null, detail: null,
  filter: "all", query: "", notes: new Map(), jobs: new Map(), selectionVersion: 0,
  exportPreview: null, exportPreviewVersion: 0, bootstrapVersion: 0, pendingCandidates: new Set(), pendingPairCases: new Map(),
  view: "capture", snapshots: [], templates: [], middleware: null, snapshot: null, live: null,
  snapshotRequestedId: null, snapshotVersion: 0, creatingSnapshotCase: false,
  capturing: false, initialAnalyzing: false, importingDemo: false,
  monitoring: false, monitorVersion: 0,
  analysisCaseId: null, analysisDetail: null, analysisVersion: 0,
  candidateFlows: new Map(), pairDrafts: new Map(),
};
const labels = { good: "好", bad: "差", neutral: "待定", pending: "待标注" };
const MONITOR_INTERVAL_MS = 5000;
let monitorTimer = null;
const demoSample = {
  title: "游戏商店 NPC · 新手购买建议",
  system_prompt: "你是一款虚构冒险游戏中的商店 NPC。语气友好，建议应符合玩家当前金币和物品价格，不编造折扣。",
  prompt: "玩家刚进入新手村，有 30 金币。商店出售：恢复药水 10 金币、皮靴 25 金币、旅行背包 40 金币。玩家希望先熟悉村庄，并留一些金币。请以商店 NPC 的口吻给出简短建议。",
  tags: ["游戏 NPC", "示例数据"],
  candidates: [
    { content: "欢迎来到新手村！先带上一瓶 10 金币的恢复药水吧，这样还剩 20 金币。你可以轻装逛逛村庄，等弄清楚自己的需要，再回来挑选装备。", source: "manual", model: "示例回答 A", label: "good", note: "预算计算正确，符合探索需求，并保留了金币。" },
    { content: "欢迎！建议先购买 40 金币的旅行背包，再花 25 金币买皮靴。这样装备齐全，手里还会剩下 20 金币。", source: "manual", model: "示例回答 B", label: "bad", note: "购买总价超过现有金币，余额计算也不正确。" },
  ],
};

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function icon(name) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  el.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  el.append(use);
  return el;
}

function errorMessage(data, fallback) {
  if (typeof data.error === "string") return data.error;
  if (data.error && typeof data.error.message === "string") return data.error.message;
  if (typeof data.message === "string") return data.message;
  return fallback;
}

async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-DPO-Token"] = state.token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store" });
  } catch (_) {
    throw new Error("无法连接本地服务，请确认启动窗口仍在运行。尚未保存的内容仍保留在当前页面。");
  }
  let data;
  try { data = await response.json(); }
  catch (_) { throw new Error(`服务返回了无法读取的结果（HTTP ${response.status}）。`); }
  if (!response.ok) throw Object.assign(new Error(errorMessage(data, `请求失败（HTTP ${response.status}）`)), { status: response.status });
  return data;
}

function toast(message, type = "success") {
  const el = node("div", `toast ${type}`, message);
  $("#toast-region").append(el);
  setTimeout(() => el.remove(), type === "error" ? 7000 : 4000);
}

async function busy(button, task, errorTarget) {
  if (button.disabled) return;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  if (errorTarget) errorTarget.textContent = "";
  try { return await task(); }
  catch (error) {
    if (errorTarget) errorTarget.textContent = error.message;
    else toast(error.message, "error");
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
  }
}

function showDialog(id) {
  const dialog = $(id);
  $$(".form-error", dialog).forEach(el => { el.textContent = ""; });
  dialog.showModal();
}

function dateLabel(value) {
  if (!value) return "刚刚";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value).slice(0, 10) : date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

function candidateName(candidate, index) {
  if (!candidate) return "回答已不可用";
  return `${index >= 0 && index < 26 ? String.fromCharCode(65 + index) : `#${index + 1}`} · ${candidate.model || (candidate.source === "manual" ? "手动录入" : candidate.source || "候选回答")}`;
}

async function refreshBootstrap() {
  const version = ++state.bootstrapVersion;
  const data = await api("/api/bootstrap");
  if (version !== state.bootstrapVersion) return;
  state.token = data.csrf_token || state.token;
  state.workflowVersion = data.preference_workflow || 1;
  state.cases = data.cases || [];
  state.providers = data.providers || [];
  state.stats = data.stats || {};
  state.snapshots = data.snapshots || [];
  state.templates = (data.templates || []).filter(template => template.id !== "demo_joint_initial");
  state.middleware = data.middleware || null;
  for (const key of ["cases", "candidates", "pending", "pairs"]) {
    $(`#stat-${key}`).textContent = Number(state.stats[key] || 0).toLocaleString("zh-CN");
  }
  $("#connection-error").classList.toggle("hidden", state.workflowVersion >= 2);
  if (state.workflowVersion < 2) $("#connection-error").textContent = "网页已经升级。请重启桌面 DPO 服务并重新打开平台，启用新版导入、标注与导出。";
  renderCaseList();
  renderProviderSelect();
  renderCaptureControls();
}

function caseStages(item) {
  if (Array.isArray(item.stages)) return item.stages;
  // An already running server may still supply the older case summaries.
  const stages = Number(item.pending_count) ? ["pending"] : [];
  if (item.pair_count) stages.push("ready");
  else if (!stages.length) stages.push("incomplete");
  return stages;
}

function stageLabel(stage, item) {
  if (stage === "pending") return `待标注 ${item.pending_count} 份`;
  if (stage === "pairing") return "待配对";
  if (stage === "ready") return "可导出";
  if (!item.candidate_count) return "待补充回答";
  if (item.bad_count && !item.good_count) return "缺少优选回答";
  if (item.good_count && !item.bad_count) return "缺少劣选回答";
  return "待补充或复核";
}

function renderCaseList() {
  const list = $("#case-list");
  list.replaceChildren();
  const query = state.query.toLocaleLowerCase();
  const cases = state.cases.filter(item => {
    if (state.filter !== "all" && !caseStages(item).includes(state.filter)) return false;
    return !query || [item.title, item.prompt, item.system_prompt, item.context?.scenario_name, item.context?.scenario_time, item.context?.phase_name, ...(item.tags || [])].join(" ").toLocaleLowerCase().includes(query);
  });
  if (!cases.length) list.append(node("p", "sidebar-empty", state.cases.length ? "没有符合筛选条件的样本" : "创建第一个初始状态，开始积累数据。"));
  for (const item of cases) {
    const button = node("button", `case-item${state.activeId === item.id ? " active" : ""}`);
    button.type = "button";
    button.dataset.caseId = item.id;
    button.setAttribute("aria-current", state.activeId === item.id ? "true" : "false");
    button.title = item.title;
    button.append(node("span", "case-item-title", item.title));
    const meta = node("span", "case-item-meta");
    meta.append(node("span", "", `${Number(item.candidate_count || 0)} 份回答`), node("span", "", dateLabel(item.updated_at || item.created_at)));
    const count = node("span", `case-item-count${item.pair_count ? " ready" : ""}`);
    count.append(icon(item.pair_count ? "check" : "pair"), document.createTextNode(`${item.pair_count || 0} 对`));
    meta.append(count);
    button.append(meta);
    const stages = node("span", "case-stages");
    for (const stage of caseStages(item)) stages.append(node("span", `case-stage ${stage}`, stageLabel(stage, item)));
    button.append(stages);
    if (item.context) {
      const context = node("span", "case-item-context");
      if (item.context.scenario_time) context.append(node("span", "", item.context.scenario_time));
      if (item.context.phase_name) context.append(node("span", "", item.context.phase_name));
      button.append(context);
    }
    list.append(button);
  }
}

async function selectCase(id, { keepInputs = false } = {}) {
  const version = ++state.selectionVersion;
  state.requestedId = id;
  let detail;
  try { detail = await api(`/api/cases/${encodeURIComponent(id)}`); }
  catch (error) {
    if (version === state.selectionVersion) state.requestedId = state.activeId;
    throw error;
  }
  if (version !== state.selectionVersion) return;
  state.activeId = id;
  state.detail = detail;
  if (isAnalysisCase(detail) && (!keepInputs || !state.analysisCaseId || state.analysisCaseId === id)) {
    state.analysisCaseId = id;
    state.analysisDetail = detail;
    renderAnalysisResults();
  }
  if (!keepInputs) state.view = "annotate";
  try { localStorage.setItem("dpo-active-case", id); } catch (_) { /* Browser storage is optional. */ }
  renderCaseList();
  renderDetail();
}

async function refreshCase(id = state.activeId) {
  const selectionVersion = state.selectionVersion;
  await refreshBootstrap();
  if (id && id === state.analysisCaseId) await refreshAnalysisCase(id);
  if (id && state.activeId === id && state.requestedId === id && selectionVersion === state.selectionVersion) await selectCase(id, { keepInputs: true });
}

function renderDetail() {
  const detail = state.detail;
  setView(state.view);
  if (!detail) return;
  const item = detail.case;
  $("#case-title").textContent = item.title;
  $("#case-tags").replaceChildren(...(item.tags || []).map(tag => node("span", "tag", tag)));
  renderCaseContext(detail.context || item.context);
  $("#copy-case").classList.toggle("hidden", Boolean(detail.context || item.context));
  $("#delete-case").disabled = caseHasRunningJob(item.id);
  $("#prompt-content").textContent = item.prompt;
  $("#system-content").textContent = item.system_prompt || "";
  $("#system-container").classList.toggle("hidden", !item.system_prompt);
  const candidates = detail.candidates || [];
  $("#candidate-count").textContent = candidates.length;
  renderCandidateFlow($("#candidates"), detail, isAnalysisCase(detail));
  updatePairSelects();
  renderPairs();
  renderGenerationStatus();
}

function candidateFlowFor(caseId) {
  if (!state.candidateFlows.has(caseId)) state.candidateFlows.set(caseId, {
    activeId: null, mode: "pending", historyOpen: false, queueOpen: false,
    rawOpen: new Map(), previewOpen: new Map(), awaitNew: null, scrollPending: false,
    settingsOpen: null, hadCandidates: false,
  });
  return state.candidateFlows.get(caseId);
}

function newestCandidates(detail) {
  return (detail.candidates || []).map((candidate, index) => ({ candidate, index }))
    .sort((a, b) => String(b.candidate.created_at || "").localeCompare(String(a.candidate.created_at || "")) || b.index - a.index);
}

function candidateIsPending(candidate) { return !candidate.label || candidate.label === "pending"; }

function caseHasRunningJob(caseId) {
  return [...state.jobs.values()].some(job => job.case_id === caseId && ["queued", "running"].includes(job.status));
}

function isEditingCandidate(caseId) {
  const active = document.activeElement;
  const card = active?.closest?.("[data-candidate-id]");
  return card?.dataset.caseId === caseId && active.matches?.("textarea, input");
}

function reconcileCandidateFlow(detail) {
  const flow = candidateFlowFor(detail.case.id);
  const ordered = newestCandidates(detail);
  const pending = ordered.filter(item => candidateIsPending(item.candidate));
  const reviewed = ordered.filter(item => !candidateIsPending(item.candidate));
  if (flow.awaitNew) {
    const fresh = pending.find(item => !flow.awaitNew.baseline.has(item.candidate.id));
    if (fresh) {
      flow.awaitNew.foundId = fresh.candidate.id;
      if (!isEditingCandidate(detail.case.id)) {
        flow.activeId = fresh.candidate.id;
        flow.mode = "pending";
        flow.scrollPending = true;
        flow.settingsOpen = false;
        flow.awaitNew = null;
      }
    }
  }
  const current = ordered.find(item => item.candidate.id === flow.activeId);
  if (!current || (flow.mode !== "review" && !candidateIsPending(current.candidate))) {
    flow.activeId = pending[0]?.candidate.id || null;
    flow.mode = "pending";
  }
  if (ordered.length && !flow.hadCandidates) flow.settingsOpen = false;
  flow.hadCandidates = ordered.length > 0;
  if (flow.settingsOpen === null) flow.settingsOpen = !ordered.length;
  return { flow, ordered, pending, reviewed, current: ordered.find(item => item.candidate.id === flow.activeId) };
}

function expectNewCandidates(caseId, candidates, jobId) {
  candidateFlowFor(caseId).awaitNew = { baseline: new Set((candidates || []).map(candidate => candidate.id)), jobId, foundId: null };
}

function advanceAfterReview(caseId, candidateId, label, detail) {
  const flow = candidateFlowFor(caseId);
  if (flow.activeId !== candidateId) return;
  if (label === "pending") { flow.mode = "pending"; return; }
  flow.activeId = newestCandidates(detail || { candidates: [] })
    .find(item => item.candidate.id !== candidateId && candidateIsPending(item.candidate))?.candidate.id || null;
  flow.mode = "pending";
  flow.scrollPending = Boolean(flow.activeId);
}

function rerenderCandidateAreas(caseId) {
  if (state.detail?.case.id === caseId) renderCandidateFlow($("#candidates"), state.detail, isAnalysisCase(state.detail));
  if (state.analysisDetail?.case.id === caseId) renderAnalysisResults();
}

function chooseFlowCandidate(caseId, candidateId, review = false) {
  const flow = candidateFlowFor(caseId);
  flow.activeId = candidateId;
  flow.mode = review ? "review" : "pending";
  if (review) flow.historyOpen = true;
  flow.scrollPending = true;
  rerenderCandidateAreas(caseId);
}

function candidateQueueRow(item, caseId, currentId, reviewed = false) {
  const candidate = item.candidate;
  const button = node("button", `candidate-queue-row${candidate.id === currentId ? " active" : ""}`);
  button.type = "button";
  button.dataset.queueCandidateId = candidate.id;
  button.setAttribute("aria-current", candidate.id === currentId ? "true" : "false");
  button.setAttribute("aria-label", `${reviewed ? "复查" : "查看"} ${candidateName(candidate, item.index)}，${labels[candidate.label] || labels.pending}`);
  button.append(node("span", "candidate-queue-name", candidateName(candidate, item.index)),
    node("span", `label-badge badge-${candidate.label || "pending"}`, labels[candidate.label] || labels.pending));
  const excerpt = (candidate.note || candidate.content || "").replace(/\s+/g, " ").slice(0, 70);
  button.append(node("span", "candidate-queue-excerpt", excerpt));
  button.addEventListener("click", () => chooseFlowCandidate(caseId, candidate.id, reviewed));
  return button;
}

function renderCandidateFlow(container, detail, analysis = false) {
  const caseId = detail.case.id;
  const textAnalysis = analysis && isTextAnalysisCase(detail);
  const { flow, ordered, pending, reviewed, current } = reconcileCandidateFlow(detail);
  container.classList.add("candidate-flow");
  let shell = container._candidateFlowShell;
  if (!shell) {
    shell = {
      toolbar: node("div", "candidate-flow-toolbar"), queue: node("details", "candidate-pending-group"),
      queueSummary: node("summary"), queueList: node("div", "candidate-queue-list"), stage: node("div", "candidate-flow-stage"),
      history: node("details", "candidate-history"), historySummary: node("summary"), historyList: node("div", "candidate-queue-list"),
    };
    shell.queue.append(shell.queueSummary, shell.queueList);
    shell.history.append(shell.historySummary, shell.historyList);
    shell.queue.addEventListener("toggle", () => { if (shell.caseId) candidateFlowFor(shell.caseId).queueOpen = shell.queue.open; });
    shell.history.addEventListener("toggle", () => { if (shell.caseId) candidateFlowFor(shell.caseId).historyOpen = shell.history.open; });
    container.replaceChildren(shell.toolbar, shell.queue, shell.stage, shell.history);
    container._candidateFlowShell = shell;
  }
  shell.caseId = caseId;
  const info = node("div", "candidate-flow-counts");
  info.append(node("strong", "", pending.length ? `待标注 ${pending.length} 份` : ordered.length ? "本组已评估完成" : "尚无候选回答"),
    node("span", "", `已评估 ${reviewed.length} 份${current && flow.mode === "review" ? " · 正在复查" : " · 新回答优先"}`));
  const navigation = node("div", "candidate-flow-navigation");
  const at = pending.findIndex(item => item.candidate.id === flow.activeId);
  for (const [title, index] of [["上一份", at - 1], ["下一份", at + 1]]) {
    const button = node("button", "button secondary", title);
    button.type = "button";
    button.disabled = at < 0 || index < 0 || index >= pending.length;
    button.addEventListener("click", () => chooseFlowCandidate(caseId, pending[index].candidate.id));
    navigation.append(button);
  }
  if (flow.mode === "review") {
    const back = node("button", "text-button", pending.length ? "返回待标注" : "收起复查");
    back.type = "button";
    back.addEventListener("click", () => chooseFlowCandidate(caseId, pending[0]?.candidate.id || null));
    navigation.append(back);
  }
  shell.toolbar.replaceChildren(info, navigation);
  shell.queue.classList.toggle("hidden", pending.length < 2);
  shell.queueSummary.textContent = `待标注队列 · ${pending.length} 份（展开切换）`;
  shell.queue.open = flow.queueOpen;
  shell.queueList.replaceChildren(...pending.map(item => candidateQueueRow(item, caseId, flow.activeId)));
  shell.history.classList.toggle("hidden", !reviewed.length);
  shell.historySummary.textContent = `已评估 ${reviewed.length} 份 · 展开复查`;
  shell.history.open = flow.historyOpen;
  shell.historyList.replaceChildren(...reviewed.map(item => candidateQueueRow(item, caseId, flow.activeId, true)));
  const oldCard = shell.stage.firstElementChild;
  if (current) {
    const signature = JSON.stringify([current.candidate.content, current.candidate.label, current.candidate.note, current.candidate.model, current.candidate.source, textAnalysis]);
    if (oldCard?.dataset.candidateId !== current.candidate.id || oldCard?.dataset.caseId !== caseId || oldCard._candidateSignature !== signature) {
      const card = renderCandidate(current.candidate, current.index, caseId, analysis, textAnalysis);
      card._candidateSignature = signature;
      shell.stage.replaceChildren(card);
    }
    const remove = shell.stage.firstElementChild?.querySelector?.("[data-delete-candidate]");
    if (remove) remove.disabled = caseHasRunningJob(caseId);
  } else if (oldCard?.dataset.candidateId || shell.emptyCaseId !== caseId || shell.emptyCount !== ordered.length) {
    shell.stage.replaceChildren(node("p", ordered.length ? "candidate-flow-complete" : "candidate-empty", ordered.length
      ? "已评估回答已收起，可展开复查或继续生成新回答。"
      : "还没有候选回答。选择模型生成，或手动录入已有回答。"));
    shell.emptyCaseId = caseId;
    shell.emptyCount = ordered.length;
  }
  const visible = (container.id === "analysis-results" && state.view === "capture") || (container.id === "candidates" && state.view === "annotate");
  if (flow.scrollPending && visible && !isEditingCandidate(caseId)) {
    flow.scrollPending = false;
    (shell.stage.firstElementChild || shell.toolbar).scrollIntoView?.({ block: "start", behavior: "auto" });
  }
}

function renderCandidate(candidate, index, caseId = state.activeId, analysis = isAnalysisCase(state.detail), textAnalysis = isTextAnalysisCase(state.detail)) {
  const flow = candidateFlowFor(caseId);
  const card = node("article", `candidate-card label-${candidate.label || "pending"}`);
  card.dataset.candidateId = candidate.id;
  card.dataset.caseId = caseId;
  const header = node("div", "candidate-header");
  header.append(node("span", "candidate-letter", index < 26 ? String.fromCharCode(65 + index) : String(index + 1)));
  const source = node("div", "candidate-source");
  const name = candidate.model || (candidate.source === "manual" ? "手动录入" : candidate.source || "候选回答");
  const title = node("strong", "", name);
  title.title = name;
  source.append(title, node("small", "", `${candidate.source === "manual" ? "手动录入" : "模型采集"} · ${dateLabel(candidate.created_at)}`));
  header.append(source, node("span", `label-badge badge-${candidate.label || "pending"}`, labels[candidate.label] || labels.pending));
  const remove = node("button", "candidate-delete", "删除");
  remove.type = "button";
  remove.dataset.deleteCandidate = candidate.id;
  remove.disabled = caseHasRunningJob(caseId);
  remove.setAttribute("aria-label", `删除回答 ${index + 1}`);
  header.append(remove);
  card.append(header);
  if (analysis && !textAnalysis) {
    const raw = node("details", "analysis-raw-result");
    raw.append(node("summary", "", "模型原始回答"), node("pre", "candidate-content", candidate.content));
    raw.open = flow.rawOpen.get(candidate.id) || false;
    raw.addEventListener("toggle", () => { flow.rawOpen.set(candidate.id, raw.open); });
    card.append(raw);
  } else if (textAnalysis) {
    const answer = node("section", "analysis-text-answer");
    answer.append(node("h4", "", "态势分析正文"), node("pre", "candidate-content", candidate.content));
    card.append(answer);
  } else card.append(node("pre", "candidate-content", candidate.content));
  DPOReview.mountPanel(card, { caseId, candidate, fetchPreview: api, analysis, textAnalysis,
    expanded: flow.previewOpen.has(candidate.id) ? flow.previewOpen.get(candidate.id) : analysis && !textAnalysis,
    onOpenChange: open => flow.previewOpen.set(candidate.id, open) });
  const footer = node("div", "candidate-footer");
  const actions = node("div", "label-actions");
  actions.setAttribute("aria-label", `评价回答 ${index + 1}`);
  for (const key of ["good", "bad", "neutral", "pending"]) {
    const button = node("button", `label-action ${key}${candidate.label === key ? " active" : ""}`);
    button.type = "button";
    button.dataset.label = key;
    button.setAttribute("aria-pressed", candidate.label === key ? "true" : "false");
    if (key === "good" || key === "bad") button.append(icon(key === "good" ? "check" : "close"));
    button.append(document.createTextNode(labels[key]));
    actions.append(button);
  }
  const noteRow = node("div", "candidate-note-row");
  const input = node("textarea");
  input.value = state.notes.has(candidate.id) ? state.notes.get(candidate.id) : (candidate.note || "");
  input.placeholder = "评价依据：态势解读是否准确、方案是否有输入依据、是否依赖固定位置…";
  input.title = input.placeholder;
  input.maxLength = 10000;
  input.setAttribute("aria-label", `回答 ${index + 1} 的标注原因`);
  const save = node("button", "save-note", "保存备注");
  save.type = "button";
  noteRow.append(input, save);
  footer.append(actions, noteRow);
  card.insertBefore(footer, card.children[1] || null);
  if (state.pendingCandidates.has(candidate.id)) $$("button, textarea", card).forEach(control => { control.disabled = true; });
  return card;
}

function setCandidateBusy(id, value) {
  if (value) state.pendingCandidates.add(id);
  else state.pendingCandidates.delete(id);
  $$("[data-candidate-id]").filter(card => card.dataset.candidateId === id).forEach(card => {
    $$("button, textarea", card).forEach(control => {
      control.disabled = value || (control.matches("[data-delete-candidate]") && caseHasRunningJob(card.dataset.caseId));
    });
  });
  if (state.activeId && [$("#chosen-select").value, $("#rejected-select").value].includes(id)) updatePairButton();
}

function pairDraftFor(caseId) {
  if (!state.pairDrafts.has(caseId)) state.pairDrafts.set(caseId, { chosen: "", rejected: "", notes: new Map() });
  return state.pairDrafts.get(caseId);
}

function pairKey(chosen, rejected) {
  return JSON.stringify([chosen, rejected]);
}

function updatePairSelects() {
  const candidates = state.detail?.candidates || [];
  const draft = pairDraftFor(state.activeId);
  for (const [selector, label, placeholder, previous] of [
    ["#chosen-select", "good", "选择一份「好」回答", draft.chosen],
    ["#rejected-select", "bad", "选择一份「差」回答", draft.rejected],
  ]) {
    const select = $(selector);
    select.replaceChildren(new Option(placeholder, ""));
    candidates.forEach((candidate, index) => {
      if (candidate.label === label) select.add(new Option(candidateName(candidate, index), candidate.id));
    });
    if (previous && [...select.options].some(option => option.value === previous)) select.value = previous;
    else select.value = select.options.length === 2 ? select.options[1].value : "";
  }
  updatePairButton();
}

function updatePairButton() {
  if (!state.activeId) return;
  const draft = pairDraftFor(state.activeId);
  draft.chosen = $("#chosen-select").value;
  draft.rejected = $("#rejected-select").value;
  const candidates = state.detail?.candidates || [];
  const good = candidates.find(item => item.id === draft.chosen && item.label === "good");
  const bad = candidates.find(item => item.id === draft.rejected && item.label === "bad");
  const saved = (state.detail?.pairs || []).some(pair => pair.chosen_id === draft.chosen && pair.rejected_id === draft.rejected);
  const note = $("#pair-note");
  const key = pairKey(draft.chosen, draft.rejected);
  const value = draft.notes.get(key) || "";
  if (note.value !== value) note.value = value;
  note.disabled = !good || !bad || saved || state.pendingPairCases.get(state.activeId) === key;
  $("#save-pair").disabled = note.disabled || state.pendingPairCases.has(state.activeId)
    || state.pendingCandidates.has(draft.chosen) || state.pendingCandidates.has(draft.rejected);
  renderPairPreview(candidates, good, bad, saved);
}

function renderPairPreview(candidates, good, bad, saved) {
  const preview = $("#pair-preview");
  const previous = $("details", preview);
  const entries = [good, bad].filter(Boolean).map(item => [item, candidateName(item, candidates.indexOf(item))]);
  const signature = JSON.stringify([state.activeId, saved, entries.map(([item, name]) => [item.id, name, item.note]),
    $("#chosen-select").options.length, $("#rejected-select").options.length]);
  if (preview._comparisonSignature === signature) return;
  preview._comparisonSignature = signature;
  preview.replaceChildren();
  if (!good || !bad) {
    const missing = [];
    if ($("#chosen-select").options.length === 1) missing.push("好");
    if ($("#rejected-select").options.length === 1) missing.push("差");
    const hint = missing.length
      ? `还缺「${missing.join("」和「")}」回答。可以补录或生成新回答，无需勉强配对。`
      : "请各选一份好、差回答，核对正文后再确认。";
    preview.append(node("p", "pair-preview-status", hint));
    return;
  }
  if (saved) preview.append(node("p", "pair-preview-status", "这两份回答已确认配对，请选择其他组合。"));
  const comparison = node("details", "pair-comparison");
  comparison.open = Boolean(previous?.open && previous.dataset.caseId === state.activeId);
  comparison.dataset.caseId = state.activeId;
  const grid = node("div", "pair-comparison-grid");
  for (const [item, name] of entries) {
    const column = node("section", `pair-answer ${item.label}`);
    column.append(node("h4", "", `${item === good ? "优选" : "劣选"} · ${name}`), node("pre", "", item.content));
    if (item.note) column.append(node("p", "pair-answer-note", `已保存的评价依据 · ${item.note}`));
    grid.append(column);
  }
  comparison.append(node("summary", "", "对比两份完整回答与评价依据"), grid);
  preview.append(comparison);
}

function renderPairs() {
  const pairs = state.detail?.pairs || [];
  const candidates = state.detail?.candidates || [];
  const container = $("#saved-pairs");
  container.replaceChildren();
  $("#pair-count").textContent = pairs.length;
  if (!pairs.length) container.append(node("p", "saved-pair-empty", "暂未确认偏好对。标记一份好回答和一份差回答后，即可在上方确认配对。"));
  pairs.forEach(pair => {
    const chosenIndex = candidates.findIndex(item => item.id === pair.chosen_id);
    const rejectedIndex = candidates.findIndex(item => item.id === pair.rejected_id);
    const row = node("div", "saved-pair");
    row.append(icon("check"));
    const info = node("div", "saved-pair-info");
    const title = node("div", "saved-pair-title");
    title.append(node("strong", "", candidateName(candidates[chosenIndex], chosenIndex)), document.createTextNode("  优于  "), node("span", "rejected-name", candidateName(candidates[rejectedIndex], rejectedIndex)));
    info.append(title);
    if (pair.note) info.append(node("div", "saved-pair-note", pair.note));
    row.append(info);
    const remove = node("button", "remove-pair", "撤销配对");
    remove.type = "button";
    remove.dataset.pairId = pair.id;
    row.append(remove);
    container.append(row);
  });
}

function renderProviderSelect() {
  const select = $("#generate-provider");
  const previous = select.value;
  select.replaceChildren();
  if (!state.providers.length) select.add(new Option("请先在「模型配置」中添加接口", ""));
  else state.providers.forEach(provider => select.add(new Option(`${provider.name} · ${provider.model}`, provider.id)));
  if (state.providers.some(provider => provider.id === previous)) select.value = previous;
  const initialSelect = $("#initial-provider");
  const previousInitial = initialSelect.value;
  initialSelect.replaceChildren();
  if (!state.providers.length) initialSelect.add(new Option("请先在「模型配置」中添加接口", ""));
  else state.providers.forEach(provider => initialSelect.add(new Option(`${provider.name} · ${provider.model}`, provider.id)));
  if (state.providers.some(provider => provider.id === previousInitial)) initialSelect.value = previousInitial;
  else {
    const aliyun = state.providers.find(provider => /aliyun|dashscope|阿里|通义/i.test(`${provider.name} ${provider.base_url}`));
    if (aliyun) initialSelect.value = aliyun.id;
  }
  const analysisSelect = $("#analysis-provider");
  analysisSelect.replaceChildren(...[...initialSelect.options].map(option => new Option(option.text, option.value)));
  analysisSelect.value = initialSelect.value;
  updateCaptureActionButtons();
  renderGenerationStatus();
}

function renderGenerationStatus() {
  renderAnalysisStatus();
  const banner = $("#generation-status");
  const jobs = [...state.jobs.values()].filter(job => job.case_id === state.activeId);
  const running = jobs.some(job => ["queued", "running"].includes(job.status));
  $("#generate").disabled = !state.providers.length || !state.activeId || running;
  if (state.detail) $("#delete-case").disabled = running;
  if (!jobs.length) { banner.classList.add("hidden"); return; }
  const job = jobs[jobs.length - 1];
  banner.classList.remove("hidden");
  const errors = job.errors || [];
  banner.classList.toggle("failed", job.status === "failed" || errors.length > 0);
  const progress = `${job.completed || 0} / ${job.total || 0}`;
  if (["queued", "running"].includes(job.status)) banner.textContent = `正在采集候选回答（已保存 ${progress}）… 你可以继续浏览和标注其他样本。`;
  else {
    const messages = errors.map(item => typeof item === "string" ? item : (item.message || item.error || "请求失败"));
    banner.textContent = `采集${job.status === "failed" ? "结束，存在失败请求" : "完成"}，已保存 ${progress} 份回答。${job.error ? `\n${job.error}` : ""}${messages.length ? `\n${messages.join("\n")}` : ""}`;
  }
}

async function pollJob(id) {
  let failureCount = 0;
  let lastCompleted = 0;
  while (true) {
    await new Promise(resolve => setTimeout(resolve, 1300));
    let job;
    try {
      job = await api(`/api/jobs/${encodeURIComponent(id)}`);
      failureCount = 0;
    } catch (error) {
      failureCount += 1;
      if (failureCount < 4) continue;
      const previous = state.jobs.get(id);
      state.jobs.set(id, { ...previous, status: "failed", error: "状态查询中断。已生成的回答仍保存在本地；刷新页面后查看结果。" });
      renderGenerationStatus();
      toast(error.message, "error");
      return;
    }
    state.jobs.set(id, job);
    renderGenerationStatus();
    const finished = !["queued", "running"].includes(job.status);
    if (job.completed !== lastCompleted || finished) {
      lastCompleted = job.completed;
      try { await refreshCase(job.case_id); } catch (error) { toast(error.message, "error"); }
    }
    if (finished) {
      const flow = candidateFlowFor(job.case_id);
      if (flow.awaitNew?.jobId === id && !flow.awaitNew.foundId) flow.awaitNew = null;
      const successful = job.status === "completed" && !(job.errors || []).length;
      toast(`模型采集结束，已保存 ${job.completed || 0} 份回答。`, successful ? "success" : "error");
      return;
    }
  }
}

function resetProviderForm(provider = null) {
  const form = $("#provider-form");
  form.reset();
  for (const key of ["id", "name", "base_url", "model", "api_key_env", "temperature", "max_tokens", "timeout"]) {
    if (provider && provider[key] !== undefined) form.elements[key].value = provider[key];
  }
  if (!provider) {
    form.elements.id.value = "";
    form.elements.api_key_env.value = "DPO_API_KEY";
  }
  form.elements.api_key.value = "";
  form.elements.enable_thinking.value = provider?.enable_thinking == null ? "" : String(provider.enable_thinking);
  $(".form-error", form).textContent = "";
  $("#provider-key-status").textContent = provider ? (provider.key_configured ? "密钥已配置" : "未配置密钥；无需鉴权的本地接口可留空") : "";
  renderProviderList();
}

function renderProviderList() {
  const container = $("#provider-list");
  container.replaceChildren();
  if (!state.providers.length) container.append(node("p", "provider-empty", "还没有模型接口。保存后即可在样本中采集回答。"));
  state.providers.forEach(provider => {
    const item = node("div", `provider-item${$("#provider-form").elements.id.value === provider.id ? " active" : ""}`);
    const select = node("button");
    select.type = "button";
    select.dataset.providerId = provider.id;
    select.append(node("strong", "", provider.name), node("small", "", provider.model));
    const remove = node("button", "provider-delete");
    remove.type = "button";
    remove.dataset.removeProviderId = provider.id;
    remove.setAttribute("aria-label", `删除接口 ${provider.name}`);
    remove.title = "删除接口配置";
    remove.append(icon("close"));
    item.append(select, remove);
    container.append(item);
  });
}

function openNewCase(copy = false) {
  const form = $("#case-form");
  form.reset();
  if (copy && state.detail) {
    const item = state.detail.case;
    form.elements.title.value = `${item.title.slice(0, 156)}（副本）`;
    form.elements.prompt.value = item.prompt;
    form.elements.system_prompt.value = item.system_prompt || "";
    form.elements.tags.value = (item.tags || []).join(", ");
  }
  showDialog("#case-dialog");
}

function parseImport(text) {
  text = text.replace(/^\uFEFF/, "");
  if (!text.trim()) throw new Error("请选择文件或粘贴 JSON / JSONL 内容。");
  let parsed;
  try { parsed = JSON.parse(text); }
  catch (_) {
    parsed = text.split(/\r?\n/).flatMap((line, index) => {
      if (!line.trim()) return [];
      try { return [JSON.parse(line)]; }
      catch (_) { throw new Error(`第 ${index + 1} 行不是有效的 JSON。JSONL 的每行需要是一个完整样本。`); }
    });
  }
  const items = Array.isArray(parsed) ? parsed : (parsed && Array.isArray(parsed.items) ? parsed.items : [parsed]);
  if (!items.length) throw new Error("文件中没有样本。");
  if (items.length > 500) throw new Error("一次最多导入 500 个样本，请分批导入。");
  items.forEach((item, index) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) throw new Error(`第 ${index + 1} 个样本必须是 JSON 对象。`);
    if ("chosen" in item || "rejected" in item) return; // The server validates the full preference schema.
    if (typeof item.prompt !== "string" || !item.prompt.trim()) throw new Error(`第 ${index + 1} 个样本缺少非空的 prompt 文本。`);
  });
  return items;
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = node("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

async function updateExportPreview() {
  const version = ++state.exportPreviewVersion;
  const ratio = $("#export-ratio").value;
  const preview = $("#export-preview");
  state.exportPreview = null;
  preview.textContent = "正在统计…";
  $("#export-error").textContent = "";
  updateExportButtons();
  try {
    const data = await api(`/api/export/preview?eval_ratio=${encodeURIComponent(ratio)}`);
    if (version !== state.exportPreviewVersion || ratio !== $("#export-ratio").value) return;
    state.exportPreview = data;
    preview.replaceChildren();
    for (const [label, value] of [["已确认偏好对", data.pairs], ["训练集", data.train_pairs], ["验证集", data.eval_pairs], ["独立分组", data.groups], ["尚未配对的样本", data.excluded_cases]]) {
      const item = node("div");
      item.append(node("strong", "", String(value ?? 0)), node("small", "", label));
      preview.append(item);
    }
    if (!data.pairs) {
      preview.append(node("p", "export-preview-note", "还没有可导出的偏好对。请在“待配对”中核对两份回答并确认。"));
    } else if (!data.revision) {
      preview.append(node("p", "export-preview-note", "请重启桌面 DPO 服务以启用新版分组检查和训练包下载。"));
    } else {
      const percent = (100 * data.eval_pairs / data.pairs).toFixed(1);
      let summary = `训练 ${data.train_groups} 组 · 验证 ${data.eval_groups} 组 · 实际验证占比 ${percent}%`;
      if (data.merged_groups) summary += ` · 相同输入合并了 ${data.merged_groups} 个重复分组`;
      preview.append(node("p", "export-summary", summary));
      if (Number(ratio) > 0 && !data.eval_pairs) {
        preview.append(node("p", "export-preview-note", "只有一个独立分组，本次仅导出训练集。请补充其他独立分组后再做验证。"));
      }
      if (data.cyclic_case_ids?.length) {
        const review = node("div", "export-review");
        review.append(node("p", "export-preview-note", "同一输入存在循环偏好，例如 A 优于 B、B 优于 C、C 又优于 A。以下样本仍包含在导出中，建议先复核。"));
        const titles = new Map(state.cases.map(item => [item.id, item.title]));
        for (const id of data.cyclic_case_ids) {
          const button = node("button", "text-button", `复核 · ${titles.get(id) || id} · ${id.slice(0, 6)}`);
          button.type = "button";
          button.addEventListener("click", () => busy(button, async () => {
            await selectCase(id);
            $("#export-dialog").close();
            $(".saved-pairs-section").scrollIntoView({ block: "center" });
          }, $("#export-error")));
          review.append(button);
        }
        preview.append(review);
      }
    }
    updateExportButtons();
  } catch (error) {
    if (version !== state.exportPreviewVersion || ratio !== $("#export-ratio").value) return;
    preview.textContent = "统计暂不可用，请重新选择比例或重新打开导出窗口。";
    $("#export-error").textContent = error.message;
  }
}

function updateExportButtons() {
  $("#export-ratio").disabled = false;
  const format = $("#export-format").value;
  $("#export-footnote").textContent = format === "audit"
    ? "审计文件含已保存的备注与来源，仅供追溯，请勿用作训练文件。"
    : `训练包包含分集文件、校验清单${format === "llamafactory" ? "和 dataset_info.json" : ""}。完整备份请在服务关闭后复制本地数据目录。`;
  $$("[data-export]").forEach(button => {
    const split = button.dataset.export;
    if (split === "bundle") button.hidden = format === "audit";
    const count = split === "train" ? state.exportPreview?.train_pairs : split === "eval" ? state.exportPreview?.eval_pairs : state.exportPreview?.pairs;
    button.disabled = !count || !state.exportPreview?.revision || button.hidden || button.hasAttribute("aria-busy");
  });
}

async function downloadExport(split) {
  const format = $("#export-format").value;
  const ratio = $("#export-ratio").value;
  const revision = state.exportPreview?.revision;
  if (!revision) throw new Error("请先刷新导出预览。");
  const response = await fetch(`/api/export?format=${format}&split=${split}&eval_ratio=${encodeURIComponent(ratio)}&revision=${encodeURIComponent(revision)}`, { cache: "no-store" });
  if (!response.ok) {
    let data = {};
    try { data = await response.json(); } catch (_) { /* Show HTTP fallback. */ }
    if (response.status === 400 && state.exportPreview?.revision === revision) await updateExportPreview();
    throw new Error(errorMessage(data, `导出失败（HTTP ${response.status}）。`));
  }
  const disposition = response.headers.get("Content-Disposition") || "";
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  const filename = match?.[1] || (split === "bundle" ? `dpo_${format}.zip` : `dpo_${format}_${split}.${format === "llamafactory" ? "json" : "jsonl"}`);
  saveBlob(await response.blob(), filename);
  toast("数据已准备好下载。");
}

function setView(view) {
  state.view = view;
  const capture = view === "capture";
  $("#capture-workspace").classList.toggle("hidden", !capture);
  $("#workspace").classList.toggle("hidden", capture || !state.detail);
  $("#empty-workspace").classList.toggle("hidden", capture || Boolean(state.detail));
  $("#view-breadcrumb").textContent = capture ? "态势采集" : "偏好标注";
  for (const [selector, active] of [["#tab-capture", capture], ["#tab-annotate", !capture]]) {
    $(selector).classList.toggle("active", active);
    $(selector).setAttribute("aria-pressed", active ? "true" : "false");
  }
}

function timeText(value, local = false) {
  if (value === null || value === undefined || value === "") return "未提供";
  if (!local) return String(value);
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", { hour12: false });
}

function elapsedText(value) {
  if (value === null || value === undefined || value === "" || !Number.isFinite(Number(value))) return "未知（缺少开始时间）";
  let seconds = Math.floor(Number(value));
  if (seconds < 0) return "时间早于想定开始";
  const days = Math.floor(seconds / 86400);
  seconds %= 86400;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return `${days ? `${days} 天 ` : ""}${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

function contextCell(label, value, className = "") {
  const cell = node("div", `context-cell ${className}`);
  cell.append(node("small", "", label), node("strong", "", value));
  return cell;
}

function renderCaseContext(context) {
  const container = $("#case-context");
  container.classList.toggle("hidden", !context);
  container.replaceChildren();
  if (!context) return;
  container.append(
    contextCell("想定名称", context.scenario_name || "未命名想定"),
    contextCell("想定时间 · 已冻结", timeText(context.scenario_time)),
    contextCell("阶段 / 模板版本", `${context.phase_name || "自定义阶段"} · v${context.template_version ?? "—"}`),
    contextCell("想定已经过", elapsedText(context.elapsed_seconds)),
    contextCell("本机采集时间", timeText(context.received_at, true)),
    contextCell("时间来源", context.time_source || "未提供"),
    contextCell("想定 / 变体分组", context.generalization_group || "按想定信息自动分组"),
  );
}

function renderCaptureControls() {
  const snapshotSelect = $("#snapshot-select");
  const previousSnapshot = snapshotSelect.value || state.snapshotRequestedId || state.snapshot?.id;
  snapshotSelect.replaceChildren(new Option(state.snapshots.length ? "请选择一个已保存时间快照" : "尚无态势快照", ""));
  for (const snapshot of state.snapshots) snapshotSelect.add(new Option(`${snapshot.scenario_time || "时间未知"} · ${snapshot.scenario_name || "未命名想定"}`, snapshot.id));
  if (state.snapshots.some(snapshot => snapshot.id === previousSnapshot)) snapshotSelect.value = previousSnapshot;
  $("#snapshot-count").textContent = state.snapshots.length;
  $("#middleware-endpoint").textContent = state.middleware?.ws_url
    ? `${state.middleware.ws_url} · ${$("#auto-monitor").checked ? "自动监测中" : "已暂停自动跟随"}`
    : "请先设置中间件连接，或离线导入态势 JSON";
  const templateSelect = $("#phase-template");
  const previousTemplate = templateSelect.value;
  templateSelect.replaceChildren(new Option("请选择阶段模板", ""));
  for (const template of state.templates) templateSelect.add(new Option(`${template.name} · v${template.version}`, template.id));
  if (state.templates.some(template => template.id === previousTemplate)) templateSelect.value = previousTemplate;
  else if (state.templates.length) {
    templateSelect.value = state.templates.find(item => item.id === "situation_analysis_initial")?.id || state.templates[0].id;
    applyPhaseTemplate();
  }
  updatePhaseVersion();
  updateSnapshotCreateButton();
  updateCaptureActionButtons();
}

function updatePhaseVersion() {
  const template = state.templates.find(item => item.id === $("#phase-template").value);
  $("#phase-version").textContent = template ? `模板 v${template.version} · 可调整本次输入，或点击“载入模板”恢复。` : "请先在“管理阶段模板”中添加模板。";
  $("#apply-template").disabled = !template;
}

function applyPhaseTemplate() {
  const template = state.templates.find(item => item.id === $("#phase-template").value);
  if (template) {
    const form = $("#snapshot-case-form");
    form.elements.system_prompt.value = template.system_prompt || "";
    form.elements.generic_instruction.value = template.instruction || "";
  }
  updatePhaseVersion();
  updateSnapshotCreateButton();
  updateCaptureActionButtons();
}

function updateCaptureActionButtons() {
  const pending = state.capturing || state.initialAnalyzing || state.importingDemo;
  $("#capture-now").disabled = pending;
  $("#save-live-snapshot").disabled = pending || !state.live;
  $("#import-demo-trace").disabled = pending;
  const configured = Boolean(state.providers.length && $("#initial-provider").value);
  const prompted = Boolean($("#snapshot-case-form").elements.instruction.value.trim());
  $("#initial-analyze").disabled = pending || !configured || !prompted;
  $("#initial-analysis-hint").textContent = !configured ? "尚未配置分析模型，请先在右上角“模型配置”中添加阿里云接口。" : !prompted ? "态势分析提示词不能为空。" : $("#initial-only").checked
    ? "一键分析先校验未推演初始态势，再创建独立态势分析样本；校验失败不会请求模型。"
    : "一键分析会采集当前阶段态势并冻结为新快照，再请求模型。";
  updateSnapshotCreateButton();
}

function snapshotCaseBody(form, snapshotId) {
  const body = Object.fromEntries(new FormData(form));
  body.instruction = body.generic_instruction || "";
  delete body.generic_instruction;
  body.snapshot_id = snapshotId;
  body.template_id = $("#phase-template").value;
  body.tags = body.tags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean);
  if (!body.title.trim()) delete body.title;
  return body;
}

function analysisCaseBody(form) {
  const body = {
    instruction: form.elements.instruction.value,
  };
  const title = form.elements.title.value.trim();
  const tags = form.elements.tags.value.split(/[,，]/).map(tag => tag.trim()).filter(Boolean);
  if (title) body.title = title;
  if (tags.length) body.tags = tags;
  return body;
}

function updateSnapshotCreateButton() {
  const disabled = state.creatingSnapshotCase || state.initialAnalyzing || state.capturing || state.importingDemo ||
    !state.snapshot || state.snapshotRequestedId !== state.snapshot.id;
  $("#create-from-snapshot").disabled = disabled || !$("#phase-template").value;
  $("#create-analysis-case").disabled = disabled;
  $("#analyze-snapshot").disabled = disabled || !$("#analysis-provider").value;
}

function isAnalysisCase(detail) {
  return Boolean(detail?.case?.tags?.includes("角色:situation_analysis"));
}

function isTextAnalysisCase(detail) {
  return isAnalysisCase(detail) && (detail.context?.analysis_output_format === "text" ||
    detail.case.tags?.includes("输出格式:纯文本"));
}

function renderAnalysisResults() {
  const detail = state.analysisDetail;
  $("#analysis-results-panel").classList.toggle("hidden", !detail);
  if (!detail) return;
  $("#analysis-delete-case").disabled = caseHasRunningJob(detail.case.id);
  $("#analysis-result-context").textContent = `${detail.case.title} · 想定时间 ${timeText(detail.context?.scenario_time)} · ${(detail.candidates || []).length} 份回答`;
  $("#analysis-frozen-instruction").textContent = detail.context?.instruction || "本组提示词暂无记录";
  $("#analysis-use-frozen-prompt").disabled = !detail.context?.instruction;
  renderCandidateFlow($("#analysis-results"), detail, true);
  $("#analysis-generation-settings").open = candidateFlowFor(detail.case.id).settingsOpen;
  renderAnalysisStatus();
}

function renderAnalysisStatus() {
  const banner = $("#analysis-status");
  const jobs = [...state.jobs.values()].filter(job => job.case_id === state.analysisCaseId);
  const job = jobs[jobs.length - 1];
  if (state.analysisDetail) $("#analysis-delete-case").disabled = caseHasRunningJob(state.analysisDetail.case.id);
  banner.classList.toggle("hidden", !job);
  if (!job) return;
  const running = ["queued", "running"].includes(job.status);
  const errors = (job.errors || []).map(error => typeof error === "string" ? error : error.message || error.error || "请求失败");
  banner.classList.toggle("failed", job.status === "failed" || errors.length > 0);
  banner.textContent = `${running ? "正在生成态势分析" : "态势分析采集结束"}：已保存 ${job.completed || 0} / ${job.total || 0} 份。${job.error ? `\n${job.error}` : ""}${errors.length ? `\n${errors.join("\n")}` : ""}`;
}

async function refreshAnalysisCase(id) {
  const version = ++state.analysisVersion;
  const detail = await api(`/api/cases/${encodeURIComponent(id)}`);
  if (version !== state.analysisVersion || id !== state.analysisCaseId) return;
  state.analysisDetail = detail;
  renderAnalysisResults();
}

function renderSnapshot() {
  const snapshot = state.snapshot;
  $("#snapshot-detail").classList.toggle("hidden", !snapshot);
  $("#snapshot-empty").classList.toggle("hidden", Boolean(snapshot));
  updateSnapshotCreateButton();
  if (!snapshot) return;
  const meta = $("#snapshot-meta");
  meta.replaceChildren(
    contextCell("想定名称", snapshot.scenario_name || "未命名想定", "wide"),
    contextCell("想定时间 · 游戏时间", timeText(snapshot.scenario_time), "wide time-main"),
    contextCell("想定已经过", elapsedText(snapshot.elapsed_seconds)),
    contextCell("想定开始时间", timeText(snapshot.start_time)),
    contextCell("本机采集时间", timeText(snapshot.received_at, true), "wide"),
    contextCell("时间来源", snapshot.time_source || "未提供"),
    contextCell("态势来源", snapshot.source === "manual" ? "离线导入" : snapshot.source === "middleware.initial" ? "中间件 · 未推演初始态势（已校验）" : (snapshot.source || "中间件")),
  );
  if (snapshot.time_before || snapshot.time_after) meta.append(contextCell("读取前 / 后的想定时间", `${timeText(snapshot.time_before)} → ${timeText(snapshot.time_after)}`, "wide"));
  if (snapshot.scenario_id) meta.append(contextCell("想定 ID", snapshot.scenario_id, "wide"));
  meta.append(contextCell("想定 / 变体分组", snapshot.generalization_group || "按想定信息自动分组", "wide"));
  const json = JSON.stringify(snapshot.situation, null, 2);
  $("#snapshot-json").textContent = json;
  $("#snapshot-json-size").textContent = `${json.length.toLocaleString("zh-CN")} 字符`;
}

function renderLive() {
  const live = state.live?.live;
  $("#live-detail").classList.toggle("hidden", !live);
  $("#live-empty").classList.toggle("hidden", Boolean(live));
  $("#live-badge").textContent = live ? (state.live.initial_ready ? "未推演初始态势" : "当前阶段预览") : "等待数据";
  if (live) {
    const visibleSide = live.situation?.side?.[0] || {};
    $("#live-meta").replaceChildren(
      contextCell("当前想定", live.scenario_name || "未命名想定"),
      contextCell("当前游戏时间", timeText(live.scenario_time), "time-main"),
      contextCell("己方单元", String(visibleSide.activeUnits?.length ?? 0)),
      contextCell("已探测目标", String(visibleSide.contacts?.length ?? 0)),
    );
    const json = JSON.stringify(live.situation, null, 2);
    $("#live-json").textContent = json;
    $("#live-json-size").textContent = `${json.length.toLocaleString("zh-CN")} 字符`;
  }
  updateCaptureActionButtons();
}

function clearAnalysisForSnapshot(snapshotId) {
  if (!state.analysisDetail || state.analysisDetail.context?.snapshot_id === snapshotId) return;
  ++state.analysisVersion;
  state.analysisCaseId = null;
  state.analysisDetail = null;
  renderAnalysisResults();
}

function acceptSnapshot(snapshot) {
  ++state.snapshotVersion;
  state.snapshotRequestedId = snapshot.id;
  state.snapshot = snapshot;
  clearAnalysisForSnapshot(snapshot.id);
  if (!state.snapshots.some(item => item.id === snapshot.id)) state.snapshots.unshift(snapshot);
  renderCaptureControls();
  $("#snapshot-select").value = snapshot.id;
  $("#snapshot-loading").classList.add("hidden");
  renderSnapshot();
}

async function selectSnapshot(id) {
  const version = ++state.snapshotVersion;
  state.snapshotRequestedId = id;
  state.snapshot = null;
  clearAnalysisForSnapshot(id);
  renderSnapshot();
  if (!id) { $("#snapshot-loading").classList.add("hidden"); return; }
  $("#snapshot-loading").classList.remove("hidden");
  try {
    const data = await api(`/api/snapshots/${encodeURIComponent(id)}`);
    if (version !== state.snapshotVersion || $("#snapshot-select").value !== id) return;
    state.snapshot = data.snapshot;
    renderSnapshot();
  } catch (error) {
    if (version === state.snapshotVersion) toast(error.message, "error");
  } finally {
    if (version === state.snapshotVersion) $("#snapshot-loading").classList.add("hidden");
  }
}

function monitorStatus(message, failed = false) {
  const target = $("#monitor-status");
  target.textContent = message;
  target.classList.toggle("failed", failed);
}

async function monitorInitialSituation() {
  if (!$("#auto-monitor").checked || state.monitoring || state.capturing ||
      state.initialAnalyzing || state.importingDemo) return;
  const monitorVersion = state.monitorVersion;
  const snapshotVersion = state.snapshotVersion;
  state.monitoring = true;
  monitorStatus("正在读取墨子当前态势…");
  try {
    const data = await api("/api/middleware/live");
    if (monitorVersion !== state.monitorVersion || !$("#auto-monitor").checked) return;
    state.live = data;
    renderLive();
    const live = data.live;
    if (data.initial_ready && !state.capturing && !state.initialAnalyzing) {
      let captured;
      try {
        captured = await api("/api/middleware/capture", {
          method: "POST", body: { initial_only: true },
        });
      } catch (error) {
        monitorStatus(`当前墨子：${live.scenario_name || "未命名想定"} · ${timeText(live.scenario_time)}；初始快照暂未保存：${error.message}`);
        return;
      }
      if (monitorVersion !== state.monitorVersion || !$("#auto-monitor").checked) return;
      const snapshot = captured.snapshot;
      if (snapshot.id !== state.snapshot?.id && snapshotVersion === state.snapshotVersion) {
        await refreshBootstrap();
        if (monitorVersion !== state.monitorVersion || snapshotVersion !== state.snapshotVersion) return;
        acceptSnapshot(snapshot);
        toast(`已自动采集当前初始态势：${snapshot.scenario_name || "未命名想定"}。`);
      }
    }
    monitorStatus(`当前墨子：${live.scenario_name || "未命名想定"} · ${timeText(live.scenario_time)}；${data.initial_ready ? "初始态势已同步" : "推演态势实时预览中，可保存当前阶段快照"}。`);
  } catch (error) {
    if (monitorVersion !== state.monitorVersion || !$("#auto-monitor").checked) return;
    state.live = null;
    renderLive();
    monitorStatus(`实时态势暂不可用：${error.message}`, true);
  } finally {
    state.monitoring = false;
  }
}

function queueNextMonitor() {
  clearTimeout(monitorTimer);
  if (!$("#auto-monitor").checked) return;
  monitorTimer = setTimeout(async () => {
    await monitorInitialSituation();
    queueNextMonitor();
  }, MONITOR_INTERVAL_MS);
}

function setMonitoring(enabled) {
  ++state.monitorVersion;
  $("#auto-monitor").checked = enabled;
  clearTimeout(monitorTimer);
  renderCaptureControls();
  if (enabled) {
    monitorStatus("正在连接中间件，读取当前想定…");
    monitorInitialSituation().finally(queueNextMonitor);
  } else {
    state.live = null;
    renderLive();
    monitorStatus("实时读取已暂停；勾选后重新查看墨子当前态势。");
  }
}

function renderTemplateList() {
  const container = $("#template-list");
  container.replaceChildren();
  for (const template of state.templates) {
    const button = node("button", `template-list-item${$("#template-form").elements.id.value === template.id ? " active" : ""}`);
    button.type = "button";
    button.dataset.templateId = template.id;
    button.append(node("strong", "", template.name), node("small", "", `版本 ${template.version}`));
    container.append(button);
  }
  if (!state.templates.length) container.append(node("p", "provider-empty", "还没有阶段模板，请先创建。"));
}

function resetTemplateForm(template = null) {
  const form = $("#template-form");
  form.reset();
  form.elements.id.value = template?.id || "";
  for (const key of ["name", "system_prompt", "instruction"]) form.elements[key].value = template?.[key] || "";
  $("#template-edit-version").textContent = template ? `当前版本 v${template.version} · 保存修改后产生新版本` : "新模板从版本 1 开始";
  $(".form-error", form).textContent = "";
  renderTemplateList();
}

function autoFillSnapshotFields() {
  const form = $("#snapshot-import-form");
  let parsed;
  try { parsed = JSON.parse(form.elements.situation.value); } catch (_) { return; }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return;
  const scenario = parsed.scenario && typeof parsed.scenario === "object" ? parsed.scenario : {};
  const inferred = {
    scenario_name: parsed.scenario_name ?? scenario.name ?? parsed.ScenarioName,
    scenario_id: parsed.scenario_id ?? scenario.guid ?? scenario.id ?? parsed.ScenarioGuid ?? parsed.ScenarioID,
    scenario_time: scenario.current_time ?? scenario.scenario_time ?? parsed.CurrentTime ?? parsed.scenario_time ?? scenario.start_time,
    start_time: scenario.initial_time ?? parsed.StartTime ?? parsed.ScenarioStartTime ?? parsed.InitialTime ?? parsed.start_time,
  };
  for (const key of ["scenario_name", "scenario_id", "scenario_time", "start_time"]) {
    const value = inferred[key];
    if (!form.elements[key].value && (typeof value === "string" || typeof value === "number")) form.elements[key].value = String(value);
  }
}

function bindCaptureEvents() {
  $("#auto-monitor").addEventListener("change", event => setMonitoring(event.currentTarget.checked));
  $("#open-capture").addEventListener("click", () => setView("capture"));
  $("#tab-capture").addEventListener("click", () => setView("capture"));
  $("#tab-annotate").addEventListener("click", () => setView("annotate"));
  $("#open-middleware").addEventListener("click", () => {
    const form = $("#middleware-form");
    form.reset();
    for (const key of ["ws_url", "api_base", "timeout"]) if (state.middleware?.[key] !== undefined) form.elements[key].value = state.middleware[key];
    showDialog("#middleware-dialog");
  });
  $("#middleware-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      const body = Object.fromEntries(new FormData(form));
      body.timeout = Number(body.timeout);
      const data = await api("/api/middleware/config", { method: "POST", body });
      state.middleware = data.middleware;
      renderCaptureControls();
      $("#middleware-dialog").close();
      toast("中间件连接已保存，可以采集态势。");
    }, $(".form-error", form));
  });
  $("#capture-now").addEventListener("click", event => busy(event.currentTarget, async () => {
    state.capturing = true;
    updateCaptureActionButtons();
    const version = state.snapshotVersion;
    const initialOnly = $("#initial-only").checked;
    const generalizationGroup = $("#generalization-group").value.trim();
    const captureBody = { initial_only: initialOnly };
    if (generalizationGroup) captureBody.generalization_group = generalizationGroup;
    const status = $("#capture-status");
    status.classList.remove("hidden", "failed");
    status.textContent = initialOnly ? "正在校验想定已加载、暂停且尚未开始推演，再保存初始态势…" : "正在读取当前态势与想定时间，请稍候…";
    try {
      const data = await api("/api/middleware/capture", { method: "POST", body: captureBody });
      await refreshBootstrap();
      if (version === state.snapshotVersion) acceptSnapshot(data.snapshot);
      status.textContent = `态势快照已保存：${data.snapshot.scenario_name || "未命名想定"} · 想定时间 ${timeText(data.snapshot.scenario_time)}。可选择阶段提示词创建标注样本。`;
      toast("当前态势已保存为快照。");
    } catch (error) {
      status.classList.add("failed");
      status.textContent = error.message;
      throw error;
    } finally { state.capturing = false; }
  }).finally(updateCaptureActionButtons));
  $("#save-live-snapshot").addEventListener("click", event => busy(event.currentTarget, async () => {
    state.capturing = true;
    updateCaptureActionButtons();
    const version = state.snapshotVersion;
    const status = $("#capture-status");
    status.classList.remove("hidden", "failed");
    status.textContent = "正在重新读取并保存此刻的游戏态势…";
    try {
      const data = await api("/api/middleware/capture", { method: "POST", body: { initial_only: false } });
      await refreshBootstrap();
      if (version === state.snapshotVersion) acceptSnapshot(data.snapshot);
      status.textContent = `当前阶段快照已保存：${data.snapshot.scenario_name} · ${timeText(data.snapshot.scenario_time)}。右侧可按此快照生成分析样本。`;
      toast("当前阶段态势已保存为快照。");
    } catch (error) {
      status.classList.add("failed");
      status.textContent = error.message;
      throw error;
    } finally { state.capturing = false; }
  }).finally(updateCaptureActionButtons));
  $("#import-demo-trace").addEventListener("click", event => busy(event.currentTarget, async () => {
    state.importingDemo = true;
    updateCaptureActionButtons();
    const knownIds = new Set(state.cases.map(item => item.id));
    const status = $("#capture-status");
    status.classList.remove("hidden", "failed");
    status.textContent = "正在读取演示模型记录并筛选蓝方可见态势…";
    try {
      const data = await api("/api/import/demo-trace", { method: "POST", body: {} });
      await refreshBootstrap();
      const imported = Number(data.imported) || 0;
      const skipped = data.skipped && typeof data.skipped === "object" ? data.skipped : {};
      const privileged = Number(skipped.privileged_context) || 0;
      const otherSkipped = Object.entries(skipped).reduce((sum, [reason, count]) =>
        reason === "privileged_context" ? sum : sum + (Number(count) || 0), 0);
      const summary = `导入 ${imported} 条，跳过特权态势 ${privileged} 条${otherSkipped ? `，其他跳过 ${otherSkipped} 条` : ""}${data.truncated ? "，日志读取窗口已截断" : ""}。`;
      status.textContent = summary;
      const latest = data.latest_case_id || data.case_ids?.at(-1) ||
        state.cases.find(item => !knownIds.has(item.id))?.id || state.cases[0]?.id;
      if (imported && latest) await selectCase(latest);
      toast(summary);
    } catch (error) {
      status.classList.add("failed");
      status.textContent = error.message;
      throw error;
    } finally { state.importingDemo = false; }
  }).finally(updateCaptureActionButtons));
  $("#initial-only").addEventListener("change", event => {
    const button = $("#capture-now");
    button.replaceChildren(icon("plus"), document.createTextNode(event.target.checked ? "采集未推演初始态势" : "采集当前阶段态势"));
    $("#initial-analyze").replaceChildren(icon("spark"), document.createTextNode(event.target.checked ? "一键采集初始态势并分析" : "一键采集当前态势并分析"));
    updateCaptureActionButtons();
  });
  $("#initial-provider").addEventListener("change", event => { $("#analysis-provider").value = event.target.value; updateCaptureActionButtons(); });
  $("#snapshot-case-form").elements.instruction.addEventListener("input", () => { updateCaptureActionButtons(); updateSnapshotCreateButton(); });
  $("#initial-analyze").addEventListener("click", event => {
    const form = $("#snapshot-case-form");
    if (!form.reportValidity() || state.initialAnalyzing || state.capturing) return;
    const caseBody = analysisCaseBody(form);
    const providerId = $("#initial-provider").value;
    const count = Number($("#initial-count").value);
    const generalizationGroup = $("#generalization-group").value.trim();
    const initialOnly = $("#initial-only").checked;
    const captureBody = { initial_only: initialOnly };
    if (generalizationGroup) captureBody.generalization_group = generalizationGroup;
    busy(event.currentTarget, async () => {
      state.initialAnalyzing = true;
      updateCaptureActionButtons();
      const status = $("#capture-status");
      status.classList.remove("hidden", "failed");
      status.textContent = initialOnly ? "第 1 / 3 步：校验并采集未开始推演的初始态势…" : "第 1 / 3 步：采集当前阶段态势…";
      let caseId = null;
      let savedSnapshotId = null;
      try {
        const captured = await api("/api/middleware/capture", { method: "POST", body: captureBody });
        acceptSnapshot(captured.snapshot);
        savedSnapshotId = captured.snapshot.id;
        status.textContent = initialOnly ? "第 2 / 3 步：初始态势已校验，正在创建独立态势分析样本…" : "第 2 / 3 步：当前态势已保存，正在创建独立态势分析样本…";
        const detail = await api(`/api/snapshots/${encodeURIComponent(savedSnapshotId)}/analysis-case`, { method: "POST", body: caseBody });
        caseId = detail.case.id;
        state.analysisCaseId = caseId;
        state.analysisDetail = detail;
        renderAnalysisResults();
        status.textContent = "第 3 / 3 步：标注样本已保存，正在提交模型分析任务…";
        const job = await api(`/api/cases/${encodeURIComponent(caseId)}/generate`, { method: "POST", body: { provider_id: providerId, count } });
        expectNewCandidates(caseId, detail.candidates, job.job_id);
        state.jobs.set(job.job_id, { id: job.job_id, case_id: caseId, status: "queued", completed: 0, total: count });
        pollJob(job.job_id);
        await refreshBootstrap();
        await refreshAnalysisCase(caseId);
        status.textContent = "态势已采集，独立态势分析已开始；结果将在右侧显示。";
        toast("态势分析样本已创建，模型分析已开始。");
      } catch (error) {
        status.classList.add("failed");
        status.textContent = `${error.message}${caseId ? "\n态势分析样本已保存，可在偏好标注页继续采集回答。" : savedSnapshotId ? "\n态势快照已保存，可在右侧重新创建态势分析样本。" : ""}`;
        if (caseId) {
          try { await refreshBootstrap(); await refreshAnalysisCase(caseId); } catch (_) { /* Keep the original operation error. */ }
        }
        throw error;
      } finally { state.initialAnalyzing = false; }
    }).finally(updateCaptureActionButtons);
  });
  $("#snapshot-select").addEventListener("change", event => {
    if ($("#auto-monitor").checked) setMonitoring(false);
    selectSnapshot(event.target.value);
  });
  $("#refresh-snapshots").addEventListener("click", event => busy(event.currentTarget, async () => { await refreshBootstrap(); toast("快照列表已刷新。"); }));
  $("#phase-template").addEventListener("change", applyPhaseTemplate);
  $("#apply-template").addEventListener("click", applyPhaseTemplate);
  $("#snapshot-case-form").addEventListener("submit", event => {
    event.preventDefault();
    if (state.creatingSnapshotCase || !state.snapshot || state.snapshotRequestedId !== state.snapshot.id) return;
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      state.creatingSnapshotCase = true;
      try {
        const body = snapshotCaseBody(form, state.snapshot.id);
        const detail = await api("/api/cases", { method: "POST", body });
        await refreshBootstrap();
        await selectCase(detail.case.id);
        toast("通用文字输入样本已创建。现在可以采集模型回答。");
      } finally { state.creatingSnapshotCase = false; }
    }, $(".form-error", form)).finally(updateSnapshotCreateButton);
  });
  for (const [selector, generate] of [["#create-analysis-case", false], ["#analyze-snapshot", true]]) {
    $(selector).addEventListener("click", event => {
      const form = $("#snapshot-case-form");
      if (!form.reportValidity() || state.creatingSnapshotCase || !state.snapshot || state.snapshotRequestedId !== state.snapshot.id) return;
      const snapshotId = state.snapshot.id;
      const body = analysisCaseBody(form);
      const providerId = $("#analysis-provider").value;
      const count = Number($("#analysis-count").value);
      busy(event.currentTarget, async () => {
        state.creatingSnapshotCase = true;
        updateSnapshotCreateButton();
        let created = false;
        try {
          const detail = await api(`/api/snapshots/${encodeURIComponent(snapshotId)}/analysis-case`, { method: "POST", body });
          state.analysisCaseId = detail.case.id;
          state.analysisDetail = detail;
          created = true;
          renderAnalysisResults();
          if (generate) {
            const job = await api(`/api/cases/${encodeURIComponent(detail.case.id)}/generate`, { method: "POST", body: { provider_id: providerId, count } });
            expectNewCandidates(detail.case.id, detail.candidates, job.job_id);
            state.jobs.set(job.job_id, { id: job.job_id, case_id: detail.case.id, status: "queued", completed: 0, total: count });
            renderAnalysisStatus();
            pollJob(job.job_id);
          }
          await refreshBootstrap();
          toast(generate ? "态势分析已开始，结果将在右侧显示。" : "独立态势分析样本已保存，可进入完整标注页继续采集回答。");
        } catch (error) {
          if (created) error.message += " 态势分析样本已保存，可进入完整标注页继续采集回答。";
          throw error;
        } finally { state.creatingSnapshotCase = false; }
      }, $(".form-error", form)).finally(updateSnapshotCreateButton);
    });
  }
  $("#analysis-open-annotation").addEventListener("click", event => {
    if (state.analysisCaseId) busy(event.currentTarget, () => selectCase(state.analysisCaseId));
  });
  $("#analysis-delete-case").addEventListener("click", event => {
    if (state.analysisCaseId) deleteCaseFromWorkbench(event.currentTarget, state.analysisCaseId);
  });
  $("#analysis-use-frozen-prompt").addEventListener("click", () => {
    const instruction = state.analysisDetail?.context?.instruction;
    if (!instruction) return;
    const input = $("#analysis-user-prompt");
    input.value = instruction;
    updateCaptureActionButtons();
    updateSnapshotCreateButton();
    $("#analysis-generation-settings").open = true;
    input.focus?.();
  });
  $("#analysis-continue").addEventListener("click", () => {
    if (state.analysisCaseId) candidateFlowFor(state.analysisCaseId).settingsOpen = true;
    const settings = $("#analysis-generation-settings");
    settings.open = true;
    settings.scrollIntoView?.({ block: "start", behavior: "auto" });
  });
  $("#analysis-generation-settings").addEventListener("toggle", event => {
    if (state.analysisCaseId) candidateFlowFor(state.analysisCaseId).settingsOpen = event.currentTarget.open;
  });
  $("#analysis-provider").addEventListener("change", event => {
    $("#initial-provider").value = event.target.value;
    updateCaptureActionButtons();
  });
  $("#analysis-count").addEventListener("change", event => { $("#initial-count").value = event.target.value; });
  $("#initial-count").addEventListener("change", event => { $("#analysis-count").value = event.target.value; });
  $("#open-snapshot-import").addEventListener("click", () => {
    $("#snapshot-import-form").reset();
    $("#snapshot-import-form").elements.generalization_group.value = $("#generalization-group").value;
    showDialog("#snapshot-import-dialog");
  });
  $("#snapshot-import-form").elements.situation.addEventListener("blur", autoFillSnapshotFields);
  $("#snapshot-file").addEventListener("change", async event => {
    const file = event.target.files[0];
    if (!file) return;
    const form = $("#snapshot-import-form");
    const error = $(".form-error", form);
    error.textContent = "";
    if (file.size > 5 * 1024 * 1024) { error.textContent = "态势文件超过 5 MB，请缩小单次快照内容。"; event.target.value = ""; return; }
    try { form.elements.situation.value = await file.text(); autoFillSnapshotFields(); }
    catch (_) { error.textContent = "无法读取文件，请直接粘贴态势 JSON。"; }
  });
  $("#snapshot-import-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      let situation;
      try { situation = JSON.parse(form.elements.situation.value); }
      catch (_) { throw new Error("态势内容不是有效 JSON，请检查括号、逗号和引号。"); }
      if (!situation || typeof situation !== "object" || Array.isArray(situation)) throw new Error("态势 JSON 的顶层必须是对象。");
      const body = { situation, source: "manual" };
      for (const key of ["scenario_name", "scenario_id", "scenario_time", "start_time", "generalization_group"]) if (form.elements[key].value.trim()) body[key] = form.elements[key].value.trim();
      if (!body.scenario_time) throw new Error("请填写该态势对应的想定时间。");
      const data = await api("/api/snapshots", { method: "POST", body });
      await refreshBootstrap();
      acceptSnapshot(data.snapshot);
      setView("capture");
      $("#snapshot-import-dialog").close();
      toast("态势快照已保存，请选择对应阶段提示词。");
    }, $(".form-error", form));
  });
  $("#open-templates").addEventListener("click", () => {
    resetTemplateForm(state.templates.find(item => item.id === $("#phase-template").value) || state.templates[0] || null);
    showDialog("#templates-dialog");
  });
  $("#new-template").addEventListener("click", () => resetTemplateForm());
  $("#template-list").addEventListener("click", event => {
    const button = event.target.closest("[data-template-id]");
    if (button) resetTemplateForm(state.templates.find(item => item.id === button.dataset.templateId));
  });
  $("#template-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      const body = Object.fromEntries(new FormData(form));
      if (!body.id) delete body.id;
      const data = await api("/api/templates", { method: "POST", body });
      state.templates = data.templates.filter(template => template.id !== "demo_joint_initial");
      resetTemplateForm(data.template);
      renderCaptureControls();
      toast("阶段模板已保存。采集页的本次输入已保留，可选择模板后重新载入。");
    }, $(".form-error", form));
  });
}

function deleteCaseFromWorkbench(button, caseId) {
  const detail = state.analysisDetail?.case.id === caseId ? state.analysisDetail : state.detail?.case.id === caseId ? state.detail : null;
  if (!detail) return;
  const candidateCount = (detail.candidates || []).length;
  const pairCount = (detail.pairs || []).length;
  const message = `删除整组「${detail.case.title}」及 ${candidateCount} 份回答、${pairCount} 对偏好数据？\n态势快照会保留；删除后无法撤销。`;
  if (!confirm(message)) return;
  return busy(button, async () => {
    await api(`/api/cases/${encodeURIComponent(caseId)}`, { method: "DELETE" });
    for (const candidate of detail.candidates || []) {
      state.notes.delete(candidate.id);
      state.pendingCandidates.delete(candidate.id);
      if (typeof DPOReview !== "undefined") DPOReview.forgetCandidate?.(caseId, candidate.id);
    }
    state.candidateFlows.delete(caseId);
    state.pairDrafts.delete(caseId);
    for (const [jobId, job] of state.jobs) if (job.case_id === caseId) state.jobs.delete(jobId);
    if (state.analysisCaseId === caseId) {
      ++state.analysisVersion;
      state.analysisCaseId = null;
      state.analysisDetail = null;
    }
    if (state.activeId === caseId) {
      ++state.selectionVersion;
      state.activeId = null;
      state.requestedId = null;
      state.detail = null;
    }
    try { if (localStorage.getItem("dpo-active-case") === caseId) localStorage.removeItem("dpo-active-case"); }
    catch (_) { /* Browser storage is optional. */ }
    renderAnalysisResults();
    renderDetail();
    await refreshBootstrap();
    toast(`已删除本组 ${candidateCount} 份回答和 ${pairCount} 对偏好数据；态势快照仍在。`);
  });
}

function deleteCandidateFromWorkbench(button, card) {
  const caseId = card.dataset.caseId;
  const candidateId = card.dataset.candidateId;
  const detail = state.analysisDetail?.case.id === caseId ? state.analysisDetail : state.detail?.case.id === caseId ? state.detail : null;
  if (!detail || state.pendingCandidates.has(candidateId)) return;
  const candidate = (detail.candidates || []).find(item => item.id === candidateId);
  if (!candidate) return;
  const pairCount = (detail.pairs || []).filter(pair => pair.chosen_id === candidateId || pair.rejected_id === candidateId).length;
  const message = `删除这份回答及其评价？${pairCount ? `\n引用它的 ${pairCount} 对偏好数据也会删除。` : ""}\n删除后无法撤销。`;
  if (!confirm(message)) return;
  return busy(button, async () => {
    setCandidateBusy(candidateId, true);
    try {
      await api(`/api/candidates/${encodeURIComponent(candidateId)}`, { method: "DELETE" });
      state.notes.delete(candidateId);
      const flow = candidateFlowFor(caseId);
      flow.rawOpen.delete(candidateId);
      flow.previewOpen.delete(candidateId);
      if (typeof DPOReview !== "undefined") DPOReview.forgetCandidate?.(caseId, candidateId);
      await refreshCase(caseId);
      toast(`已删除这份回答${pairCount ? `及关联的 ${pairCount} 对偏好数据` : ""}。`);
    } finally { setCandidateBusy(candidateId, false); }
  });
}

function bindEvents() {
  bindCaptureEvents();
  $("#new-case").addEventListener("click", () => openNewCase());
  $("#empty-new").addEventListener("click", () => openNewCase());
  $("#copy-case").addEventListener("click", () => openNewCase(true));
  $("#delete-case").addEventListener("click", event => {
    if (state.activeId) deleteCaseFromWorkbench(event.currentTarget, state.activeId);
  });
  $$('[data-close]').forEach(button => button.addEventListener("click", () => button.closest("dialog").close()));
  $$("dialog").forEach(dialog => dialog.addEventListener("click", event => {
    if (event.target === dialog) {
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    }
  }));
  $("#case-search").addEventListener("input", event => { state.query = event.target.value.trim(); renderCaseList(); });
  $$("[data-filter]").forEach(button => button.addEventListener("click", () => {
    state.filter = button.dataset.filter;
    $$("[data-filter]").forEach(item => { item.classList.toggle("active", item === button); item.setAttribute("aria-pressed", item === button ? "true" : "false"); });
    renderCaseList();
  }));
  $("#case-list").addEventListener("click", event => {
    const button = event.target.closest("[data-case-id]");
    if (button) busy(button, async () => {
      await selectCase(button.dataset.caseId);
      if (state.filter === "pairing" && state.activeId === button.dataset.caseId) {
        $(".pair-builder").scrollIntoView({ block: "center" });
      }
    });
  });
  $("#case-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      const values = Object.fromEntries(new FormData(form));
      values.tags = values.tags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean);
      const detail = await api("/api/cases", { method: "POST", body: values });
      await refreshBootstrap();
      await selectCase(detail.case.id);
      $("#case-dialog").close();
      toast("初始状态已保存，可以开始采集回答。");
    }, $(".form-error", form));
  });
  $("#add-manual").addEventListener("click", () => {
    const form = $("#manual-form");
    form.reset();
    form.dataset.caseId = state.activeId;
    showDialog("#manual-dialog");
  });
  $("#manual-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      const id = form.dataset.caseId;
      const values = Object.fromEntries(new FormData(form));
      await api(`/api/cases/${encodeURIComponent(id)}/candidates`, { method: "POST", body: { ...values, source: "manual" } });
      await refreshCase(id);
      $("#manual-dialog").close();
      toast("候选回答已保存。");
    }, $(".form-error", form));
  });
  for (const container of [$("#candidates"), $("#analysis-results")]) {
  container.addEventListener("input", event => {
    if (!event.target.matches("textarea")) return;
    const id = event.target.closest("[data-candidate-id]")?.dataset.candidateId;
    if (!id) return;
    state.notes.set(id, event.target.value);
    for (const card of $$("[data-candidate-id]")) {
      if (card.dataset.candidateId !== id) continue;
      const input = $("textarea", card);
      if (input && input !== event.target) input.value = event.target.value;
    }
  });
  container.addEventListener("focusout", event => {
    const card = event.target.closest?.("[data-candidate-id]");
    const caseId = card?.dataset.caseId;
    if (caseId && candidateFlowFor(caseId).awaitNew?.foundId) {
      setTimeout(() => { if (!isEditingCandidate(caseId)) rerenderCandidateAreas(caseId); }, 0);
    }
  });
  container.addEventListener("click", event => {
    const button = event.target.closest("[data-label], .save-note, [data-delete-candidate]");
    if (!button) return;
    const card = button.closest("[data-candidate-id]");
    if (button.dataset.deleteCandidate) {
      deleteCandidateFromWorkbench(button, card);
      return;
    }
    const candidateId = card.dataset.candidateId;
    if (state.pendingCandidates.has(candidateId)) return;
    const caseId = card.dataset.caseId;
    const detail = state.analysisDetail?.case.id === caseId ? state.analysisDetail : state.detail;
    if (detail?.case.id !== caseId) return;
    const current = detail.candidates?.find(item => item.id === candidateId);
    if (!current) return;
    if (state.workflowVersion < 2) return toast("请先重启桌面 DPO 服务再标注。", "error");
    const label = button.dataset.label;
    const changing = label && label !== current.label;
    if (changing && state.pendingPairCases.has(caseId)) {
      toast("正在保存偏好对，请稍后再改标。", "error");
      return;
    }
    const pairIds = changing ? (detail.pairs || []).filter(pair => pair.chosen_id === candidateId || pair.rejected_id === candidateId).map(pair => pair.id).sort() : [];
    const affected = pairIds.length;
    if (affected && !confirm(`改标为「${labels[label]}」会撤销 ${affected} 对已确认偏好，并删除对应的配对原因。确定改标吗？`)) return;
    busy(button, async () => {
      setCandidateBusy(candidateId, true);
      try {
        const note = state.notes.get(candidateId) ?? $("textarea", card).value;
        const body = label ? { note, label } : { note };
        body.expected = { label: current.label, note: current.note || "", pair_ids: pairIds };
        try {
          await api(`/api/candidates/${encodeURIComponent(candidateId)}`, { method: "PATCH", body });
        } catch (error) {
          if (error.status === 409) await refreshCase(caseId);
          throw error;
        }
        if (state.notes.get(candidateId) === note) state.notes.delete(candidateId);
        if (label) advanceAfterReview(caseId, candidateId, label, detail);
        await refreshCase(caseId);
        toast(label ? `已标记为「${labels[label]}」。${affected ? `已撤销 ${affected} 对相关偏好。` : ""}` : "标注原因已保存。");
      } finally { setCandidateBusy(candidateId, false); }
    });
  });
  }
  $("#chosen-select").addEventListener("change", updatePairButton);
  $("#rejected-select").addEventListener("change", updatePairButton);
  $("#pair-note").addEventListener("input", event => {
    const draft = pairDraftFor(state.activeId);
    const key = pairKey(draft.chosen, draft.rejected);
    if (event.target.value) draft.notes.set(key, event.target.value);
    else draft.notes.delete(key);
  });
  $("#save-pair").addEventListener("click", event => {
    const caseId = state.activeId;
    if (state.pendingPairCases.has(caseId)) return;
    const draft = pairDraftFor(caseId);
    const key = pairKey(draft.chosen, draft.rejected);
    const body = { chosen_id: draft.chosen, rejected_id: draft.rejected, note: $("#pair-note").value };
    busy(event.currentTarget, async () => {
      state.pendingPairCases.set(caseId, key);
      try {
        updatePairButton();
        await api(`/api/cases/${encodeURIComponent(caseId)}/pairs`, { method: "POST", body });
        if (draft.notes.get(key) === body.note) draft.notes.delete(key);
        await refreshCase(caseId);
        toast("偏好对已确认，已加入可导出数据。");
      } finally { state.pendingPairCases.delete(caseId); }
    }).finally(updatePairButton);
  });
  $("#saved-pairs").addEventListener("click", event => {
    const button = event.target.closest("[data-pair-id]");
    if (!button) return;
    const caseId = state.activeId;
    busy(button, async () => {
      await api(`/api/pairs/${encodeURIComponent(button.dataset.pairId)}`, { method: "DELETE" });
      await refreshCase(caseId);
      toast("已撤销配对，原始回答和标记仍然保留。");
    });
  });
  $("#generate").addEventListener("click", event => {
    const caseId = state.activeId;
    const baseline = state.detail?.case.id === caseId ? state.detail.candidates : [];
    const count = Number($("#generate-count").value);
    busy(event.currentTarget, async () => {
      const data = await api(`/api/cases/${encodeURIComponent(caseId)}/generate`, { method: "POST", body: { provider_id: $("#generate-provider").value, count } });
      expectNewCandidates(caseId, baseline, data.job_id);
      state.jobs.set(data.job_id, { id: data.job_id, case_id: caseId, status: "queued", completed: 0, total: count });
      renderGenerationStatus();
      pollJob(data.job_id);
    }).finally(renderGenerationStatus);
  });
  $("#open-settings").addEventListener("click", () => {
    resetProviderForm(state.providers[0] || null);
    showDialog("#settings-dialog");
  });
  $("#new-provider").addEventListener("click", () => resetProviderForm());
  $("#provider-list").addEventListener("click", event => {
    const select = event.target.closest("[data-provider-id]");
    if (select) resetProviderForm(state.providers.find(provider => provider.id === select.dataset.providerId));
    const remove = event.target.closest("[data-remove-provider-id]");
    if (remove) busy(remove, async () => {
      await api(`/api/providers/${encodeURIComponent(remove.dataset.removeProviderId)}`, { method: "DELETE" });
      await refreshBootstrap();
      resetProviderForm();
      toast("接口配置已删除，已采集的回答仍然保留。");
    });
  });
  $("#provider-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      const values = Object.fromEntries(new FormData(form));
      if (!values.id) delete values.id;
      if (!values.api_key) delete values.api_key;
      for (const key of ["temperature", "max_tokens", "timeout"]) values[key] = Number(values[key]);
      values.enable_thinking = values.enable_thinking === "" ? null : values.enable_thinking === "true";
      const data = await api("/api/providers", { method: "POST", body: values });
      form.elements.api_key.value = "";
      state.providers = data.providers || [];
      const provider = state.providers.find(item => item.id === data.provider.id);
      resetProviderForm(provider);
      renderProviderSelect();
      toast("模型接口已保存，可以回到样本开始采集。");
    }, $(".form-error", form));
  });
  $("#open-import").addEventListener("click", () => showDialog("#import-dialog"));
  $("#import-file").addEventListener("change", async event => {
    const file = event.target.files[0];
    if (!file) return;
    const error = $(".form-error", $("#import-form"));
    error.textContent = "";
    if (file.size > 5 * 1024 * 1024) { error.textContent = "文件超过 5 MB，请分批导入。"; event.target.value = ""; return; }
    try { $("#import-form").elements.content.value = await file.text(); }
    catch (_) { error.textContent = "无法读取该文件，请尝试直接粘贴内容。"; }
  });
  $("#import-form").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    busy($("[type=submit]", form), async () => {
      const items = parseImport(form.elements.content.value);
      if (state.workflowVersion < 2 && items.some(item => "chosen" in item || "rejected" in item)) {
        throw new Error("请先重启桌面 DPO 服务再导入偏好数据，避免旧服务忽略两份回答。");
      }
      const result = await api("/api/import", { method: "POST", body: { items } });
      await refreshBootstrap();
      if (result.case_ids?.length) await selectCase(result.case_ids[0]);
      form.reset();
      $("#import-dialog").close();
      toast(`已导入 ${result.imported} 个样本。`);
    }, $(".form-error", form));
  });
  $("#download-template").addEventListener("click", () => saveBlob(new Blob([JSON.stringify([demoSample], null, 2)], { type: "application/json;charset=utf-8" }), "dpo_import_example.json"));
  $("#load-demo").addEventListener("click", event => busy(event.currentTarget, async () => {
    const result = await api("/api/import", { method: "POST", body: { items: [demoSample] } });
    await refreshBootstrap();
    await selectCase(result.case_ids[0]);
    toast("示例已添加。你可以检查标注，并在下方确认第一组偏好对。");
  }));
  $("#open-export").addEventListener("click", () => {
    showDialog("#export-dialog");
    $$("[data-export]").forEach(button => { button.disabled = true; });
    updateExportPreview();
  });
  $("#export-ratio").addEventListener("change", () => {
    $("#export-error").textContent = "";
    updateExportPreview();
  });
  $("#export-format").addEventListener("change", updateExportButtons);
  $$("[data-export]").forEach(button => button.addEventListener("click", () => busy(button, () => downloadExport(button.dataset.export), $("#export-error")).finally(updateExportButtons)));
}

async function start() {
  bindEvents();
  try {
    await refreshBootstrap();
    let previous;
    try { previous = localStorage.getItem("dpo-active-case"); } catch (_) { /* Optional preference. */ }
    const id = state.cases.find(item => item.id === previous)?.id || state.cases[0]?.id;
    if (id) await selectCase(id);
    else renderDetail();
    if (state.snapshots.length) {
      $("#snapshot-select").value = state.snapshots[0].id;
      await selectSnapshot(state.snapshots[0].id);
    }
    setView("capture");
    setMonitoring($("#auto-monitor").checked);
  } catch (error) {
    const banner = $("#connection-error");
    banner.textContent = error.message;
    banner.classList.remove("hidden");
    $("#case-list").replaceChildren(node("p", "sidebar-empty", "服务暂时不可用，请确认服务已启动后刷新页面。"));
    $$("#new-case, #empty-new, #load-demo, #open-import, #open-settings, #open-export, #capture-now, #open-snapshot-import, #import-demo-trace, #open-middleware, #open-templates").forEach(button => { button.disabled = true; });
  }
}

start();
