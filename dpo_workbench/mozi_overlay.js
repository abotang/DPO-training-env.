/*
 * DPO candidate preview for the local Mozi 2D frontend.
 * Load this file as a plain <script> in the Mozi page. It only adds an
 * OpenLayers vector layer; it never sends simulator commands or HTTP requests.
 *
 * The workbench must open the page with ?dpoPreviewToken=<32+ hex chars> and
 * retain the returned Window reference. Messages use postMessage:
 *   {type: "dpo-preview", version: 1, token, payload: reviewMap}
 * `reviewMap` has markers, shapes and assignments from review_map.py. A null
 * payload, or three empty arrays, clears the preview.
 */
(function () {
  "use strict";

  var VERSION = 1;
  var MAX_MARKERS = 500;
  var MAX_SHAPES = 50;
  var MAX_ASSIGNMENTS = 100;
  var MAX_LINKS = 200;
  var POLL_MS = 500;
  var token = new URLSearchParams(window.location.search).get("dpoPreviewToken");
  if (!token || !/^[a-f0-9]{32,128}$/i.test(token) || !window.opener) return;

  var currentMap = null;
  var layer = null;
  var source = null;
  var lastPayload = null;
  var pending = null;
  var lastReadyMap = null;

  function loopbackOrigin(origin) {
    try {
      var url = new URL(origin);
      return (url.protocol === "http:" || url.protocol === "https:") &&
        (url.hostname === "localhost" || url.hostname === "127.0.0.1") &&
        url.origin === origin;
    } catch (_error) {
      return false;
    }
  }

  function reply(type, extra, targetOrigin) {
    try {
      window.opener.postMessage(Object.assign({
        type: type, version: VERSION, token: token
      }, extra || {}), targetOrigin);
    } catch (_error) {
      // The opener may have closed or navigated away.
    }
  }

  function ready() {
    if (!currentMap || lastReadyMap === currentMap) return;
    lastReadyMap = currentMap;
    // The destination is the exact opener Window. Its origin is not available
    // before the first incoming message, so this announcement uses "*".
    reply("dpo-preview-ready", {}, "*");
  }

  function number(value, low, high) {
    if (typeof value !== "number" || !Number.isFinite(value)) return null;
    return value >= low && value <= high ? value : null;
  }

  function coordinate(value) {
    var lon;
    var lat;
    if (Array.isArray(value)) {
      lon = value[0];
      lat = value[1];
    } else if (value && typeof value === "object") {
      lon = value.lon;
      lat = value.lat;
    }
    lon = number(lon, -180, 180);
    lat = number(lat, -90, 90);
    return lon === null || lat === null ? null : [lon, lat];
  }

  function text(value, fallback) {
    return typeof value === "string" && value.trim()
      ? value.trim().slice(0, 80) : fallback;
  }

  function normalizeId(value) {
    return typeof value === "string"
      ? value.trim().replace(/^\{/, "").replace(/\}$/, "").toLowerCase() : "";
  }

  function validate(payload) {
    if (payload === null) return { markers: [], shapes: [], assignments: [] };
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      throw new Error("预览数据必须是对象。");
    }
    var markers = payload.markers === undefined ? [] : payload.markers;
    var shapes = payload.shapes === undefined ? [] : payload.shapes;
    var assignments = payload.assignments === undefined ? [] : payload.assignments;
    if (!Array.isArray(markers) || markers.length > MAX_MARKERS ||
        !Array.isArray(shapes) || shapes.length > MAX_SHAPES ||
        !Array.isArray(assignments) || assignments.length > MAX_ASSIGNMENTS) {
      throw new Error("预览数据的列表类型或数量无效。");
    }
    return {
      markers: markers,
      shapes: shapes,
      assignments: assignments,
      candidate_id: text(payload.candidate_id, ""),
      focus: payload.focus !== false
    };
  }

  function getMap() {
    try {
      var freeX = window.FreeXMap;
      var ol = window.ol;
      var map = freeX && freeX.Fe2DMap && freeX.Fe2DMap.getOlMap();
      return ol && map && map.getView && map.addLayer ? map : null;
    } catch (_error) {
      return null;
    }
  }

  function ensureLayer(map) {
    if (map === currentMap && layer) return;
    if (currentMap && layer) {
      try { currentMap.removeLayer(layer); } catch (_error) { /* stale map */ }
    }
    var ol = window.ol;
    source = new ol.source.Vector();
    layer = new ol.layer.Vector({ source: source });
    layer.setZIndex(10001);
    layer.set("dpoPreview", true);
    map.addLayer(layer);
    currentMap = map;
  }

  function project(point, projection) {
    return window.ol.proj.fromLonLat(point, projection);
  }

  function circlePoints(center, radiusKm) {
    var earthKm = 6371.0088;
    var latitude = center[1] * Math.PI / 180;
    var longitude = center[0] * Math.PI / 180;
    var arc = radiusKm / earthKm;
    var points = [];
    for (var i = 0; i < 72; i += 1) {
      var bearing = 2 * Math.PI * i / 72;
      var lat = Math.asin(Math.sin(latitude) * Math.cos(arc) +
        Math.cos(latitude) * Math.sin(arc) * Math.cos(bearing));
      var lon = longitude + Math.atan2(
        Math.sin(bearing) * Math.sin(arc) * Math.cos(latitude),
        Math.cos(arc) - Math.sin(latitude) * Math.sin(lat)
      );
      points.push([lon * 180 / Math.PI, lat * 180 / Math.PI]);
    }
    points.push(points[0]);
    return points;
  }

  function shapeStyle(shape) {
    var ol = window.ol;
    var core = shape.id === "core_airspace";
    var axis = shape.style === "axis" || /^enemy_axis(?:-|$)/.test(String(shape.id || ""));
    var defense = shape.id === "defense_focus";
    var color = core ? "#f3c567" : axis ? "#ff8272" : defense ? "#9e9aff" : "#5ee4d0";
    return new ol.style.Style({
      fill: new ol.style.Fill({ color: core ? "rgba(243,197,103,0.13)" : defense ? "rgba(158,154,255,0.12)" : "rgba(94,228,208,0.12)" }),
      stroke: new ol.style.Stroke({ color: color, width: core || axis ? 3 : 2,
        lineDash: axis ? [10, 7] : undefined }),
      text: new ol.style.Text({
        text: text(shape.name, core ? "核心制空区" : axis ? "可能进攻轴线" : defense ? "己方防御重心" : "任务区域").slice(0, 28),
        fill: new ol.style.Fill({ color: "#ffffff" }),
        stroke: new ol.style.Stroke({ color: "#10243a", width: 3 })
      })
    });
  }

  function markerStyle(marker, mission) {
    var ol = window.ol;
    var selected = marker.selected === true;
    var contact = marker.side === "contact";
    var defense = marker.role === "defense_focus";
    var color = defense ? "#9e9aff" : contact ? "#ff8272" : "#72aeff";
    if (selected && !defense) color = contact ? "#ff6666" : "#ffe072";
    var label = selected || defense ? text(marker.name, defense ? "己方防御重心" : "单元") : "";
    if (mission) label += " · " + mission.slice(0, 18);
    return new ol.style.Style({
      image: new ol.style.Circle({
        radius: defense ? 10 : selected ? 9 : 4,
        fill: new ol.style.Fill({ color: color }),
        stroke: new ol.style.Stroke({ color: selected || defense ? "#ffffff" : "#13283c", width: selected || defense ? 2 : 1 })
      }),
      text: new ol.style.Text({
        text: label.slice(0, 48),
        offsetY: selected || defense ? -18 : 0,
        fill: new ol.style.Fill({ color: "#ffffff" }),
        stroke: new ol.style.Stroke({ color: "#10243a", width: 3 })
      })
    });
  }

  function linkStyle() {
    return new window.ol.style.Style({
      stroke: new window.ol.style.Stroke({
        color: "rgba(255,224,114,0.75)", width: 1.5, lineDash: [6, 6]
      })
    });
  }

  function createFeature(geometry, name, style) {
    var feature = new window.ol.Feature({ geometry: geometry, name: name });
    feature.setStyle(style);
    feature.set("dpoPreview", true);
    return feature;
  }

  function render(preview) {
    var map = getMap();
    if (!map) return null;
    ensureLayer(map);
    var ol = window.ol;
    var projection = map.getView().getProjection();
    var features = [];
    var shapeFeatures = [];
    var markerFeatures = [];
    var focusPoints = [];
    var markerPositions = new Map();
    var shapeCenters = new Map();
    var missionNames = new Map();
    var validShapes = 0;
    var validMarkers = 0;
    var links = 0;

    preview.assignments.forEach(function (assignment) {
      if (!assignment || typeof assignment !== "object" || !Array.isArray(assignment.unit_guids)) return;
      var missionName = text(assignment.mission_name, "任务");
      assignment.unit_guids.slice(0, 200).forEach(function (id) {
        var key = normalizeId(id);
        if (key && !missionNames.has(key)) missionNames.set(key, missionName);
      });
    });

    preview.shapes.forEach(function (shape) {
      if (!shape || typeof shape !== "object") return;
      var points = null;
      var center = null;
      if (shape.kind === "circle") {
        center = coordinate(shape.center);
        var radius = number(shape.radius_km, 0.001, 10000);
        if (center && radius !== null) points = circlePoints(center, radius);
      } else if (shape.kind === "line" && Array.isArray(shape.points) &&
                 shape.points.length >= 2 && shape.points.length <= 100) {
        points = shape.points.map(coordinate);
        if (points.some(function (point) { return point === null; })) points = null;
      } else if (shape.kind === "polygon" && Array.isArray(shape.points) &&
                 shape.points.length >= 3 && shape.points.length <= 100) {
        points = shape.points.map(coordinate);
        if (points.some(function (point) { return point === null; })) points = null;
        if (points) {
          center = [
            points.reduce(function (sum, point) { return sum + point[0]; }, 0) / points.length,
            points.reduce(function (sum, point) { return sum + point[1]; }, 0) / points.length
          ];
          if (points[0][0] !== points[points.length - 1][0] ||
              points[0][1] !== points[points.length - 1][1]) points.push(points[0]);
        }
      }
      if (!points) return;
      var projected = points.map(function (point) { return project(point, projection); });
      var geometry = shape.kind === "line" ? new ol.geom.LineString(projected) :
        new ol.geom.Polygon([projected]);
      var feature = createFeature(geometry,
        text(shape.name, "任务区域"), shapeStyle(shape));
      shapeFeatures.push(feature);
      shapeCenters.set(String(shape.id || ""), center);
      projected.forEach(function (point) { focusPoints.push(point); });
      validShapes += 1;
    });

    preview.markers.forEach(function (marker) {
      if (!marker || typeof marker !== "object") return;
      var point = coordinate(marker.position || marker);
      if (!point) return;
      var key = normalizeId(marker.id);
      if (key) markerPositions.set(key, point);
      var projected = project(point, projection);
      var feature = createFeature(new ol.geom.Point(projected),
        text(marker.name, "单元"), markerStyle(marker, missionNames.get(key)));
      markerFeatures.push(feature);
      if (marker.selected === true || marker.role === "defense_focus") focusPoints.push(projected);
      validMarkers += 1;
    });

    var dashed = linkStyle();
    preview.assignments.forEach(function (assignment, index) {
      if (!assignment || typeof assignment !== "object" || !Array.isArray(assignment.unit_guids)) return;
      var target = shapeCenters.get("call-" + index);
      if (!target) return;
      assignment.unit_guids.slice(0, 200).forEach(function (id) {
        if (links >= MAX_LINKS) return;
        var unit = markerPositions.get(normalizeId(id));
        if (!unit) return;
        features.push(createFeature(new ol.geom.LineString([
          project(unit, projection), project(target, projection)
        ]), "任务分配关联（非航线）", dashed));
        links += 1;
      });
    });
    features.push.apply(features, shapeFeatures);
    features.push.apply(features, markerFeatures);
    source.clear();
    source.addFeatures(features);

    if (preview.focus && focusPoints.length && map.getSize && map.getView().fit) {
      var bounds = [Infinity, Infinity, -Infinity, -Infinity];
      focusPoints.forEach(function (point) {
        bounds[0] = Math.min(bounds[0], point[0]);
        bounds[1] = Math.min(bounds[1], point[1]);
        bounds[2] = Math.max(bounds[2], point[0]);
        bounds[3] = Math.max(bounds[3], point[1]);
      });
      if (bounds.every(Number.isFinite)) {
        try {
          map.getView().fit(bounds, {
            size: map.getSize(), padding: [70, 70, 70, 70], maxZoom: 9, duration: 250
          });
        } catch (_error) { /* preview remains visible at the current view */ }
      }
    }
    return { markers: validMarkers, shapes: validShapes, assignments: preview.assignments.length, links: links };
  }

  function apply(preview, origin) {
    try {
      var counts = render(preview);
      if (!counts) return false;
      lastPayload = preview;
      reply("dpo-preview-applied", {
        candidate_id: preview.candidate_id, counts: counts
      }, origin);
      return true;
    } catch (_error) {
      reply("dpo-preview-failed", {
        candidate_id: preview.candidate_id, error: "地图叠层绘制失败。"
      }, origin);
      return true;
    }
  }

  window.addEventListener("message", function (event) {
    if (event.source !== window.opener || !loopbackOrigin(event.origin)) return;
    var data = event.data;
    if (!data || typeof data !== "object" || data.type !== "dpo-preview" ||
        data.version !== VERSION || data.token !== token) return;
    var preview;
    try {
      preview = validate(data.payload);
    } catch (error) {
      reply("dpo-preview-failed", { error: error.message }, event.origin);
      return;
    }
    if (pending) reply("dpo-preview-failed", {
      candidate_id: pending.preview.candidate_id, error: "已被较新的候选方案覆盖。"
    }, pending.origin);
    pending = { preview: preview, origin: event.origin };
    if (apply(preview, event.origin)) pending = null;
  });

  function checkMap() {
    var map = getMap();
    if (!map) return;
    if (map !== currentMap) {
      try {
        ensureLayer(map);
        if (lastPayload) render(lastPayload);
      } catch (_error) {
        return;
      }
    }
    ready();
    if (pending && apply(pending.preview, pending.origin)) pending = null;
  }

  checkMap();
  var timer = window.setInterval(checkMap, POLL_MS);
  window.addEventListener("beforeunload", function () {
    window.clearInterval(timer);
    if (currentMap && layer) {
      try { currentMap.removeLayer(layer); } catch (_error) { /* page is closing */ }
    }
  });
})();
