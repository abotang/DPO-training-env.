const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const review = require("../dpo_workbench/web/review.js");

const local = review.loopbackUrl("http://127.0.0.1:8082/2D?scene=demo&dpoPreviewToken=old#map");
assert.equal(local.href, "http://127.0.0.1:8082/2D?scene=demo");
assert.equal(review.loopbackUrl("https://localhost:8082/").origin, "https://localhost:8082");
for (const forbidden of [
  "https://127.0.0.1.evil.example/", "http://localhost.evil.example/",
  "http://[::1]:8082/", "http://user:pass@localhost:8082/",
  "javascript:alert(1)", "https://example.com/"
]) assert.throws(() => review.loopbackUrl(forbidden));

assert.deepEqual(review.point({ lon: 120.5, lat: 25.2 }), [120.5, 25.2]);
assert.deepEqual(review.point([120.5, 25.2]), [120.5, 25.2]);
assert.equal(review.point({ lon: "120.5", lat: 25.2 }), null);
assert.equal(review.normalizeId(" {ABC-123} "), "abc-123");

const payload = { shapes: [{ id: "core_airspace" }], markers: [], assignments: [] };
const message = review.previewMessage("a".repeat(48), payload, "candidate-1");
assert.equal(message.type, "dpo-preview");
assert.equal(message.version, 1);
assert.equal(message.payload.candidate_id, "candidate-1");
assert.equal(payload.candidate_id, undefined, "the source preview is not mutated");

const win = {};
const link = { win, origin: "http://127.0.0.1:8082", token: "a".repeat(48) };
const event = { source: win, origin: link.origin, data: { type: "dpo-preview-ready", version: 1, token: link.token } };
assert.equal(review.validMoziReply(event, link), true);
assert.equal(review.validMoziReply({ ...event, source: {} }, link), false);
assert.equal(review.validMoziReply({ ...event, origin: "http://example.com" }, link), false);
assert.equal(review.validMoziReply({ ...event, data: { ...event.data, token: "wrong" } }, link), false);

const html = fs.readFileSync(path.join(__dirname, "..", "dpo_workbench", "web", "index.html"), "utf8");
assert.ok(html.indexOf('src="/review.js"') < html.indexOf('src="/app.js"'), "review module loads before app.js");
assert.ok(html.includes("蓝方可见态势 JSON：蓝方单元 + 蓝方已探测红方目标"));
assert.ok(html.includes('id="import-demo-trace"'));
const app = fs.readFileSync(path.join(__dirname, "..", "dpo_workbench", "web", "app.js"), "utf8");
assert.ok(app.includes('api("/api/import/demo-trace", { method: "POST", body: {} })'));
assert.ok(app.includes("DPOReview.mountPanel(card"));
assert.ok(!html.includes('id="create-demo-joint"'));
assert.ok(html.includes('id="create-analysis-case"'));
assert.ok(html.includes('id="analyze-snapshot"'));
assert.ok(html.includes("创建通用文字输入样本"));
assert.ok(!html.includes("联合指挥"));
assert.equal((app.match(/\/analysis-case/g) || []).length, 2, "saved-snapshot and one-click paths both create independent analysis cases");
assert.ok(!app.includes("/demo-joint-case"));
const bodySource = app.match(/function analysisCaseBody\(form\) \{[\s\S]*?\n\}/)?.[0];
assert.ok(bodySource);
const analysisCaseBody = new Function(`${bodySource}; return analysisCaseBody;`)();
assert.deepEqual(analysisCaseBody({ elements: {
  instruction: { value: " 用户原话应保留空格 " }, title: { value: "  初始态势 " },
  tags: { value: "第一批，分析" }, system_prompt: { value: "不覆盖独立分析系统协议" }
} }), { instruction: " 用户原话应保留空格 ", title: "初始态势", tags: ["第一批", "分析"] });

class FakeElement {
  constructor(tag) {
    this.tagName = tag;
    this.childNodes = [];
    this.listeners = {};
    this.dataset = {};
    this.attributes = {};
    this.className = "";
    this.isConnected = true;
    this.classList = { add: value => { this.className += ` ${value}`; } };
    this._text = "";
  }
  set textContent(value) { this._text = String(value); this.childNodes = []; }
  get textContent() { return this._text + this.childNodes.map(child => child.textContent || "").join(""); }
  get lastChild() { return this.childNodes.at(-1); }
  append(...children) { this.childNodes.push(...children); }
  prepend(...children) { this.childNodes.unshift(...children); }
  replaceChildren(...children) { this.childNodes = children; this._text = ""; }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
}

function descendants(root, predicate) {
  const output = [];
  function visit(node) {
    if (predicate(node)) output.push(node);
    node.childNodes.forEach(visit);
  }
  visit(root);
  return output;
}

(async () => {
  const messages = {};
  let openedUrl = "";
  const moziWindow = { closed: false, sent: [], focus() {}, postMessage(message, origin) { this.sent.push({ message, origin }); } };
  global.document = {
    createElement: tag => new FakeElement(tag),
    createElementNS: (_ns, tag) => new FakeElement(tag),
    querySelectorAll: () => []
  };
  global.localStorage = { getItem: () => null, setItem() {} };
  global.window = {
    addEventListener(name, callback) { messages[name] = callback; },
    crypto: { getRandomValues(bytes) { bytes.fill(0xab); } },
    open(url) { openedUrl = url; return moziWindow; },
    setTimeout() { return 1; },
    clearTimeout() {}
  };
  delete require.cache[require.resolve("../dpo_workbench/web/review.js")];
  require("../dpo_workbench/web/review.js");
  const card = new FakeElement("article");
  const candidate = { id: "candidate-1" };
  const preview = {
    valid_json: true, decision: { summary: "侦察任务" }, warnings: [],
    markers: [{ id: "unit-1", name: "飞机一", lon: 120, lat: 25, side: "friendly", selected: true }],
    shapes: [{ id: "core_airspace", name: "核心空域", kind: "circle", center: { lon: 120.5, lat: 25.5 }, radius_km: 50 }],
    assignments: [{ mission_name: "巡逻任务", area_summary: "核心空域", unit_guids: ["unit-1"], units: [{ name: "飞机一", found: true }] }]
  };
  let requested = "";
  const panel = window.DPOReview.mountPanel(card, {
    caseId: "case-1", candidate,
    fetchPreview: async url => { requested = url; return preview; }
  });
  assert.equal(requested, "", "preview is lazy loaded");
  panel.open = true;
  await panel.listeners.toggle();
  assert.equal(requested, "/api/cases/case-1/preview/candidate-1");
  assert.equal(descendants(panel, node => node.tagName === "svg" && node.className.includes("review-map-svg")).length, 1);
  const button = descendants(panel, node => node.className.includes("review-open-mozi"))[0];
  assert.ok(button && !button.disabled);
  button.listeners.click();
  const handshakeToken = new URL(openedUrl).searchParams.get("dpoPreviewToken");
  assert.equal(handshakeToken, "ab".repeat(24));
  messages.message({ source: moziWindow, origin: "http://example.com", data: { type: "dpo-preview-ready", version: 1, token: handshakeToken } });
  assert.equal(moziWindow.sent.length, 0, "foreign Mozi origin is ignored");
  messages.message({ source: moziWindow, origin: "http://127.0.0.1:8082", data: { type: "dpo-preview-ready", version: 1, token: handshakeToken } });
  assert.equal(moziWindow.sent.length, 1);
  assert.equal(moziWindow.sent[0].message.payload.candidate_id, "candidate-1");
  assert.equal(moziWindow.sent[0].origin, "http://127.0.0.1:8082");
  const clear = descendants(panel, node => node.className.includes("review-clear-mozi"))[0];
  clear.listeners.click();
  assert.equal(moziWindow.sent.length, 2);
  assert.equal(moziWindow.sent[1].message.payload, null);
  messages.message({ source: moziWindow, origin: "http://127.0.0.1:8082", data: { type: "dpo-preview-applied", version: 1, token: handshakeToken, candidate_id: undefined } });
  assert.ok(descendants(panel, node => node.className.includes("review-mozi-status"))[0].textContent.includes("已清除"));
  const analysisCard = new FakeElement("article");
  const analysisPreview = {
    analysis: {
      overall_situation: { assessment: "<script>输入文本不能执行</script>", evidence: [{source:"scenario_time",guid:null,fact:"输入时间信息"}], uncertainty: "可见信息有限" },
      own_defense_focus: { assessment: "已知位置的分析", center:{lon:10,lat:20},radius_km:null,evidence:[],uncertainty:"" },
      enemy_attack_axis: { assessment: "仅作为推测",start:{lon:11,lat:21},end:{lon:10,lat:20},evidence:[],uncertainty:"方向尚未确认" },
      core_airspace: null
    },
    markers:[{id:"defense_focus",category:"defense_focus",side:"analysis",lon:10,lat:20}],
    shapes:[{id:"enemy_axis",category:"attack_axis",kind:"line",points:[{lon:11,lat:21},{lon:10,lat:20}],name:"可能轴线"}],assignments:[],warnings:[]
  };
  const analysisPanel = window.DPOReview.mountPanel(analysisCard, {caseId:"analysis-case",candidate:{id:"analysis-1"},analysis:true,expanded:true,fetchPreview:async()=>analysisPreview});
  assert.equal(analysisPanel.open,true);
  await analysisPanel.listeners.toggle();
  assert.equal(descendants(analysisPanel,node=>node.tagName==='polyline' && node.attributes.class==='review-map-axis').length,1);
  assert.equal(descendants(analysisPanel,node=>node.tagName==='polygon' && node.attributes.class==='review-map-axis-arrow').length,1);
  assert.equal(descendants(analysisPanel,node=>node.className==='review-analysis-item').length,4);
  assert.ok(analysisPanel.textContent.includes("输入时间信息"));
  assert.ok(analysisPanel.textContent.includes("方向尚未确认"));
  assert.ok(analysisPanel.textContent.includes("未提供足够信息"));
  assert.equal(descendants(analysisPanel,node=>node.tagName==='script').length,0);
  assert.ok(analysisPanel.textContent.includes("<script>输入文本不能执行</script>"),"analysis text is rendered as literal text");
  const textOnlyCard = new FakeElement("article");
  const textOnlyPanel = window.DPOReview.mountPanel(textOnlyCard, {
    caseId: "text-case", candidate: { id: "text-only" }, analysis: true, textAnalysis: true,
    expanded: true, fetchPreview: async () => ({
      analysis_output_format: "text", error: "", analysis: {}, warnings: [],
      markers: [{ id: "blue-1", side: "friendly", name: "己方单元", lon: 115, lat: 18 }],
      shapes: [], assignments: []
    })
  });
  await textOnlyPanel.listeners.toggle();
  assert.ok(textOnlyPanel.textContent.includes("地图核对"));
  assert.ok(textOnlyPanel.textContent.includes("仅显示快照中已有的己方单元"));
  assert.equal(descendants(textOnlyPanel, node => node.className === "review-analysis-item").length, 0,
    "plain text does not show legacy structured JSON placeholders");
  const unavailableMap = descendants(textOnlyPanel, node => node.className.includes("review-open-mozi"))[0];
  assert.equal(unavailableMap.disabled, true, "snapshot markers alone do not imply an answer area");
  const positionedCard = new FakeElement("article");
  const positionedPanel = window.DPOReview.mountPanel(positionedCard, {
    caseId: "text-case", candidate: { id: "text-positioned" }, analysis: true, textAnalysis: true,
    expanded: true, fetchPreview: async () => ({
      analysis_output_format: "text", error: "", warnings: [], markers: [], assignments: [],
      shapes: [{ id: "core_airspace", category: "core_airspace", kind: "circle", name: "核心制空区",
        center: { lon: 116, lat: 19 }, radius_km: 40 }]
    })
  });
  await positionedPanel.listeners.toggle();
  assert.equal(descendants(positionedPanel, node => node.tagName === "circle" && node.attributes.class === "review-map-core").length, 1);
  assert.equal(descendants(positionedPanel, node => node.className.includes("review-open-mozi"))[0].disabled, false,
    "explicitly stated candidate geometry remains available on the Mozi map");
  const invalidSketch=review.sketch({markers:[],shapes:[{kind:"line",points:[{lon:999,lat:20},{lon:10,lat:20}]}]});
  assert.equal(descendants(invalidSketch,node=>node.tagName==='polyline').length,0);
  delete global.document;
  delete global.window;
  delete global.localStorage;
  console.log("DPO candidate review UI tests passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
