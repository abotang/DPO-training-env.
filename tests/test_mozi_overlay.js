const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { execFileSync } = require("node:child_process");

const script = fs.readFileSync(path.join(__dirname, "..", "dpo_workbench", "mozi_overlay.js"), "utf8");
const token = "a".repeat(32);

function environment(initialMap = true) {
  const replies = [];
  const handlers = {};
  let tick = null;
  let activeMap = initialMap ? makeMap() : null;
  const opener = { postMessage(message, origin) { replies.push({ message, origin }); } };

  class Feature {
    constructor(properties) { this.properties = properties; }
    setStyle(style) { this.style = style; }
    set(key, value) { this.properties[key] = value; }
  }
  class VectorSource {
    constructor() { this.features = []; this.clears = 0; }
    clear() { this.features = []; this.clears += 1; }
    addFeatures(features) { this.features.push(...features); }
  }
  class VectorLayer {
    constructor(options) { this.source = options.source; }
    setZIndex(value) { this.zIndex = value; }
    set(key, value) { this[key] = value; }
  }
  class Geometry {
    constructor(coordinates) { this.coordinates = coordinates; }
  }
  class Style { constructor(options) { this.options = options; } }
  const ol = {
    Feature,
    source: { Vector: VectorSource },
    layer: { Vector: VectorLayer },
    geom: { Point: class Point extends Geometry {}, Polygon: class Polygon extends Geometry {}, LineString: class LineString extends Geometry {} },
    style: { Style, Fill: Style, Stroke: Style, Circle: Style, Text: Style },
    proj: { fromLonLat(point, projection) { assert.equal(projection, "EPSG:4326"); return point; } }
  };
  const window = {
    location: { search: `?dpoPreviewToken=${token}` },
    opener,
    ol,
    FreeXMap: { Fe2DMap: { getOlMap() { return activeMap; } } },
    addEventListener(name, handler) { handlers[name] = handler; },
    setInterval(handler) { tick = handler; return 1; },
    clearInterval() {}
  };
  vm.runInNewContext(script, { window, URL, URLSearchParams }, { filename: "mozi_overlay.js" });
  return {
    replies, handlers, opener, ol, window,
    get map() { return activeMap; },
    set map(value) { activeMap = value; },
    tick() { tick(); },
    send(data, origin = "http://127.0.0.1:52180", source = opener) {
      handlers.message({ data, origin, source });
    }
  };
}

function makeMap() {
  const view = {
    fitCalls: [],
    getProjection() { return "EPSG:4326"; },
    fit(bounds, options) { this.fitCalls.push({ bounds, options }); }
  };
  return {
    layers: [], view,
    addLayer(layer) { this.layers.push(layer); },
    removeLayer(layer) { this.layers.splice(this.layers.indexOf(layer), 1); },
    getView() { return view; },
    getSize() { return [1200, 800]; }
  };
}

function packet(payload) {
  return { type: "dpo-preview", version: 1, token, payload };
}

const sample = {
  candidate_id: "candidate-1",
  markers: [
    { id: "{unit-1}", name: "飞机一", lon: 120, lat: 25, side: "friendly", selected: true },
    { id: "target-1", name: "接触一", lon: 121, lat: 26, side: "contact" }
  ],
  shapes: [
    { id: "core_airspace", name: "核心空域", kind: "circle", center: { lon: 120.5, lat: 25.5 }, radius_km: 60 },
    { id: "call-0", name: "巡逻区", kind: "polygon", points: [[120, 25], [120.5, 25], [120.5, 26]] }
  ],
  assignments: [{ mission_name: "巡逻任务", unit_guids: ["unit-1"] }]
};

{
  const env = environment();
  assert.equal(env.replies[0].message.type, "dpo-preview-ready");
  env.send(packet(sample), "http://example.com");
  env.send(packet(sample), "http://localhost.evil.com");
  env.send(packet(sample), "http://localhost:52180", {});
  env.send({ ...packet(sample), token: "b".repeat(32) });
  assert.equal(env.replies.length, 1, "foreign origins, wrong opener and wrong token are ignored");

  env.send(packet(sample));
  const applied = env.replies.at(-1);
  assert.equal(applied.message.type, "dpo-preview-applied");
  assert.equal(applied.origin, "http://127.0.0.1:52180");
  assert.equal(applied.message.counts.shapes, 2);
  assert.equal(applied.message.counts.markers, 2);
  assert.equal(applied.message.counts.links, 1);
  assert.equal(env.map.layers.length, 1);
  const features = env.map.layers[0].source.features;
  assert.equal(features.length, 5);
  const circle = features.find(feature => feature.properties.name === "核心空域");
  assert.equal(circle.properties.geometry.coordinates[0].length, 73, "circle is a geodesic polygon");
  assert.equal(env.map.view.fitCalls.length, 1, "proposed regions are brought into view");

  env.send(packet({ candidate_id: "candidate-2", markers: [], shapes: [], assignments: [] }));
  assert.equal(env.map.layers.length, 1, "candidate switching reuses the same layer");
  assert.equal(env.map.layers[0].source.features.length, 0, "old candidate is cleared");
  assert.equal(env.replies.at(-1).message.candidate_id, "candidate-2");

  const replacement = makeMap();
  env.map = replacement;
  env.tick();
  assert.equal(replacement.layers.length, 1, "replacement map gets a fresh preview layer");
  assert.equal(env.replies.at(-1).message.type, "dpo-preview-ready");
}

{
  const env = environment(false);
  env.send(packet(sample));
  assert.equal(env.replies.length, 0, "message waits until the map exists");
  env.map = makeMap();
  env.tick();
  assert.equal(env.replies.at(-1).message.type, "dpo-preview-applied");
  assert.equal(env.map.layers[0].source.features.length, 5);
}

{
  const env = environment();
  env.send(packet({
    candidate_id: "analysis-1", assignments: [],
    markers: [{ id: "defense_focus", name: "己方防御重心", role: "defense_focus",
      lon: 120.5, lat: 25.5 }],
    shapes: [
      { id: "enemy_axis-0", name: "可能进攻轴线", kind: "line", style: "axis",
        points: [{ lon: 120, lat: 25 }, { lon: 121, lat: 26 }] },
      { id: "enemy_axis-1", name: "无效轴线", kind: "line", style: "axis",
        points: [{ lon: 120, lat: 25 }, { lon: 190, lat: 26 }] }
    ]
  }));
  const applied = env.replies.at(-1);
  assert.equal(applied.message.counts.shapes, 1, "only valid analysis axes are drawn");
  assert.equal(applied.message.counts.markers, 1);
  const axis = env.map.layers[0].source.features.find(feature => feature.properties.name === "可能进攻轴线");
  assert.equal(axis.properties.geometry.constructor.name, "LineString");
  assert.equal(axis.properties.geometry.coordinates.length, 2);
  assert.deepEqual(axis.properties.geometry.coordinates.map(point => Array.from(point)), [[120, 25], [121, 26]], "line uses [lon, lat] order");
  assert.equal(axis.style.options.stroke.options.color, "#ff8272");
  assert.deepEqual(Array.from(axis.style.options.stroke.options.lineDash), [10, 7]);
  const focus = env.map.layers[0].source.features.find(feature => feature.properties.name === "己方防御重心");
  assert.equal(focus.style.options.image.options.fill.options.color, "#9e9aff");
  assert.equal(focus.style.options.image.options.stroke.options.color, "#ffffff");
  assert.equal(env.map.view.fitCalls.length, 1, "analysis axis is brought into view");
  assert.deepEqual(Array.from(env.map.view.fitCalls[0].bounds), [120, 25, 121, 26], "focus includes both axis endpoints and defense focus");
}

{
  const env = environment();
  env.send(packet({
    candidate_id: "analysis-exact-schema", markers: [], assignments: [],
    shapes: [
      { id: "enemy_axis", name: "敌方可能进攻轴线", kind: "line", style: "axis", category: "attack_axis",
        points: [{ lon: 120, lat: 25 }, { lon: 121, lat: 26 }] },
      { id: "defense_focus", name: "己方防御重心", kind: "circle", style: "proposed", category: "defense_focus",
        center: { lon: 120.5, lat: 25.5 }, radius_km: 30 },
      { id: "core_airspace", name: "核心制空区", kind: "circle", category: "core_airspace",
        center: { lon: 120.6, lat: 25.6 }, radius_km: 15 }
    ]
  }));
  const features = env.map.layers[0].source.features;
  assert.equal(env.replies.at(-1).message.counts.shapes, 3);
  const axis = features.find(feature => feature.properties.name === "敌方可能进攻轴线");
  const defense = features.find(feature => feature.properties.name === "己方防御重心");
  const core = features.find(feature => feature.properties.name === "核心制空区");
  assert.equal(axis.style.options.stroke.options.color, "#ff8272");
  assert.equal(defense.style.options.stroke.options.color, "#9e9aff");
  assert.equal(core.style.options.stroke.options.color, "#f3c567");
  const bounds = env.map.view.fitCalls[0].bounds;
  assert.ok(bounds[0] <= 120 && bounds[1] <= 25 && bounds[2] >= 121 && bounds[3] >= 26,
    "axis endpoints remain within fit bounds when focus and core circles are also shown");
}

{
  const python = [
    "import json",
    "from dpo_workbench.review_map import build_review_map",
    "candidate = {'overall_situation': {'assessment': '初始态势'},",
    " 'own_defense_focus': {'center': {'lat': 25.5, 'lon': 120.5}, 'radius_km': 30},",
    " 'enemy_attack_axis': {'start': {'lat': 25, 'lon': 120}, 'end': {'lat': 26, 'lon': 121}},",
    " 'core_airspace': {'center': {'lat': 25.6, 'lon': 120.6}, 'radius_km': 15}}",
    "print(json.dumps(build_review_map(json.dumps(candidate), {})))",
    "candidate['own_defense_focus'].pop('radius_km')",
    "print(json.dumps(build_review_map(json.dumps(candidate), {})))"
  ].join("\n");
  const [preview, markerPreview] = execFileSync("python", ["-c", python], {
    cwd: path.join(__dirname, ".."), encoding: "utf8"
  }).trim().split(/\r?\n/).map(JSON.parse);
  const env = environment();
  env.send(packet({ ...preview, candidate_id: "from-review-map" }));
  assert.equal(env.replies.at(-1).message.type, "dpo-preview-applied");
  assert.equal(env.replies.at(-1).message.counts.shapes, 3);
  const names = env.map.layers[0].source.features.map(feature => feature.properties.name);
  for (const expected of ["己方防御重心", "敌方可能进攻轴线", "候选核心空域"]) assert.ok(names.includes(expected));
  const bounds = env.map.view.fitCalls[0].bounds;
  assert.ok(bounds[0] <= 120 && bounds[1] <= 25 && bounds[2] >= 121 && bounds[3] >= 26);

  const markerEnv = environment();
  markerEnv.send(packet({ ...markerPreview, candidate_id: "from-review-map-marker" }));
  const focus = markerEnv.map.layers[0].source.features.find(feature => feature.properties.name === "己方防御重心");
  assert.equal(focus.properties.geometry.constructor.name, "Point");
  assert.equal(focus.style.options.image.options.fill.options.color, "#9e9aff");
  assert.equal(markerEnv.replies.at(-1).message.counts.shapes, 2);
  assert.equal(markerEnv.replies.at(-1).message.counts.markers, 1);
}

console.log("Mozi overlay tests passed");
