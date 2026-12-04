"use strict";

/* Candidate inspection stays read-only. The Mozi tab receives only drawing data. */
const DPOReview = (() => {
  const DEFAULT_MOZI_URL = "http://127.0.0.1:8082/";
  const URL_KEY = "dpo-mozi-preview-url";
  const SVG_NS = "http://www.w3.org/2000/svg";
  const cache = new Map();
  let connection = null;

  function element(tag, className, value) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (value !== undefined) result.textContent = String(value);
    return result;
  }

  function svgElement(tag, attributes = {}) {
    const result = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attributes)) result.setAttribute(key, String(value));
    return result;
  }

  function point(value) {
    const lon = Array.isArray(value) ? value[0] : value?.lon;
    const lat = Array.isArray(value) ? value[1] : value?.lat;
    return typeof lon === "number" && Number.isFinite(lon) && lon >= -180 && lon <= 180 &&
      typeof lat === "number" && Number.isFinite(lat) && lat >= -90 && lat <= 90 ? [lon, lat] : null;
  }

  function coordinateLabel(value) {
    const coordinates = point(value);
    return coordinates ? `${coordinates[1].toFixed(3)}°，${coordinates[0].toFixed(3)}°` : "无有效位置";
  }

  function normalizeId(value) {
    return typeof value === "string" ? value.trim().replace(/^\{/, "").replace(/\}$/, "").toLowerCase() : "";
  }

  function loopbackUrl(raw) {
    let url;
    try { url = new URL(String(raw || "").trim()); }
    catch (_) { throw new Error("请输入完整的墨子前端地址，例如 http://127.0.0.1:8082/。"); }
    if (!["http:", "https:"].includes(url.protocol) ||
        !["localhost", "127.0.0.1"].includes(url.hostname) ||
        url.username || url.password) {
      throw new Error("墨子前端地址只允许本机 localhost 或 127.0.0.1 的 HTTP(S) 地址。");
    }
    url.searchParams.delete("dpoPreviewToken");
    url.hash = "";
    return url;
  }

  function storedUrl() {
    try { return loopbackUrl(localStorage.getItem(URL_KEY) || DEFAULT_MOZI_URL).href; }
    catch (_) { return DEFAULT_MOZI_URL; }
  }

  function saveUrl(value) {
    const normalized = loopbackUrl(value).href;
    try { localStorage.setItem(URL_KEY, normalized); } catch (_) { /* Storage is optional. */ }
    document.querySelectorAll(".review-mozi-url").forEach(input => { input.value = normalized; });
    return normalized;
  }

  function randomToken() {
    if (typeof window === "undefined" || !window.crypto?.getRandomValues) {
      throw new Error("浏览器无法生成安全的预览令牌。");
    }
    const bytes = new Uint8Array(24);
    window.crypto.getRandomValues(bytes);
    return [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
  }

  function setStatus(node, message, kind = "info") {
    if (!node) return;
    node.textContent = message;
    node.dataset.kind = kind;
  }

  function previewMessage(token, preview, candidateId) {
    return {
      type: "dpo-preview", version: 1, token,
      payload: preview === null ? null : { ...preview, candidate_id: candidateId }
    };
  }

  function validMoziReply(event, link) {
    const data = event?.data;
    return Boolean(link && event.source === link.win && event.origin === link.origin &&
      data && typeof data === "object" && data.version === 1 && data.token === link.token);
  }

  function sendToMozi() {
    if (!connection || !connection.ready || !connection.win || connection.win.closed) return;
    try {
      connection.win.postMessage(previewMessage(connection.token, connection.preview, connection.candidateId), connection.origin);
      setStatus(connection.status, "候选方案已发送，等待墨子地图绘制。", "info");
    } catch (_) {
      setStatus(connection.status, "墨子窗口已关闭或无法通信，请重新打开。", "error");
      connection.ready = false;
    }
  }

  function onMoziMessage(event) {
    if (!validMoziReply(event, connection)) return;
    const data = event.data;
    if (data.type === "dpo-preview-ready") {
      connection.ready = true;
      if (connection.waitTimer) window.clearTimeout(connection.waitTimer);
      sendToMozi();
    } else if (data.type === "dpo-preview-applied" && data.candidate_id === connection.candidateId) {
      if (connection.preview === null) {
        setStatus(connection.status, "墨子地图上的候选预览已清除。", "success");
        return;
      }
      const counts = data.counts || {};
      setStatus(connection.status,
        `墨子地图已显示 ${Number(counts.shapes) || 0} 个区域、${Number(counts.markers) || 0} 个单元位置。虚线表示任务关联，并非航线。`, "success");
    } else if (data.type === "dpo-preview-failed" &&
               (!data.candidate_id || data.candidate_id === connection.candidateId)) {
      setStatus(connection.status, `墨子地图预览失败：${String(data.error || "未知错误").slice(0, 160)}`, "error");
    }
  }

  function openMozi(preview, candidateId, input, status) {
    const base = loopbackUrl(input.value);
    saveUrl(base.href);
    const sameWindow = connection && connection.win && !connection.win.closed && connection.base === base.href;
    if (!sameWindow) {
      if (connection?.waitTimer) window.clearTimeout(connection.waitTimer);
      const token = randomToken();
      base.searchParams.set("dpoPreviewToken", token);
      // Keep the opener relationship: the Mozi overlay accepts messages only
      // from this workbench window, so the `noopener` feature cannot be used.
      const win = window.open(base.href, "dpo-mozi-preview");
      if (!win) throw new Error("浏览器阻止了墨子窗口，请允许本站打开弹出窗口后重试。");
      connection = { win, token, base: loopbackUrl(input.value).href,
        origin: base.origin, preview, candidateId, status, ready: false, waitTimer: null };
      connection.waitTimer = window.setTimeout(() => {
        if (connection?.win === win && !connection.ready) {
          setStatus(connection.status, "等待墨子地图连接。请确认前端已加载并安装预览脚本；想定加载后会自动显示方案。", "error");
        }
      }, 12000);
      setStatus(status, "墨子窗口已打开。加载想定后将自动显示此候选方案。", "info");
    } else {
      connection.preview = preview;
      connection.candidateId = candidateId;
      connection.status = status;
      try { connection.win.focus(); } catch (_) { /* The browser may block focusing. */ }
      if (connection.ready) sendToMozi();
      else setStatus(status, "等待墨子地图加载完成；完成后会自动显示此候选方案。", "info");
    }
  }

  function clearMozi(status) {
    if (!connection || !connection.win || connection.win.closed || !connection.ready) {
      setStatus(status, "当前没有已连接的墨子预览窗口。", "error");
      return;
    }
    connection.preview = null;
    connection.candidateId = undefined;
    connection.status = status;
    sendToMozi();
    setStatus(status, "已发送清除请求，等待墨子地图确认。", "info");
  }

  function forgetCandidate(caseId, candidateId) {
    cache.delete(`${caseId}:${candidateId}`);
    if (connection?.candidateId !== candidateId) return;
    connection.preview = null;
    connection.candidateId = undefined;
    connection.status = null;
    if (connection.ready) sendToMozi();
  }

  function sketch(preview) {
    const svg = svgElement("svg", { viewBox: "0 0 640 300", role: "img", "aria-label": "候选方案经纬度示意图" });
    svg.classList.add("review-map-svg");
    const markers = Array.isArray(preview.markers) ? preview.markers : [];
    const shapes = Array.isArray(preview.shapes) ? preview.shapes : [];
    const assignments = Array.isArray(preview.assignments) ? preview.assignments : [];
    const locations = [];
    const shapeCenters = new Map();
    const markerPositions = new Map();
    markers.forEach(marker => {
      const p = point(marker);
      if (p) { locations.push(p); markerPositions.set(normalizeId(marker.id), p); }
    });
    shapes.forEach(shape => {
      if (!shape || typeof shape !== "object") return;
      const center = point(shape.center);
      if (shape.kind === "circle" && center && Number.isFinite(shape.radius_km) && shape.radius_km > 0) {
        const latRadius = shape.radius_km / 111.2;
        const lonRadius = latRadius / Math.max(.1, Math.cos(center[1] * Math.PI / 180));
        locations.push([center[0] - lonRadius, center[1] - latRadius], [center[0] + lonRadius, center[1] + latRadius]);
        shapeCenters.set(String(shape.id || ""), center);
      } else if (["polygon", "line"].includes(shape.kind) && Array.isArray(shape.points)) {
        const points = shape.points.map(point);
        if (points.length >= (shape.kind === "line" ? 2 : 3) && points.every(Boolean)) {
          locations.push(...points);
          shapeCenters.set(String(shape.id || ""), [
            points.reduce((sum, p) => sum + p[0], 0) / points.length,
            points.reduce((sum, p) => sum + p[1], 0) / points.length
          ]);
        }
      }
    });
    if (!locations.length) {
      svg.append(svgElement("text", { x: 320, y: 150, "text-anchor": "middle", class: "review-map-empty" }));
      svg.lastChild.textContent = "当前候选和态势没有可绘制的位置";
      return svg;
    }
    const latReference = locations.reduce((sum, p) => sum + p[1], 0) / locations.length;
    const longitudeFactor = Math.max(.1, Math.cos(latReference * Math.PI / 180));
    const xOf = p => p[0] * longitudeFactor;
    const xs = locations.map(xOf);
    const ys = locations.map(p => p[1]);
    const minX = Math.min(...xs), maxX = Math.max(...xs);
    const minY = Math.min(...ys), maxY = Math.max(...ys);
    const width = Math.max(maxX - minX, .1), height = Math.max(maxY - minY, .1);
    const scale = Math.min(590 / width, 250 / height) * .9;
    const midX = (minX + maxX) / 2, midY = (minY + maxY) / 2;
    const px = p => 320 + (xOf(p) - midX) * scale;
    const py = p => 150 - (p[1] - midY) * scale;
    const grid = svgElement("g", { class: "review-map-grid" });
    for (let i = 1; i < 4; i += 1) {
      grid.append(svgElement("line", { x1: i * 160, y1: 0, x2: i * 160, y2: 300 }));
      grid.append(svgElement("line", { x1: 0, y1: i * 75, x2: 640, y2: i * 75 }));
    }
    svg.append(grid);
    const lines = svgElement("g", { class: "review-map-links" });
    assignments.forEach((assignment, index) => {
      const target = shapeCenters.get(`call-${index}`);
      if (!target || !Array.isArray(assignment?.unit_guids)) return;
      assignment.unit_guids.slice(0, 200).forEach(id => {
        const from = markerPositions.get(normalizeId(id));
        if (from) lines.append(svgElement("line", { x1: px(from), y1: py(from), x2: px(target), y2: py(target) }));
      });
    });
    svg.append(lines);
    shapes.forEach(shape => {
      if (!shape || typeof shape !== "object") return;
      const center = point(shape.center);
      let drawing;
      if (shape.kind === "circle" && center && Number.isFinite(shape.radius_km) && shape.radius_km > 0) {
        drawing = svgElement("circle", { cx: px(center), cy: py(center), r: Math.max(2, shape.radius_km / 111.2 * scale) });
      } else if (shape.kind === "polygon" && Array.isArray(shape.points)) {
        const points = shape.points.map(point);
        if (points.length >= 3 && points.every(Boolean)) {
          drawing = svgElement("polygon", { points: points.map(p => `${px(p)},${py(p)}`).join(" ") });
        }
      } else if (shape.kind === "line" && Array.isArray(shape.points)) {
        const points = shape.points.map(point);
        if (points.length >= 2 && points.every(Boolean)) {
          drawing = svgElement("polyline", { points: points.map(p => `${px(p)},${py(p)}`).join(" "), fill: "none" });
          const from = points[points.length - 2], to = points[points.length - 1];
          const dx = px(to) - px(from), dy = py(to) - py(from), length = Math.hypot(dx, dy);
          if (length > 1) {
            const ux = dx / length, uy = dy / length, arrow = Math.min(11, length * .35);
            const endX = px(to), endY = py(to);
            svg.append(svgElement("polygon", {
              points: `${endX},${endY} ${endX - ux * arrow - uy * arrow * .45},${endY - uy * arrow + ux * arrow * .45} ${endX - ux * arrow + uy * arrow * .45},${endY - uy * arrow - ux * arrow * .45}`,
              class: "review-map-axis-arrow"
            }));
          }
        }
      }
      if (!drawing) return;
      const shapeClass = shape.kind === "line" ? "review-map-axis" : shape.category === "defense_focus" ? "review-map-defense" : shape.id === "core_airspace" || shape.category === "core_airspace" ? "review-map-core" : "review-map-area";
      drawing.setAttribute("class", shapeClass);
      drawing.append(svgElement("title"));
      drawing.lastChild.textContent = String(shape.name || "任务区域");
      svg.append(drawing);
      const labelAt = shapeCenters.get(String(shape.id || ""));
      if (labelAt) {
        const label = svgElement("text", { x: px(labelAt), y: py(labelAt), "text-anchor": "middle", class: "review-map-shape-label" });
        label.textContent = String(shape.name || "任务区域").slice(0, 18);
        svg.append(label);
      }
    });
    markers.forEach(marker => {
      const p = point(marker);
      if (!p) return;
      const selected = marker.selected === true;
      const circle = svgElement("circle", {
        cx: px(p), cy: py(p), r: selected ? 6 : 3.5,
        class: `review-map-marker ${marker.category === "defense_focus" ? "defense-focus" : marker.side === "contact" ? "contact" : "friendly"}${selected ? " selected" : ""}`
      });
      circle.append(svgElement("title"));
      circle.lastChild.textContent = String(marker.name || marker.id || "单元");
      svg.append(circle);
      if (selected || marker.category === "defense_focus") {
        const label = svgElement("text", { x: px(p) + 8, y: py(p) - 8, class: "review-map-unit-label" });
        label.textContent = String(marker.name || marker.id || "已选单元").slice(0, 20);
        svg.append(label);
      }
    });
    const north = svgElement("text", { x: 615, y: 24, "text-anchor": "end", class: "review-map-north" });
    north.textContent = "北 ↑";
    svg.append(north);
    const topLatitude = svgElement("text", { x: 18, y: 22, class: "review-map-coordinate" });
    topLatitude.textContent = `纬度 ${maxY.toFixed(2)}°`;
    const lowerLatitude = svgElement("text", { x: 18, y: 286, class: "review-map-coordinate" });
    lowerLatitude.textContent = `纬度 ${minY.toFixed(2)}°`;
    const rightLongitude = svgElement("text", { x: 620, y: 286, "text-anchor": "end", class: "review-map-coordinate" });
    rightLongitude.textContent = `经度 ${(maxX / longitudeFactor).toFixed(2)}°`;
    svg.append(topLatitude, lowerLatitude, rightLongitude);
    return svg;
  }

  function section(title, className) {
    const result = element("section", className);
    result.append(element("h4", "", title));
    return result;
  }

  function analysisSummary(analysis) {
    const container = section("态势分析", "review-analysis-summary");
    for (const [key, title] of [["overall_situation", "整体态势判断"], ["own_defense_focus", "己方防御重心"], ["enemy_attack_axis", "敌方可能进攻轴线"], ["core_airspace", "核心制空区"]]) {
      const item = section(title, "review-analysis-item");
      const value = analysis[key];
      if (!value || typeof value !== "object") {
        item.append(element("p", "review-muted", "未提供足够信息，未确定该项。"));
        container.append(item);
        continue;
      }
      const assessment = value.assessment || value.basis;
      if (typeof assessment === "string" && assessment.trim()) item.append(element("p", "review-analysis-assessment", assessment));
      if (point(value.center)) item.append(element("p", "review-analysis-coordinate", `参考位置：${coordinateLabel(value.center)}${typeof value.radius_km === "number" ? ` · 半径 ${value.radius_km} km` : ""}`));
      if (key === "enemy_attack_axis") {
        item.append(element("p", "review-analysis-coordinate", point(value.start) && point(value.end)
          ? `推测轴线：${coordinateLabel(value.start)} → ${coordinateLabel(value.end)}` : "未给出可绘制轴线；保留文字分析。"));
      }
      const evidence = Array.isArray(value.evidence) ? value.evidence : [];
      if (evidence.length) {
        const list = element("ul", "review-analysis-evidence");
        evidence.forEach(entry => {
          if (!entry || typeof entry !== "object" || typeof entry.fact !== "string") return;
          const source = { friendly_unit: "己方单元", observed_contact: "已探测目标", scenario_time: "想定时间" }[entry.source] || "输入依据";
          const row = element("li");
          row.append(element("strong", "", `${source}${entry.guid ? ` · ${entry.guid}` : ""}`), element("span", "", entry.fact));
          list.append(row);
        });
        if (list.childNodes.length) item.append(element("h5", "", "输入依据"), list);
      }
      if (typeof value.uncertainty === "string" && value.uncertainty.trim()) item.append(element("p", "review-analysis-uncertainty", `不确定性：${value.uncertainty}`));
      container.append(item);
    }
    return container;
  }

  function renderPreview(container, preview, candidateId, textAnalysis = false) {
    container.replaceChildren();
    const data = preview && typeof preview === "object" ? preview : {};
    const plainText = textAnalysis || data.analysis_output_format === "text";
    const markers = Array.isArray(data.markers) ? data.markers : [];
    const shapes = Array.isArray(data.shapes) ? data.shapes : [];
    const assignments = Array.isArray(data.assignments) ? data.assignments : [];
    const warnings = Array.isArray(data.warnings) ? data.warnings : [];
    const analysis = !plainText && data.analysis && typeof data.analysis === "object" ? data.analysis : null;
    if (data.error) container.append(element("p", "review-error", data.error));

    const mapSection = section(analysis || plainText ? "态势分析地图预览" : "态势与方案位置", "review-map-section");
    mapSection.append(sketch({ markers, shapes, assignments }));
    const legend = element("div", "review-map-legend");
    const legendItems = analysis || plainText ? [["friendly", "己方"], ["contact", "已探测目标"], ["defense", "防御重心"], ["axis", "可能进攻轴线"], ["core", "核心制空区"]] : [["friendly", "己方"], ["contact", "接触"], ["selected", "方案选中"], ["area", "拟定区域"]];
    for (const [kind, label] of legendItems) {
      const item = element("span", "", label);
      item.prepend(element("i", kind));
      legend.append(item);
    }
    mapSection.append(legend);
    if (analysis || plainText) mapSection.append(element("p", "review-muted", shapes.length
      ? "地图只绘制回答中明确给出的有效位置；箭头表示推测方向，不是已确认航迹。"
      : "回答中暂无可绘制的候选区域或轴线；地图仅显示快照中已有的己方单元与已探测目标。"));

    const summary = section("方案要点", "review-summary-section");
    const decision = data.decision && typeof data.decision === "object" ? data.decision : {};
    const decisionList = element("dl", "review-decision-list");
    for (const [key, title] of [["situation_assessment", "态势判断"], ["summary", "方案摘要"], ["main_effort", "主要任务"], ["operation_phase", "阶段"], ["core_basis", "核心空域依据"]]) {
      if (typeof decision[key] === "string" && decision[key].trim()) {
        decisionList.append(element("dt", "", title), element("dd", "", decision[key]));
      }
    }
    if (decisionList.childNodes.length) summary.append(decisionList);
    const core = shapes.find(shape => shape?.id === "core_airspace");
    if (core) summary.append(element("p", "review-core-summary",
      `核心空域：${coordinateLabel(core.center)}，半径 ${Number(core.radius_km).toLocaleString("zh-CN")} km`));
    else summary.append(element("p", "review-muted", "候选回答没有可绘制的核心空域。"));
    if (shapes.length) {
      const list = element("ul", "review-compact-list");
      shapes.filter(shape => shape?.id !== "core_airspace").forEach(shape => {
        const description = shape.kind === "circle"
          ? `${coordinateLabel(shape.center)}，半径 ${Number(shape.radius_km).toLocaleString("zh-CN")} km`
          : `${Array.isArray(shape.points) ? shape.points.length : 0} 个顶点`;
        list.append(element("li", "", `${String(shape.name || "任务区域")}：${description}`));
      });
      if (list.childNodes.length) summary.append(list);
    }
    if (assignments.length) {
      const list = element("div", "review-assignments");
      assignments.forEach(assignment => {
        const item = element("div", "review-assignment");
        item.append(element("strong", "", assignment?.mission_name || "未命名任务"));
        const units = Array.isArray(assignment?.units) ? assignment.units : [];
        const names = units.map(unit => `${unit.name || unit.guid || "未知单元"}${unit.found === false ? "（态势中未找到）" : ""}`);
        item.append(element("span", "", `分配单元：${names.length ? names.join("、") : "未指定"}`));
        item.append(element("small", "", `任务区域：${assignment?.area_summary || "未指定"}`));
        list.append(item);
      });
      summary.append(list);
    } else summary.append(element("p", "review-muted", "候选回答没有可解析的任务分配。"));

    const layout = element("div", analysis || plainText ? "review-layout review-analysis-layout" : "review-layout");
    layout.append(mapSection);
    if (analysis) layout.append(analysisSummary(analysis));
    else if (plainText) layout.append(element("p", "review-muted", "完整文字分析已显示在上方。只有回答明确写出的有效位置才会进入地图预览。"));
    else layout.append(summary);
    container.append(layout);
    if (warnings.length) {
      const warningSection = section(`需要核对 · ${warnings.length}`, "review-warning-section");
      const list = element("ul", "review-warning-list");
      warnings.forEach(warning => list.append(element("li", "", warning)));
      warningSection.append(list);
      container.append(warningSection);
    }

    const toolbar = element("div", "review-mozi-toolbar");
    const label = element("label", "review-mozi-address", "墨子前端地址");
    const input = element("input", "review-mozi-url");
    input.type = "url";
    input.value = storedUrl();
    input.placeholder = DEFAULT_MOZI_URL;
    input.setAttribute("aria-label", "墨子前端地址");
    label.append(input);
    const button = element("button", "button secondary review-open-mozi", "在墨子地图查看");
    button.type = "button";
    const analysisMarkers = markers.some(marker => marker?.side === "analysis" || marker?.category === "defense_focus");
    button.disabled = plainText ? !shapes.length && !analysisMarkers : !markers.length && !shapes.length;
    button.title = button.disabled ? "当前回答没有可绘制的候选位置" : "在墨子前端叠加当前候选位置";
    const clearButton = element("button", "button subtle review-clear-mozi", "清除墨子预览");
    clearButton.type = "button";
    toolbar.append(label, button, clearButton);
    const status = element("p", "review-mozi-status", button.disabled
      ? "本回答没有明确的可绘制位置；请根据上方原文和快照评价。"
      : "通过此按钮打开墨子前端，加载想定后可在原地图上查看候选位置。");
    status.setAttribute("role", "status");
    input.addEventListener("change", () => {
      try { saveUrl(input.value); setStatus(status, "墨子前端地址已保存。", "success"); }
      catch (error) { setStatus(status, error.message, "error"); }
    });
    button.addEventListener("click", () => {
      try { openMozi(data, candidateId, input, status); }
      catch (error) { setStatus(status, error.message, "error"); }
    });
    clearButton.addEventListener("click", () => clearMozi(status));
    container.append(toolbar, status);
  }

  function mountPanel(card, { caseId, candidate, fetchPreview, analysis = false, textAnalysis = false, expanded = false, onOpenChange }) {
    const details = element("details", "review-panel");
    const summary = element("summary", "review-panel-toggle", textAnalysis ? "地图核对" : analysis ? "态势分析 · 文字与地图" : "可视化检查");
    const count = element("span", "review-panel-count", textAnalysis ? "只绘制明确位置" : analysis ? "读取结构化分析" : "展开后读取区域与分配");
    summary.append(count);
    const content = element("div", "review-panel-content");
    content.append(element("p", "review-muted", textAnalysis ? "展开后核对回答中明确给出的位置。" : "展开后读取候选方案和对应态势。"));
    details.append(summary, content);
    card.append(details);
    let loading = null;
    const key = `${caseId}:${candidate.id}`;
    details.addEventListener("toggle", async () => {
      if (onOpenChange) onOpenChange(details.open);
      if (!details.open || loading) return;
      if (cache.has(key)) {
        renderPreview(content, cache.get(key), candidate.id, textAnalysis);
        count.textContent = "已读取";
        return;
      }
      content.replaceChildren(element("p", "review-muted", textAnalysis ? "正在读取地图位置…" : "正在读取方案位置与任务分配…"));
      loading = Promise.resolve().then(() => fetchPreview(
        `/api/cases/${encodeURIComponent(caseId)}/preview/${encodeURIComponent(candidate.id)}`
      ));
      try {
        const preview = await loading;
        cache.set(key, preview);
        if (cache.size > 100) cache.delete(cache.keys().next().value);
        if (details.isConnected) {
          renderPreview(content, preview, candidate.id, textAnalysis);
          const candidatePositions = (Array.isArray(preview.shapes) ? preview.shapes.length : 0) +
            (Array.isArray(preview.markers) ? preview.markers.filter(marker => marker?.side === "analysis" || marker?.category === "defense_focus").length : 0);
          count.textContent = textAnalysis ? `${candidatePositions} 处候选位置` : preview.analysis ? "态势分析已读取" : `${Array.isArray(preview.shapes) ? preview.shapes.length : 0} 区域 · ${Array.isArray(preview.assignments) ? preview.assignments.length : 0} 任务`;
        }
      } catch (error) {
        if (details.isConnected) content.replaceChildren(element("p", "review-error", `${error.message}；收起后重新展开可重试。`));
      } finally { loading = null; }
    });
    if (expanded) details.open = true;
    return details;
  }

  if (typeof window !== "undefined") window.addEventListener("message", onMoziMessage);
  return { mountPanel, forgetCandidate, _test: { loopbackUrl, point, normalizeId, coordinateLabel, previewMessage, validMoziReply, sketch, analysisSummary } };
})();

if (typeof window !== "undefined") window.DPOReview = DPOReview;
if (typeof module !== "undefined" && module.exports) module.exports = DPOReview._test;
