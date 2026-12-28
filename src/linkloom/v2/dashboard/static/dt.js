/* DreamTapir 食梦貘：面向日常使用的界面。原生 JS，无构建步骤。
 * 所有数据都来自本地 API，文字一律经 textContent / createTextNode 写入 DOM，
 * SVG 用 createElementNS 绘制，这里从不把数据拼成 HTML 字符串。 */
(function () {
  "use strict";

  const UI = globalThis.LinkLoomUI;
  const h = UI.h;
  const SVGNS = "http://www.w3.org/2000/svg";
  const enc = encodeURIComponent;

  const NAV = [
    ["home", "首页"], ["import", "导入"], ["pending", "整理"], ["starmap", "图谱"], ["discover", "关联依据"],
    ["review", "回顾"], ["library", "记忆库"], ["projects", "项目"], ["admin", "高级管理"],
  ];
  const TYPES = [["knowledge", "知识"], ["inspiration", "灵感"], ["project", "项目"]];
  const SOURCES = {
    claude_code: "Claude Code", codex: "Codex", grok_build: "Grok", import: "导入的对话", dropin: "投放", mcp: "智能体",
  };
  const MAP_W = 900;
  const MAP_H = 560;

  const THEMES = [["sakura-paper", "樱花纸面"]];
  const DEMO_BANNER = "示例模式 · 这里是虚构的示例，不会碰到你的个人记忆";
  const DEGRADED_TEXT = "部分记录尚未整理，当前可先搜索原话";
  const API = "/api/v2";
  const MAX_UPLOAD = 16 * 1024 * 1024;
  const state = { scope: "", token: 0, route: { view: "home", sub: "" }, status: null, model: null, organizing: false };
  let mainEl = null;

  // ---- small helpers ------------------------------------------------------------

  function s(tag, attrs, ...children) {
    const el = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined && v !== false) el.setAttribute(k, String(v));
    for (const c of children.flat()) if (c) el.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    return el;
  }

  function fmtDate(iso) {
    if (!iso) return "时间未知";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "时间未知";
    return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
  }

  const sourceLabel = (src) => SOURCES[src] || src || "对话";
  const typeBadge = (type, label) => h("span", { class: `dt-badge type-${type}`, text: label });
  const isNarrow = () => typeof window.matchMedia === "function" && window.matchMedia("(max-width: 600px)").matches;

  /** Track 1 backend. Lists are bare arrays and errors are {"error","code"}. */
  async function api(path, options) {
    const opts = options || {};
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(API + path, init);
    } catch (err) {
      throw Object.assign(new Error("无法连接本地服务"), { status: 0 });
    }
    let data = {};
    try { data = await res.json(); } catch (err) { /* keep empty */ }
    if (!res.ok) throw Object.assign(new Error(data.error || `请求失败（${res.status}）`), { status: res.status, code: data.code });
    return data;
  }

  function toast(message, isError) {
    const box = document.getElementById("toast");
    if (!box) return;
    box.textContent = message;
    box.className = "toast show" + (isError ? " error" : "");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { box.className = "toast"; }, 4500);
  }

  function emptyState(title, body) {
    return h("section", { class: "dt-empty" }, h("h2", { text: title }), h("p", { text: body }));
  }

  const isDemo = () => Boolean(state.status && state.status.mode === "demo");

  // ---- bottom drawer ---------------------------------------------------------------

  let drawer = null;
  const FOCUSABLE = "button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";

  function setBackgroundInert(on) {
    for (const el of document.querySelectorAll(".dt-header, .dt-modebar, .dt-nav, #main, .colophon")) {
      if (on) { el.setAttribute("inert", ""); el.setAttribute("aria-hidden", "true"); } else { el.removeAttribute("inert"); el.removeAttribute("aria-hidden"); }
    }
  }

  function closeDrawer() {
    if (!drawer) return;
    const { panel, backdrop, opener, onClose, onKey } = drawer;
    drawer = null;
    document.removeEventListener("keydown", onKey, true);
    panel.classList.remove("open");
    backdrop.classList.remove("open");
    setBackgroundInert(false);
    document.body.classList.remove("dt-locked");
    setTimeout(() => { panel.remove(); backdrop.remove(); }, 260);
    if (opener && opener.focus && document.contains(opener)) opener.focus();
    if (onClose) onClose();
  }

  function openDrawer(opts) {
    closeDrawer();
    const opener = document.activeElement;
    const titleEl = h("h2", { text: opts.title, attrs: { id: "dt-drawer-title", tabindex: "-1" } });
    const closeBtn = h("button", { class: "dt-btn small", text: "关闭", attrs: { type: "button", "aria-label": "关闭面板" }, on: { click: closeDrawer } });
    const panel = h("div", { class: "dt-drawer", attrs: { role: "dialog", "aria-modal": "true", "aria-labelledby": "dt-drawer-title" } },
      h("div", { class: "dt-drawer-grabber", attrs: { "aria-hidden": "true" } }),
      h("div", { class: "dt-drawer-bar" }, titleEl, closeBtn), opts.content);
    const backdrop = h("div", { class: "dt-backdrop", on: { click: closeDrawer } });
    const onKey = (event) => {
      if (event.key === "Escape") { event.preventDefault(); closeDrawer(); return; }
      if (event.key !== "Tab") return;
      const items = [...panel.querySelectorAll(FOCUSABLE)];
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (!panel.contains(document.activeElement)) { event.preventDefault(); first.focus(); }
      else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey, true);
    document.body.append(backdrop, panel);
    document.body.classList.add("dt-locked");
    setBackgroundInert(true);
    drawer = { panel, backdrop, opener, onClose: opts.onClose, onKey };
    requestAnimationFrame(() => { backdrop.classList.add("open"); panel.classList.add("open"); titleEl.focus(); });
  }

  // ---- star map ----------------------------------------------------------------------

  function hash(text) {
    let x = 2166136261;
    for (const c of String(text)) { x ^= c.codePointAt(0); x = Math.imul(x, 16777619); }
    return (x >>> 0) / 4294967296;
  }

  /** Deterministic force layout. Returns Map(id -> {x, y}). */
  function layoutNodes(nodes, edges) {
    const groups = new Map();
    for (const n of nodes) {
      if (!groups.has(n.project_id)) groups.set(n.project_id, []);
      groups.get(n.project_id).push(n);
    }
    const ids = [...groups.keys()].sort();
    const ring = ids.length > 1 ? 120 + 80 * Math.sqrt(ids.length) : 0;
    const pos = nodes.map(() => null);
    const index = new Map(nodes.map((n, i) => [n.id, i]));
    ids.forEach((pid, gi) => {
      const a = (gi / ids.length) * Math.PI * 2 - Math.PI / 2;
      const cx = Math.cos(a) * ring;
      const cy = Math.sin(a) * ring;
      groups.get(pid).forEach((n, i) => {
        const ang = hash(n.id) * Math.PI * 2;
        const rad = n.is_hub ? 0 : 55 + 38 * Math.sqrt(i) + hash(n.id + "r") * 25;
        pos[index.get(n.id)] = { x: cx + Math.cos(ang) * rad, y: cy + Math.sin(ang) * rad, vx: 0, vy: 0 };
      });
    });
    const springs = edges.filter((e) => index.has(e.source) && index.has(e.target)).map((e) => ({
      a: pos[index.get(e.source)], b: pos[index.get(e.target)],
      len: e.kind === "member" || e.kind === "evolution" ? 70 : 170,
      k: e.kind === "member" ? 0.08 : 0.03,
    }));
    const rounds = nodes.length > 300 ? 50 : nodes.length > 120 ? 110 : 180;
    for (let it = 0; it < rounds; it += 1) {
      const cool = 1 - it / rounds;
      for (let i = 0; i < pos.length; i += 1) {
        for (let j = i + 1; j < pos.length; j += 1) {
          const dx = pos[i].x - pos[j].x;
          const dy = pos[i].y - pos[j].y;
          const d2 = dx * dx + dy * dy + 0.5;
          if (d2 > 160000) continue;
          const f = 2200 / d2;
          const d = Math.sqrt(d2);
          pos[i].vx += (dx / d) * f; pos[i].vy += (dy / d) * f;
          pos[j].vx -= (dx / d) * f; pos[j].vy -= (dy / d) * f;
        }
      }
      for (const sp of springs) {
        const dx = sp.b.x - sp.a.x;
        const dy = sp.b.y - sp.a.y;
        const d = Math.sqrt(dx * dx + dy * dy) + 0.01;
        const f = (d - sp.len) * sp.k;
        sp.a.vx += (dx / d) * f; sp.a.vy += (dy / d) * f;
        sp.b.vx -= (dx / d) * f; sp.b.vy -= (dy / d) * f;
      }
      for (const p of pos) {
        p.vx -= p.x * 0.004; p.vy -= p.y * 0.004;
        const cap = 10 * cool + 0.5;
        p.x += Math.max(-cap, Math.min(cap, p.vx));
        p.y += Math.max(-cap, Math.min(cap, p.vy));
        p.vx *= 0.55; p.vy *= 0.55;
      }
    }
    return new Map(nodes.map((n, i) => [n.id, { x: pos[i].x, y: pos[i].y }]));
  }

  function legendSwatch(kind) {
    const line = s("line", { x1: 1, y1: 6, x2: 31, y2: 6, class: `dt-edge kind-${kind}` });
    return s("svg", { viewBox: "0 0 32 12", "aria-hidden": "true", focusable: "false" }, line);
  }

  function buildLegend() {
    const dot = (type) => s("svg", { viewBox: "0 0 32 12", "aria-hidden": "true", focusable: "false" },
      s("g", { class: `dt-node type-${type}` }, s("circle", { class: "core", cx: 16, cy: 6, r: 5 })));
    const row = (art, label) => h("div", { class: "dt-legend-row" }, art, h("span", { text: label }));
    return h("div", { class: "dt-legend", attrs: { role: "group", "aria-label": "图例" } },
      row(dot("project"), "项目"), row(dot("knowledge"), "知识"), row(dot("inspiration"), "灵感"),
      row(legendSwatch("suggested"), "虚线：系统发现的建议"),
      row(legendSwatch("confirmed"), "实线：你已接受的连接"),
      row(legendSwatch("member"), "细线：来自同一段对话"));
  }

  /** Interactive SVG star map. opts: {nodes, edges, mini, marked:Set, onSelect}. */
  function createStarMap(opts) {
    const nodes = opts.nodes || [];
    const edges = opts.edges || [];
    const marked = opts.marked || new Set();
    const positions = layoutNodes(nodes, edges);
    const view = { k: 1, tx: 0, ty: 0, w: MAP_W, h: opts.mini ? 240 : MAP_H };
    const root = h("div", { class: "dt-map" + (opts.mini ? " mini" : ""), attrs: { tabindex: "0", role: "group", "aria-label": opts.mini ? "这两条记录附近的星图" : "星图。可拖动平移，滚轮或按钮缩放，方向键平移，加减号缩放" } });
    const svg = s("svg", { viewBox: `0 0 ${view.w} ${view.h}`, role: "presentation", focusable: "false" });
    const field = s("g", { class: "dt-field", "aria-hidden": "true" });
    const world = s("g", { class: "dt-world" });
    const edgeLayer = s("g");
    const nodeLayer = s("g");
    world.append(edgeLayer, nodeLayer);
    svg.append(field, world);
    root.appendChild(svg);

    const nodeEls = new Map();
    for (const e of edges) {
      const a = positions.get(e.source);
      const b = positions.get(e.target);
      if (!a || !b) continue;
      const line = s("line", { class: `dt-edge kind-${e.kind}`, x1: a.x, y1: a.y, x2: b.x, y2: b.y });
      if (e.reason) line.appendChild(s("title", {}, e.reason));
      edgeLayer.appendChild(line);
    }
    for (const n of nodes) {
      const p = positions.get(n.id);
      const r = n.is_hub ? 13 : 6.5 + Math.min(n.confirmed_links || 0, 4) * 1.5;
      const full = String(n.label || n.text || "");
      const chars = [...full];
      const perLine = 16;
      let lines;
      if (chars.length <= perLine) lines = [full];
      else {
        const clipped = chars.length > perLine * 2 ? chars.slice(0, perLine * 2 - 1).concat(["…"]) : chars;
        let cut = Math.ceil(clipped.length / 2);
        for (let d = 0; d < 5; d += 1) {
          const left = cut - d; const right = cut + d;
          if (left > 4 && "，。：、· ".includes(clipped[left - 1])) { cut = left; break; }
          if (right < clipped.length - 2 && "，。：、· ".includes(clipped[right - 1])) { cut = right; break; }
        }
        lines = [clipped.slice(0, cut).join(""), clipped.slice(cut).join("")];
      }
      const label = s("text", { x: r + 5, y: 4 });
      lines.forEach((line, i) => label.appendChild(s("tspan", { x: r + 5, dy: i === 0 ? 0 : "1.15em" }, line)));
      label.appendChild(s("title", {}, full));
      const pill = s("rect", { class: "dt-label-bg", rx: 6, ry: 6 });
      const tag = s("g", { class: "dt-label" }, pill, label);
      const g = s("g", {
        class: `dt-node type-${n.type}${n.is_hub ? " hub" : ""}${marked.has(n.id) ? " match" : ""}`,
        transform: `translate(${p.x.toFixed(1)} ${p.y.toFixed(1)})`,
        tabindex: "0", role: "button", "aria-label": `${n.type_label}：${n.label || n.text}`,
      }, s("circle", { class: "halo", r: r * 2.3 }), s("circle", { class: "core", r }), tag);
      g._pill = pill;
      g._node = n;
      nodeEls.set(n.id, g);
      nodeLayer.appendChild(g);
      g.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); ev.stopPropagation(); select(n); }
      });
    }

    let selected = null;
    function select(n) {
      selected = n.id;
      for (const [id, el] of nodeEls) el.classList.toggle("selected", id === selected);
      if (opts.onSelect) opts.onSelect(n);
    }

    function overlaps(a, b) {
      return a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;
    }

    function syncPills() {
      for (const el of nodeEls.values()) {
        const label = el.querySelector("text");
        const pill = el._pill;
        if (!label || !pill) continue;
        const lx = label.getAttribute("x");
        if (lx !== null) for (const t of label.querySelectorAll("tspan")) t.setAttribute("x", lx);
        let b;
        try { b = label.getBBox(); } catch (err) { continue; }
        if (!b.width) continue;
        pill.setAttribute("x", (b.x - 4).toFixed(1));
        pill.setAttribute("y", (b.y - 2).toFixed(1));
        pill.setAttribute("width", (b.width + 8).toFixed(1));
        pill.setAttribute("height", (b.height + 4).toFixed(1));
      }
    }

    function contentBounds() {
      let x0 = Infinity; let y0 = Infinity; let x1 = -Infinity; let y1 = -Infinity;
      for (const [id, p] of positions) {
        const el = nodeEls.get(id);
        const core = el && el.querySelector(".core");
        const rad = core ? Number(core.getAttribute("r")) || 8 : 8;
        x0 = Math.min(x0, p.x - rad); y0 = Math.min(y0, p.y - rad);
        x1 = Math.max(x1, p.x + rad); y1 = Math.max(y1, p.y + rad);
        const label = el && el.querySelector("text");
        if (!label) continue;
        const tag = el.querySelector(".dt-label") || label;
        const box = tag.getBoundingClientRect();
        const svgBox = svg.getBoundingClientRect();
        if (box.width && view.k && svgBox.width) {
          const lx0 = (box.left - svgBox.left - view.tx) / view.k;
          const ly0 = (box.top - svgBox.top - view.ty) / view.k;
          const lx1 = (box.right - svgBox.left - view.tx) / view.k;
          const ly1 = (box.bottom - svgBox.top - view.ty) / view.k;
          x0 = Math.min(x0, lx0 - 4); y0 = Math.min(y0, ly0 - 2);
          x1 = Math.max(x1, lx1 + 4); y1 = Math.max(y1, ly1 + 2);
        }
      }
      return { x0, y0, x1, y1 };
    }

    function screenRect(el) {
      const b = el.getBoundingClientRect();
      return { x0: b.left, y0: b.top, x1: b.right, y1: b.bottom };
    }

    function placeLabels() {
      const cores = [];
      for (const [id, el] of nodeEls) {
        const core = el.querySelector(".core");
        if (core) cores.push({ id, rect: screenRect(core) });
      }
      const placed = [];
      const order = [...nodeEls.entries()].sort((a, b) => {
        const ah = a[1].classList.contains("hub") ? 0 : 1;
        const bh = b[1].classList.contains("hub") ? 0 : 1;
        return ah - bh;
      });
      for (const [id, el] of order) {
        const label = el.querySelector("text");
        if (!label) continue;
        const core = el.querySelector(".core");
        const rad = core ? Number(core.getAttribute("r")) || 8 : 8;
        const gap = rad + 5;
        let lh = 14;
        try { lh = label.getBBox().height || 14; } catch (err) { /* keep default */ }
        const beside = [
          { x: gap, y: 4, anchor: "start" },
          { x: -gap, y: 4, anchor: "end" },
        ];
        const stacked = [
          { x: 0, y: rad + lh * 0.75 + 4, anchor: "middle" },
          { x: 0, y: -(rad + 6), anchor: "middle" },
        ];
        const candidates = (view.w < 480 ? stacked.concat(beside) : beside.concat(stacked)).concat([
          { x: gap, y: rad + lh * 0.7 + 2, anchor: "start" },
          { x: -gap, y: rad + lh * 0.7 + 2, anchor: "end" },
        ]);
        let best = null;
        let bestScore = Infinity;
        for (const c of candidates) {
          label.setAttribute("x", c.x.toFixed(1));
          label.setAttribute("y", c.y.toFixed(1));
          label.setAttribute("text-anchor", c.anchor);
          const lx = label.getAttribute("x");
          for (const t of label.querySelectorAll("tspan")) t.setAttribute("x", lx);
          const rect = screenRect(label);
          let score = 0;
          for (const other of cores) {
            if (other.id !== id && overlaps(rect, other.rect)) score += 2;
          }
          for (const q of placed) if (overlaps(rect, q)) score += 3;
          if (score < bestScore) { bestScore = score; best = c; }
          if (score === 0) break;
        }
        label.setAttribute("x", best.x.toFixed(1));
        label.setAttribute("y", best.y.toFixed(1));
        label.setAttribute("text-anchor", best.anchor);
        for (const t of label.querySelectorAll("tspan")) t.setAttribute("x", best.x.toFixed(1));
        placed.push(screenRect(label));
      }
    }

    function scaleLabels() {
      const k = view.k || 1;
      const font = view.w < 480 ? 14 : 11;
      const target = view.w < 480 ? 12.5 : 11;
      const f = 1;
      for (const el of nodeEls.values()) {
        const tag = el.querySelector(".dt-label");
        if (!tag) continue;
        if (f <= 1.02) tag.removeAttribute("transform");
        else tag.setAttribute("transform", `scale(${f.toFixed(3)})`);
      }
    }

    function apply() {
      world.setAttribute("transform", `translate(${view.tx.toFixed(1)} ${view.ty.toFixed(1)}) scale(${view.k.toFixed(3)})`);
      scaleLabels();
      root.classList.toggle("zoomed", view.k >= 1.35 || Boolean(opts.mini));
    }

    function drawField() {
      field.replaceChildren();
      let seed = 7;
      const rand = () => { seed = (seed * 1664525 + 1013904223) % 4294967296; return seed / 4294967296; };
      for (let i = 0; i < 70; i += 1) {
        field.appendChild(s("circle", { cx: (rand() * view.w).toFixed(1), cy: (rand() * view.h).toFixed(1), r: (0.4 + rand() * 1.1).toFixed(2), opacity: (0.25 + rand() * 0.6).toFixed(2) }));
      }
    }

    function measure() {
      const rect = svg.getBoundingClientRect();
      if (rect.width > 20 && rect.height > 20 && (Math.abs(rect.width - view.w) > 1 || Math.abs(rect.height - view.h) > 1)) {
        view.w = rect.width; view.h = rect.height;
        svg.setAttribute("viewBox", `0 0 ${view.w} ${view.h}`);
        drawField();
        return true;
      }
      return false;
    }

    function wrapLabel(full, perLine) {
      const chars = [...String(full || "")];
      if (chars.length <= perLine) return [String(full || "")];
      const clipped = chars.length > perLine * 2 ? chars.slice(0, perLine * 2 - 1).concat(["…"]) : chars;
      let cut = Math.ceil(clipped.length / 2);
      for (let d = 0; d < 5; d += 1) {
        const left = cut - d; const right = cut + d;
        if (left > 3 && "，。：、· ".includes(clipped[left - 1])) { cut = left; break; }
        if (right < clipped.length - 2 && "，。：、· ".includes(clipped[right - 1])) { cut = right; break; }
      }
      return [clipped.slice(0, cut).join(""), clipped.slice(cut).join("")];
    }

    function reflowLabels() {
      const perLine = view.w < 480 ? 8 : 16;
      for (const el of nodeEls.values()) {
        const label = el.querySelector("text");
        const n = el._node;
        if (!label || !n) continue;
        const lines = wrapLabel(n.label || n.text || "", perLine);
        const title = label.querySelector("title");
        const x = label.getAttribute("x") || "0";
        label.replaceChildren();
        lines.forEach((line, i) => label.appendChild(s("tspan", { x, dy: i === 0 ? 0 : "1.15em" }, line)));
        if (title) label.appendChild(title);
        else label.appendChild(s("title", {}, String(n.label || n.text || "")));
      }
    }

    function fit() {
      if (!nodes.length) return;
      measure();
      reflowLabels();
      // Two passes: labels are placed for the current scale, then the view is refit around nodes + labels.
      for (let pass = 0; pass < 2; pass += 1) {
        const { x0, y0, x1, y1 } = contentBounds();
        const pad = view.w < 480 ? 40 : 52;
        const bw = Math.max(x1 - x0, 1);
        const bh = Math.max(y1 - y0, 1);
        view.k = Math.max(0.2, Math.min((view.w - pad * 2) / bw, (view.h - pad * 2) / bh, opts.mini ? 1.3 : 1.6));
        view.tx = view.w / 2 - ((x0 + x1) / 2) * view.k;
        view.ty = view.h / 2 - ((y0 + y1) / 2) * view.k;
        apply();
        placeLabels();
        keepLabelsInside();
        separateLabels();
        syncTspans();
        placeLabels();
        syncTspans();
        syncPills();
      }
      const { x0, y0, x1, y1 } = contentBounds();
      const pad = view.w < 480 ? 40 : 52;
      const bw = Math.max(x1 - x0, 1);
      const bh = Math.max(y1 - y0, 1);
      view.k = Math.max(0.2, Math.min((view.w - pad * 2) / bw, (view.h - pad * 2) / bh, opts.mini ? 1.3 : 1.6));
      view.tx = view.w / 2 - ((x0 + x1) / 2) * view.k;
      view.ty = view.h / 2 - ((y0 + y1) / 2) * view.k;
      apply();
      syncPills();
    }

    function separateLabels() {
      if (!view.k) return;
      const labels = [...nodeEls.entries()].map(([id, el]) => ({ id, el, label: el.querySelector("text") })).filter((x) => x.label);
      const hit = (a, b) => a.left < b.right - 1 && a.right > b.left + 1 && a.top < b.bottom - 1 && a.bottom > b.top + 1;
      for (let pass = 0; pass < 4; pass += 1) {
        let moved = false;
        for (let i = 0; i < labels.length; i += 1) {
          for (let j = i + 1; j < labels.length; j += 1) {
            const a = labels[i].label.getBoundingClientRect();
            const b = labels[j].label.getBoundingClientRect();
            if (!hit(a, b)) continue;
            const target = labels[j];
            const core = target.el.querySelector(".core");
            const rad = core ? Number(core.getAttribute("r")) || 8 : 8;
            const y = Number(target.label.getAttribute("y")) || 4;
            target.label.setAttribute("y", (Math.max(y, rad + 4) + (b.height / view.k) + 3).toFixed(1));
            moved = true;
          }
        }
        if (!moved) break;
      }
      keepLabelsInside();
    }

    function syncTspans() {
      for (const el of nodeEls.values()) {
        const label = el.querySelector("text");
        if (!label) continue;
        const x = label.getAttribute("x") || "0";
        for (const t of label.querySelectorAll("tspan")) t.setAttribute("x", x);
      }
    }

    function keepLabelsInside() {
      const margin = 8;
      const svgBox = svg.getBoundingClientRect();
      if (!svgBox.width || !view.k) return;
      for (const [id, el] of nodeEls) {
        const label = el.querySelector("text");
        if (!label) continue;
        const core = el.querySelector(".core");
        const rad = core ? Number(core.getAttribute("r")) || 8 : 8;
        const gap = rad + 5;
        const sides = [
          { x: gap, y: 4, anchor: "start" },
          { x: -gap, y: 4, anchor: "end" },
          { x: 0, y: rad + 16, anchor: "middle" },
          { x: 0, y: -(rad + 6), anchor: "middle" },
        ];
        const fits = () => {
          const box = label.getBoundingClientRect();
          return box.left >= svgBox.left + margin && box.right <= svgBox.right - margin
            && box.top >= svgBox.top + margin && box.bottom <= svgBox.bottom - margin;
        };
        if (fits()) continue;
        let placed = false;
        for (const side of sides) {
          label.setAttribute("x", side.x.toFixed(1));
          label.setAttribute("y", side.y.toFixed(1));
          label.setAttribute("text-anchor", side.anchor);
          if (fits()) { placed = true; break; }
        }
        if (placed) continue;
        label.setAttribute("y", (rad + 16).toFixed(1));
        label.setAttribute("text-anchor", "middle");
        let x = 0;
        label.setAttribute("x", "0");
        for (let i = 0; i < 3; i += 1) {
          const box = label.getBoundingClientRect();
          let dx = 0;
          if (box.left < svgBox.left + margin) dx = (svgBox.left + margin) - box.left;
          else if (box.right > svgBox.right - margin) dx = (svgBox.right - margin) - box.right;
          if (!dx) break;
          x += dx / view.k;
          label.setAttribute("x", x.toFixed(1));
        }
      }
    }

    function zoomAt(clientX, clientY, factor) {
      const rect = svg.getBoundingClientRect();
      const px = clientX - rect.left;
      const py = clientY - rect.top;
      const k = Math.max(0.2, Math.min(5, view.k * factor));
      view.tx = px - (px - view.tx) * (k / view.k);
      view.ty = py - (py - view.ty) * (k / view.k);
      view.k = k;
      apply();
    }

    function zoomBy(factor) {
      const rect = svg.getBoundingClientRect();
      zoomAt(rect.left + view.w / 2, rect.top + view.h / 2, factor);
    }

    function centerOn(id) {
      const p = positions.get(id);
      if (!p) return;
      view.k = Math.max(view.k, 1.4);
      view.tx = view.w / 2 - p.x * view.k;
      view.ty = view.h / 2 - p.y * view.k;
      apply();
    }

    function mark(ids) {
      const set = ids ? new Set(ids) : null;
      root.classList.toggle("searching", Boolean(set && set.size));
      for (const [id, el] of nodeEls) el.classList.toggle("match", Boolean(set && set.has(id)));
    }

    // pointer gestures: one pointer pans, two pointers pinch
    const pointers = new Map();
    let gesture = null;
    svg.addEventListener("pointerdown", (ev) => {
      pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      if (svg.setPointerCapture) { try { svg.setPointerCapture(ev.pointerId); } catch (err) { /* synthetic pointer */ } }
      gesture = { moved: pointers.size > 1, target: ev.target, x: ev.clientX, y: ev.clientY, dist: 0 };
      if (pointers.size === 2) { const [a, b] = [...pointers.values()]; gesture.dist = Math.hypot(a.x - b.x, a.y - b.y); }
    });
    svg.addEventListener("pointermove", (ev) => {
      if (!pointers.has(ev.pointerId) || !gesture) return;
      const before = pointers.get(ev.pointerId);
      pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const dist = Math.hypot(a.x - b.x, a.y - b.y);
        if (gesture.dist > 0 && dist > 0) zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, dist / gesture.dist);
        gesture.dist = dist; gesture.moved = true;
        return;
      }
      if (Math.hypot(ev.clientX - gesture.x, ev.clientY - gesture.y) > 4) gesture.moved = true;
      if (gesture.moved) { view.tx += ev.clientX - before.x; view.ty += ev.clientY - before.y; apply(); }
    });
    const release = (ev) => {
      if (!pointers.has(ev.pointerId)) return;
      const tapped = gesture && !gesture.moved && pointers.size === 1 && ev.type === "pointerup";
      const target = gesture ? gesture.target : null;
      pointers.delete(ev.pointerId);
      if (!pointers.size) gesture = null; else if (gesture) gesture.dist = 0;
      if (tapped && target && target.closest) {
        const g = target.closest(".dt-node");
        if (g && g._node) select(g._node);
      }
    };
    svg.addEventListener("pointerup", release);
    svg.addEventListener("pointercancel", release);
    svg.addEventListener("wheel", (ev) => { ev.preventDefault(); zoomAt(ev.clientX, ev.clientY, ev.deltaY < 0 ? 1.15 : 1 / 1.15); }, { passive: false });
    root.addEventListener("keydown", (ev) => {
      if (ev.target !== root) return;
      const step = 40;
      const moves = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
      if (moves[ev.key]) { ev.preventDefault(); view.tx += moves[ev.key][0]; view.ty += moves[ev.key][1]; apply(); }
      else if (ev.key === "+" || ev.key === "=") { ev.preventDefault(); zoomBy(1.2); }
      else if (ev.key === "-") { ev.preventDefault(); zoomBy(1 / 1.2); }
      else if (ev.key === "0") { ev.preventDefault(); fit(); }
    });

    if (!opts.mini) {
      const tool = (label, text, fn) => h("button", { text, attrs: { type: "button", "aria-label": label, title: label }, on: { click: fn } });
      root.append(
        h("div", { class: "dt-tools" }, tool("放大", "+", () => zoomBy(1.25)), tool("缩小", "−", () => zoomBy(1 / 1.25)), tool("回到全景", "◎", fit)));
      root.legend = buildLegend();
    }

    drawField();
    fit();
    if (typeof ResizeObserver === "function") {
      let first = true;
      new ResizeObserver(() => { if (measure() || first) { first = false; fit(); } }).observe(root);
    } else if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => { if (measure()) fit(); });
    }
    apply();
    return { el: root, centerOn, mark, fit, zoomBy, select: (id) => { const n = nodes.find((x) => x.id === id); if (n) select(n); }, nodeEls, positions };
  }

  // ---- data from the Track 1 backend ------------------------------------------------------------

  const SPEAKERS = { user: "你", assistant: "助手", tool: "工具" };
  const KINDS = { project: ["project", "项目"], knowledge: ["knowledge", "知识"], idea: ["inspiration", "灵感"] };
  const speakerLabel = (speaker) => SPEAKERS[speaker] || "未知";
  const firstEvidence = (item) => (item.evidence && item.evidence[0]) || null;
  const groupKey = (item) => { const ev = firstEvidence(item); return (ev && ev.session_id) || "none"; };
  const stale = (token) => token !== state.token;
  const goProject = (id) => { location.hash = `#project/${enc(id)}`; };
  const invalidate = () => { state.model = null; };

  /** Items grouped by the conversation they came from. A project item names its group; otherwise the conversation title does. */
  async function loadModel() {
    const [projects, knowledge, ideas, pending, accepted] = await Promise.all([
      api("/projects"), api("/knowledge"), api("/ideas"),
      api("/suggestions?status=pending"), api("/suggestions?status=accepted"),
    ]);
    const lists = await Promise.all(knowledge.slice(0, 300).map((k) => api(`/links?id=${enc(k.item_id)}`)));
    const links = new Map();
    for (const link of lists.flat()) links.set(link.link_id, link);
    const items = [...projects, ...knowledge, ...ideas];
    const groups = new Map();
    for (const item of items) {
      const key = groupKey(item);
      if (!groups.has(key)) groups.set(key, { key, title: "", project: null, items: [] });
      const g = groups.get(key);
      g.items.push(item);
      if (item.kind === "project" && !g.project) g.project = item;
      const ev = firstEvidence(item);
      if (ev && ev.title && !g.title) g.title = ev.title;
    }
    for (const g of groups.values()) g.label = g.project ? g.project.title : g.title || "未归类";
    return { items, byId: new Map(items.map((i) => [i.item_id, i])), groups, pending, accepted, links: [...links.values()] };
  }

  async function getModel() {
    if (!state.model) state.model = await loadModel();
    return state.model;
  }

  const inScope = (model, item) => !state.scope || groupKey(item) === state.scope;
  const scopedPending = (model) => model.pending.filter((s) => inScope(model, s.knowledge) || inScope(model, s.target));

  /** Star map nodes and edges. keys limits the map to some conversation groups. */
  function buildGraph(model, keys) {
    const nodes = [];
    const edges = [];
    const linked = new Map();
    for (const l of model.links) for (const id of [l.knowledge_id, l.target_id]) linked.set(id, (linked.get(id) || 0) + 1);
    for (const g of model.groups.values()) {
      if (keys && !keys.has(g.key)) continue;
      const hubId = g.project ? g.project.item_id : `group:${g.key}`;
      if (!g.project) nodes.push({ id: hubId, type: "project", type_label: "项目", label: g.label, text: g.label, project_id: g.key, is_hub: true, virtual: true });
      for (const item of g.items) {
        const [type, typeLabel] = KINDS[item.kind];
        const hub = Boolean(g.project) && item.item_id === g.project.item_id;
        nodes.push({ id: item.item_id, type, type_label: typeLabel, label: item.title, text: item.title, project_id: g.key, is_hub: hub, confirmed_links: linked.get(item.item_id) || 0, item });
        if (!hub) edges.push({ source: hubId, target: item.item_id, kind: "member" });
      }
    }
    const ids = new Set(nodes.map((n) => n.id));
    for (const s of model.pending) {
      if (ids.has(s.knowledge_id) && ids.has(s.target_id)) edges.push({ source: s.knowledge_id, target: s.target_id, kind: "suggested", reason: s.reason });
    }
    for (const l of model.links) {
      if (ids.has(l.knowledge_id) && ids.has(l.target_id)) edges.push({ source: l.knowledge_id, target: l.target_id, kind: "confirmed", reason: l.method });
    }
    return { nodes, edges };
  }

  // ---- shared renderers (pure: data in, element out) ------------------------------------

  /** Who said it, when, and where it came from, in plain words. */
  function provenanceLine(ev) {
    const where = [];
    if (ev.source) where.push(`来自 ${sourceLabel(ev.source)}`);
    if (ev.title) where.push(`对话「${ev.title}」`);
    return h("p", { class: "dt-meta" },
      h("span", { class: "dt-who", text: `${speakerLabel(ev.speaker)}说` }),
      ` · ${fmtDate(ev.date)}` + (where.length ? ` · ${where.join(" · ")}` : ""));
  }

  const evidenceBlock = (ev) => [h("p", { class: "dt-quote", text: ev.quote }), provenanceLine(ev)];
  const kindBadge = (item) => typeBadge(KINDS[item.kind][0], KINDS[item.kind][1]);

  function itemCard(item, opts) {
    const o = opts || {};
    const parts = [
      h("div", { class: "dt-row" }, kindBadge(item), h("strong", { text: item.title })),
    ];
    if (item.summary && item.summary !== item.title) parts.push(h("p", { class: "dt-text", text: item.summary }));
    if (item.kind === "knowledge" && item.method) parts.push(h("p", { class: "dt-method", text: `这里写下的做法：${o.method || item.method}` }));
    if (item.kind !== "knowledge" && item.next_step) parts.push(h("p", { class: "dt-text", text: `下一步：${item.next_step}` }));
    for (const ev of (item.evidence || []).slice(0, o.evidence || 2)) parts.push(...evidenceBlock(ev));
    if (!(item.evidence || []).length) parts.push(h("p", { class: "dt-meta", text: "没有找到原话。" }));
    return h("article", { class: "dt-card" }, parts);
  }

  function suggestionCard(s, onPick, current) {
    return h("button", { class: "dt-card dt-pick dt-suggest", attrs: { type: "button", "aria-current": current ? "true" : null }, on: { click: () => onPick(s) } },
      h("p", { class: "dt-reason", text: s.reason }),
      h("div", { class: "dt-row" }, kindBadge(s.knowledge), kindBadge(s.target),
        h("span", { class: "dt-meta", text: `「${s.knowledge.title}」可以试试用在「${s.target.title}」` })));
  }

  function suggestionDetail(s, model, hooks) {
    const box = h("div", { class: "dt-page" });
    const mapHost = h("div", { class: "dt-mini-host" });
    const note = h("div", { attrs: { "aria-live": "polite" } });
    const actions = h("div", { class: "dt-actions" });
    const keys = new Set([groupKey(s.knowledge), groupKey(s.target)]);
    const graph = buildGraph(model, keys);
    mapHost.replaceChildren(createStarMap({ nodes: graph.nodes, edges: graph.edges, mini: true, marked: new Set([s.knowledge_id, s.target_id]) }).el);
    const lock = (on) => { for (const b of actions.querySelectorAll("button")) b.disabled = on; };
    const decide = async (action) => {
      lock(true);
      try {
        await api(`/suggestions/${enc(s.suggestion_id)}/${action}`, { method: "POST", body: {} });
      } catch (err) { lock(false); toast(err.message, true); return; }
      invalidate();
      await refreshShell();
      if (action === "accept") { toast("已接受，带你去看看这个项目"); hooks.accepted(s.target_id); return; }
      actions.replaceChildren();
      note.replaceChildren(h("p", { class: "dt-success", text: "已忽略，这条发现之后不会再出现。" }),
        hooks.next ? h("button", { class: "dt-btn", text: "看下一条", attrs: { type: "button" }, on: { click: hooks.next } }) : null);
      hooks.dismissed(s);
      toast("已忽略");
    };
    if (s.status === "pending") {
      actions.append(
        h("button", { class: "dt-btn primary", text: "接受", attrs: { type: "button" }, on: { click: () => decide("accept") } }),
        h("button", { class: "dt-btn", text: "忽略", attrs: { type: "button" }, on: { click: () => decide("dismiss") } }));
    } else if (s.status === "accepted") {
      note.append(h("p", { class: "dt-success", text: "这条连接你已经接受过了。" }),
        h("button", { class: "dt-btn", text: "去项目里看看", attrs: { type: "button" }, on: { click: () => hooks.accepted(s.target_id) } }));
    } else {
      note.append(h("p", { class: "dt-success", text: "这条发现已被忽略。" }));
    }
    box.append(mapHost, h("p", { class: "dt-reason", text: s.reason }),
      h("div", { class: "dt-pair" }, itemCard(s.knowledge, { evidence: 1 }), itemCard(s.target, { evidence: 1 })), actions, note);
    return box;
  }

  function itemDetail(node, model, handlers) {
    const item = node.item;
    if (!item) {
      return h("div", { class: "dt-page" },
        h("div", { class: "dt-row" }, typeBadge("project", "项目"), h("strong", { text: node.label })),
        h("p", { class: "dt-meta", text: "这些记录来自同一段对话，所以放在一起。" }));
    }
    const parts = [itemCard(item, { evidence: 3 })];
    const mine = model.links.filter((l) => l.knowledge_id === item.item_id || l.target_id === item.item_id);
    if (mine.length) {
      parts.push(h("h3", { class: "dt-section-title", text: "已接受的连接" }));
      for (const l of mine) {
        const other = model.byId.get(l.knowledge_id === item.item_id ? l.target_id : l.knowledge_id);
        if (other) parts.push(h("p", { class: "dt-text", text: other.title }), h("p", { class: "dt-meta", text: `做法：${l.method}` }));
      }
    }
    const open = model.pending.filter((s) => s.knowledge_id === item.item_id || s.target_id === item.item_id);
    if (open.length) {
      parts.push(h("h3", { class: "dt-section-title", text: "等你看看的发现" }));
      for (const s of open) {
        parts.push(h("p", { class: "dt-meta", text: s.reason }),
          h("button", { class: "dt-btn small", text: "去看看", attrs: { type: "button" }, on: { click: () => handlers.openSuggestion(s.suggestion_id) } }));
      }
    }
    if (item.kind !== "knowledge") {
      parts.push(h("a", { class: "dt-btn small", text: "打开项目页", attrs: { href: `#project/${enc(item.item_id)}` } }));
    }
    return h("div", { class: "dt-page" }, parts);
  }

  // ---- views -----------------------------------------------------------------------------

  function degradedBanner() {
    const st = state.status;
    if (!st || !st.unorganized_count) return null;
    return h("div", { class: "dt-degraded", attrs: { role: "status" } },
      h("p", { text: DEGRADED_TEXT }),
      h("a", { class: "dt-btn small", text: "看看哪些记录还没整理", attrs: { href: "#pending" } }));
  }

  function dreaming() {
    return h("div", { class: "dt-dreaming", attrs: { role: "img", "aria-label": "食梦貘正在读取你的对话" } },
      h("span", { class: "f1" }), h("span", { class: "f2" }));
  }

  /** One organize run. The backend answers pending_model when no local model is available. */
  async function organizeNow() {
    if (state.organizing) return null;
    state.organizing = true;
    try {
      const run = await api("/dream/run", { method: "POST", body: {} });
      invalidate();
      await refreshShell();
      return run;
    } finally { state.organizing = false; }
  }

  /** Fire and forget after an import or a demo switch. Never blocks the screen. */
  function autoOrganize() {
    const st = state.status;
    if (!st || !st.unorganized_count || !st.model_status || !st.model_status.available) return;
    organizeNow().then((run) => {
      if (run && run.status === "succeeded") toast("食梦貘整理好了");
      if (run && !drawer && state.route.view !== "import") render();
    }).catch(() => { /* leaves the records pending */ });
  }

  /** Show the backend guide in Chinese. File paths stay exactly as the backend gives them. */
  function guideText(key, raw) {
    const text = String(raw || "");
    const path = (value) => {
      const code = h("code", { class: "dt-path" });
      const parts = String(value).split(/(?<=\/)/);
      parts.forEach((part) => {
        code.append(part);
        if (part.endsWith("/")) code.append(h("wbr"));
      });
      return code;
    };
    if (key === "chatgpt") {
      const m = text.match(/conversations\.json/);
      return h("p", {}, "打开「设置 > 数据管理 > 导出数据」，解压下载的压缩包，然后选择其中的 ", path(m ? m[0] : "conversations.json"), h("span", { class: "dt-nowrap", text: "。" }));
    }
    if (key === "claude_code" || key === "codex") {
      const where = key === "claude_code" ? "Claude Code 的对话记录在本机的 " : "Codex 的对话记录在本机的 ";
      return h("p", {}, where, path(text.trim()), "。");
    }
    if (key === "privacy") {
      return h("p", { text: "只有你亲手选中的文件才会被读取。DreamTapir 食梦貘不会扫描你的磁盘。" });
    }
    return h("p", { text });
  }

  /** Where to find the files, in plain words, straight from the backend. */
  function fileGuide() {
    const box = h("div", { class: "dt-help" });
    const titles = [["chatgpt", "ChatGPT"], ["claude_code", "Claude Code"], ["codex", "Codex"], ["privacy", "隐私"]];
    api("/import/guide").then((data) => {
      box.replaceChildren(...titles.filter(([k]) => data[k]).map(([k, t]) => h("div", { class: "dt-card" }, h("h3", { text: t }), guideText(k, data[k]))));
    }).catch((err) => box.replaceChildren(h("p", { class: "dt-error", text: err.message })));
    return box;
  }

  function previewLines(p) {
    const lines = [];
    for (const f of p.files) {
      lines.push(f.error
        ? h("p", { class: "dt-error", text: `「${f.filename}」${f.error}` })
        : h("p", { class: "dt-text", text: `「${f.filename}」：${f.format}，${f.sessions} 组对话，${f.messages} 条消息` }));
    }
    lines.push(h("p", { class: "dt-success", text: `可以新记下 ${p.new_count} 条` + (p.duplicate_count ? `，${p.duplicate_count} 条之前已经有了` : "") + "。" }));
    if (p.redaction_count) {
      lines.push(h("p", { class: "dt-meta", text: `其中 ${p.redaction_count} 处疑似密码或密钥，导入时会自动遮住。` }));
      for (const r of p.redactions.slice(0, 5)) lines.push(h("p", { class: "dt-meta", text: `${r.filename} 第 ${r.index + 1} 段：${r.preview}` }));
    }
    return lines;
  }

  /** Pick files, look at a read-only preview, then commit. onDone runs after a commit. */
  function importPanel(onDone) {
    const log = h("div", { class: "dt-import-log", attrs: { "aria-live": "polite" } });
    const input = h("input", { attrs: { type: "file", multiple: true, accept: ".json,.jsonl,.md,.txt", "aria-label": "选择要导入的对话文件" } });
    const drop = h("div", { class: "dt-drop" },
      h("strong", { text: "选两个对话文件，先看预览，再确认导入" }),
      input,
      h("p", { class: "dt-meta", text: "文件只在这台电脑上读取，不需要任何账号或密钥，也不用先建项目或打标签。" }));
    let busy = false;
    const read = async (files) => {
      const out = [];
      for (const file of files) {
        if (file.size > MAX_UPLOAD) throw new Error(`「${file.name}」太大了，单个文件请小于 ${MAX_UPLOAD / 1024 / 1024} MB`);
        out.push({ filename: file.name, content: await file.text() });
      }
      return out;
    };
    const commit = async (body) => {
      busy = true;
      log.replaceChildren(dreaming(), h("p", { class: "dt-muted", text: "食梦貘正在读你的对话…" }));
      try {
        const res = await api("/import/commit", { method: "POST", body });
        invalidate();
        await refreshShell();
        log.replaceChildren(h("p", { class: "dt-success", text: `导入好了：新记下 ${res.imported_count} 条` + (res.skipped_duplicates ? `，${res.skipped_duplicates} 条之前已经有了` : "") + "。" }),
          res.unorganized_count ? h("p", { class: "dt-meta", text: `${res.unorganized_count} 条记录等待整理。` }) : null,
          h("button", { class: "dt-btn primary big", text: "去看看食梦貘发现了什么", attrs: { type: "button" }, on: { click: () => onDone(res) } }));
        autoOrganize();
      } catch (err) { log.replaceChildren(h("p", { class: "dt-error", text: `没能导入：${err.message}` })); }
      busy = false;
    };
    const preview = async (files) => {
      if (busy || !files.length) return;
      busy = true;
      log.replaceChildren(h("p", { class: "dt-muted", text: "正在预览…" }));
      try {
        const body = { files: await read(files) };
        const p = await api("/import/preview", { method: "POST", body });
        const ok = p.files.some((f) => !f.error) && p.new_count > 0;
        const go = h("button", { class: "dt-btn primary", text: "确认导入", attrs: { type: "button", disabled: ok ? null : "" }, on: { click: () => { go.disabled = true; busy = false; commit(body); } } });
        log.replaceChildren(...previewLines(p), h("div", { class: "dt-actions" }, go));
      } catch (err) { log.replaceChildren(h("p", { class: "dt-error", text: err.message })); }
      input.value = "";
      busy = false;
    };
    input.addEventListener("change", () => preview([...input.files]));
    for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (ev) => { ev.preventDefault(); drop.classList.add("over"); });
    for (const type of ["dragleave", "drop"]) drop.addEventListener(type, (ev) => { ev.preventDefault(); drop.classList.remove("over"); });
    drop.addEventListener("drop", (ev) => preview([...(ev.dataTransfer ? ev.dataTransfer.files : [])]));
    return h("div", { class: "dt-page" }, drop, log);
  }

  async function viewImport(token) {
    if (stale(token)) return;
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "导入对话" }),
      h("p", { class: "dt-lede", text: isDemo() ? "示例模式里导入的文件只会放进示例空间。" : "把你和 AI 聊过的记录交给食梦貘，它会自己整理，不用先建任何东西。" }),
      importPanel(() => { location.hash = "#home"; }),
      h("h2", { class: "dt-section-title", text: "文件去哪里拿" }), fileGuide()));
  }

  async function switchMode(mode, reset) {
    try {
      state.status = await api(reset ? "/workspace/demo/reset" : "/workspace/mode", { method: "POST", body: reset ? {} : { mode } });
      invalidate();
      state.scope = "";
      await refreshShell();
      toast(mode === "demo" ? "已进入示例" : "已回到你的记忆");
      location.hash = "#home";
      await render();
      if (mode === "demo") autoOrganize();
    } catch (err) { toast(err.message, true); }
  }

  function viewFirstOpen() {
    const guide = h("div", { class: "dt-page", attrs: { hidden: true } });
    const open = () => {
      if (guide.hasAttribute("hidden")) {
        guide.removeAttribute("hidden");
        guide.replaceChildren(h("h2", { class: "dt-section-title", text: "导入对话" }), importPanel(() => { location.hash = "#home"; }));
      }
      guide.scrollIntoView({ behavior: "smooth", block: "start" });
    };
    const entry = (label, hint, primary, fn) => h("div", { class: "dt-entry" },
      h("button", { class: "dt-btn big" + (primary ? " primary" : ""), text: label, attrs: { type: "button" }, on: { click: fn } }),
      h("small", { text: hint }));
    mainEl.replaceChildren(h("div", { class: "dt-page" },
      h("section", { class: "dt-first" }, h("div", { class: "dt-first-card" },
        h("h1", { text: "把聊过的话交给食梦貘" }),
        h("p", { class: "dt-lede", text: "导入你和 AI 的对话，它会替你收好零散的念头，再告诉你哪里可以互相借鉴。" }),
        h("div", { class: "dt-actions" },
          entry("导入对话", "从 ChatGPT、Claude Code、Codex 导出的文件", true, open),
          entry("试用示例", "先看一个现成的例子，不会动你的记忆", false, () => switchMode("demo"))))),
      h("h2", { class: "dt-section-title", text: "文件去哪里拿" }), fileGuide(), guide));
  }

  // ---- home ----------------------------------------------------------------------------------

  async function viewHome(token) {
    if (state.status && state.status.is_empty && !isDemo()) { viewFirstOpen(); return; }
    const model = await getModel();
    if (stale(token)) return;
    const pending = scopedPending(model);
    const tile = (n, label, hash) => h("a", { class: "dt-card dt-count", attrs: { href: hash } }, h("strong", { text: n }), h("span", { text: label }));
    const kinds = (kind) => model.items.filter((i) => i.kind === kind && inScope(model, i)).length;
    const page = h("div", { class: "dt-page" });
    page.append(h("section", { class: "dt-hero" },
      h("div", {}, h("h1", { text: "欢迎回来" }), h("p", { text: "你之前随口说过的话、一闪而过的点子，食梦貘都替你收着了。来看看它们之间悄悄长出了什么联系。" })),
      h("div", { class: "dt-hero-art", attrs: { "aria-hidden": "true" } })));
    const banner = degradedBanner();
    if (banner) page.append(banner);
    page.append(h("section", {}, h("h2", { class: "dt-section-title", text: "食梦貘发现了" }),
      pending.length
        ? h("div", { class: "dt-grid" }, pending.slice(0, 3).map((s) => suggestionCard(s, (x) => { location.hash = `#discover/${enc(x.suggestion_id)}`; })))
        : h("p", { class: "dt-muted", text: "暂时没有新的发现，等你记下更多想法，食梦貘会继续留意。" })));
    page.append(h("section", { class: "dt-counts", attrs: { "aria-label": "数量一览" } },
      tile(kinds("knowledge"), "知识", "#library"), tile(kinds("idea"), "灵感", "#library"), tile(kinds("project"), "项目", "#projects"),
      tile(model.links.length, "已接受的连接", "#review"), tile(pending.length, "待看发现", "#discover")));
    const recent = model.links.slice(-3).reverse();
    page.append(h("section", {}, h("h2", { class: "dt-section-title", text: "最近接受的连接" }),
      recent.length
        ? h("div", { class: "dt-grid" }, recent.map((l) => {
          const k = model.byId.get(l.knowledge_id);
          const t = model.byId.get(l.target_id);
          return h("div", { class: "dt-card" }, h("strong", { text: `${k ? k.title : ""} ⇄ ${t ? t.title : ""}` }), h("p", { class: "dt-meta", text: `做法：${l.method}` }), h("p", { class: "dt-meta", text: `接受于 ${fmtDate(l.created_at)}` }));
        }))
        : h("p", { class: "dt-muted", text: "你还没有接受过连接。到「发现」里看看第一条吧。" })));
    const goals = model.items.filter((i) => i.kind !== "knowledge" && inScope(model, i));
    page.append(h("section", {}, h("h2", { class: "dt-section-title", text: "各个项目的下一步" }),
      goals.length
        ? h("div", { class: "dt-grid" }, goals.map((p) => h("div", { class: "dt-card" }, h("strong", { text: p.title }),
          p.next_step ? h("p", { class: "dt-text", text: p.next_step }) : h("p", { class: "dt-muted", text: "还没有写下一步。" }),
          h("a", { text: "去项目页修改", attrs: { href: `#project/${enc(p.item_id)}` } }))))
        : emptyState("还没有项目", "对话整理好以后，项目会出现在这里。")));
    mainEl.replaceChildren(page);
  }

  // ---- records that are not organized yet ------------------------------------------------

  function episodeCard(e) {
    return h("div", { class: "dt-card" }, h("p", { class: "dt-quote", text: e.content }), provenanceLine(e));
  }

  async function viewPending(token) {
    const [episodes, run] = await Promise.all([api("/episodes?organized=false&limit=1000"), api("/dream/status")]);
    if (stale(token)) return;
    const results = h("div", { class: "dt-grid", attrs: { "aria-live": "polite" } });
    const input = h("input", { attrs: { type: "search", placeholder: "搜索原话，例如一个词", "aria-label": "搜索原话", autocomplete: "off" } });
    let timer = null;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = input.value.trim();
        if (!q) { results.replaceChildren(); return; }
        try {
          const res = await api(`/search?q=${enc(q)}`);
          if (stale(token) || input.value.trim() !== q) return;
          const cards = [...res.episodes.map(episodeCard), ...res.items.map((i) => itemCard(i))];
          results.replaceChildren(...(cards.length ? cards : [h("p", { class: "dt-muted", text: "没有找到包含这个词的原话。" })]));
        } catch (err) { results.replaceChildren(h("p", { class: "dt-error", text: err.message })); }
      }, 250);
    });
    const st = state.status;
    const ms = (st && st.model_status) || run.model_status || {};
    const why = ms.available
      ? "这些记录已经收好，整理后会归纳成知识、项目和灵感。"
      : `${ms.reason || "暂时没有可用的整理工具"}。不影响你查看和搜索原话。`;
    const byTitle = new Map();
    for (const e of episodes) {
      const key = e.title || e.session_id;
      if (!byTitle.has(key)) byTitle.set(key, []);
      byTitle.get(key).push(e);
    }
    const note = h("p", { class: "dt-meta", attrs: { "aria-live": "polite" } });
    const run1 = h("button", { class: "dt-btn", text: "现在整理一次", attrs: { type: "button" } });
    run1.addEventListener("click", async () => {
      run1.disabled = true;
      note.textContent = "食梦貘正在整理…";
      try {
        const res = await organizeNow();
        if (res && res.status === "succeeded") { toast("整理好了"); await render(); return; }
        note.textContent = (res && res.error) || "暂时无法整理，原话仍然可以搜索。";
      } catch (err) { note.textContent = err.message; }
      run1.disabled = false;
    });
    const groups = [...byTitle.entries()].map(([title, list]) => h("section", { class: "dt-card dt-pending-group" },
      h("div", { class: "dt-row" }, h("strong", { text: title }), h("span", { class: "dt-meta", text: `${list.length} 条还没整理` })),
      h("ul", { class: "dt-pending-list" }, list.map((e) => h("li", {}, h("span", { text: e.content }), provenanceLine(e))))));
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "哪些记录还没整理" }),
      h("p", { class: "dt-lede", text: episodes.length ? `一共 ${episodes.length} 条。${why}` : "所有记录都整理过了。" }),
      episodes.length ? h("div", { class: "dt-row" }, run1, note) : null,
      h("div", { class: "dt-starbar" }, input), results,
      episodes.length ? h("div", { class: "dt-grid" }, groups) : emptyState("没有待整理的记录", "新导入的对话会先出现在这里。")));
  }

  // ---- discover ---------------------------------------------------------------------------

  async function findSuggestion(model, id) {
    const hit = model.pending.find((s) => s.suggestion_id === id) || model.accepted.find((s) => s.suggestion_id === id);
    if (hit) return hit;
    return (await api("/suggestions?status=dismissed")).find((s) => s.suggestion_id === id) || null;
  }

  async function viewDiscover(token) {
    const model = await getModel();
    if (stale(token)) return;
    let list = scopedPending(model);
    let currentId = state.route.sub ? decodeURIComponent(state.route.sub) : null;
    const listEl = h("div", { class: "dt-list", attrs: { role: "list", "aria-label": "待看的发现" } });
    const pane = h("div", { class: "dt-card dt-detail", attrs: { "aria-live": "polite" } });
    const intro = h("p", { class: "dt-lede" });
    const renderList = () => {
      intro.textContent = list.length ? `有 ${list.length} 条发现在等你看看。点开一条，对照两边的原话，再决定要不要接受。` : "这一批都看完了。";
      listEl.replaceChildren(...list.map((s) => h("div", { attrs: { role: "listitem" } }, suggestionCard(s, (x) => open(x.suggestion_id), s.suggestion_id === currentId))));
    };
    const open = async (id) => {
      currentId = id;
      try {
        const s = await findSuggestion(model, id);
        if (stale(token)) return;
        if (!s) { toast("没有找到这条发现", true); return; }
        const index = list.findIndex((x) => x.suggestion_id === id);
        const following = list[index + 1] || list[index - 1] || null;
        const hooks = {
          accepted: (pid) => { closeDrawer(); goProject(pid); },
          dismissed: (x) => { list = list.filter((y) => y.suggestion_id !== x.suggestion_id); renderList(); },
          next: following ? () => { closeDrawer(); open(following.suggestion_id); } : null,
        };
        const content = suggestionDetail(s, model, hooks);
        if (isNarrow()) openDrawer({ title: "这两段记录可能有关", content });
        else { pane.replaceChildren(content); renderList(); }
      } catch (err) { toast(err.message, true); }
    };
    if (!list.length && !currentId) {
      mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "关联依据" }), emptyState("暂时没有新的发现", "等你记下更多想法，食梦貘会继续留意，有联系时会第一时间告诉你。")));
      return;
    }
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "关联依据" }), intro,
      h("div", { class: "dt-discover" }, listEl, isNarrow() ? null : pane)));
    renderList();
    if (currentId) open(currentId);
    else if (!isNarrow()) { currentId = list[0].suggestion_id; open(currentId); }
  }

  // ---- star map ---------------------------------------------------------------------------

  const haystack = (n) => [n.label, n.item ? [n.item.summary, n.item.method, ...(n.item.evidence || []).map((e) => e.quote)].join(" ") : ""].join(" ").toLowerCase();

  async function viewStarmap(token) {
    const model = await getModel();
    if (stale(token)) return;
    const graph = buildGraph(model, state.scope ? new Set([state.scope]) : null);
    if (!graph.nodes.length) { mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "图谱" }), emptyState("星图还是空的", "导入并整理对话后，这里就会亮起第一批星星。"))); return; }
    const side = h("aside", { class: "dt-card", attrs: { "aria-live": "polite", "aria-label": "所选内容" } }, h("p", { class: "dt-muted", text: "点一颗星星，看看它背后的原话和连接。" }));
    const hits = h("div", { class: "dt-hits", attrs: { "aria-live": "polite" } });
    const handlers = { openSuggestion: (id) => { closeDrawer(); location.hash = `#discover/${enc(id)}`; } };
    const show = (n) => {
      const content = itemDetail(n, model, handlers);
      if (isNarrow()) openDrawer({ title: "这颗星星", content });
      else side.replaceChildren(content);
    };
    const map = createStarMap({ nodes: graph.nodes, edges: graph.edges, onSelect: show });
    const input = h("input", { attrs: { type: "search", placeholder: "搜索关键词，定位星星", "aria-label": "搜索星图", autocomplete: "off" } });
    let found = [];
    let cursor = 0;
    const runSearch = () => {
      const q = input.value.trim().toLowerCase();
      if (!q) { found = []; map.mark(null); hits.replaceChildren(); return; }
      found = graph.nodes.filter((n) => haystack(n).includes(q));
      cursor = 0;
      map.mark(found.map((n) => n.id));
      hits.replaceChildren(...(found.length
        ? found.slice(0, 8).map((n) => h("button", { class: "dt-chip", text: `${n.type_label} · ${n.label}`, attrs: { type: "button" }, on: { click: () => { map.centerOn(n.id); map.select(n.id); } } }))
        : [h("span", { class: "dt-muted", text: "没有找到相关的星星。" })]));
      if (found.length) map.centerOn(found[0].id);
    };
    input.addEventListener("input", runSearch);
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && found.length) { ev.preventDefault(); cursor = (cursor + 1) % found.length; map.centerOn(found[cursor].id); }
    });
    const count = (type) => graph.nodes.filter((n) => n.type === type && !n.virtual).length;
    mainEl.replaceChildren(h("div", { class: "dt-page" },
      h("h1", { text: "图谱" }),
      h("p", { class: "dt-lede", text: `${count("project")} 个项目、${count("knowledge")} 条知识、${count("inspiration")} 条灵感连成的星图。拖动可以平移，滚轮或双指缩放，点一颗星星看详情。` }),
      h("div", { class: "dt-starbar" }, input), hits,
      h("div", { class: "dt-star-layout" }, h("div", { class: "dt-starwrap" }, map.el, map.el.legend || null), side)));
    const focus = state.route.sub ? decodeURIComponent(state.route.sub) : "";
    if (focus && graph.nodes.some((n) => n.id === focus)) { map.centerOn(focus); map.select(focus); }
  }

  // ---- library ----------------------------------------------------------------------------

  async function viewLibrary(token) {
    const model = await getModel();
    if (stale(token)) return;
    const filters = { type: "", project: state.scope, q: "" };
    const results = h("div", { class: "dt-grid", attrs: { "aria-live": "polite" } });
    const count = h("p", { class: "dt-meta" });
    const chips = h("div", { class: "dt-row", attrs: { role: "group", "aria-label": "按类型筛选" } });
    const select = h("select", { attrs: { "aria-label": "按项目筛选" } },
      h("option", { text: "全部项目", attrs: { value: "" } }),
      ...[...model.groups.values()].map((g) => h("option", { text: g.label, attrs: { value: g.key, selected: g.key === filters.project } })));
    const input = h("input", { attrs: { type: "search", placeholder: "在记忆里搜索", "aria-label": "搜索记忆库", autocomplete: "off" } });
    const typeOf = (item) => KINDS[item.kind][0];
    const drawChips = () => chips.replaceChildren(...[["", "全部"], ...TYPES].map(([v, l]) =>
      h("button", { class: "dt-chip", text: l, attrs: { type: "button", "aria-pressed": String(filters.type === v) }, on: { click: () => { filters.type = v; drawChips(); load(); } } })));
    let seq = 0;
    const load = async () => {
      const mine = ++seq;
      try {
        const res = filters.q ? await api(`/search?q=${enc(filters.q)}`) : { items: model.items, episodes: [] };
        if (stale(token) || mine !== seq) return;
        const items = res.items.filter((i) => (!filters.type || typeOf(i) === filters.type) && (!filters.project || groupKey(i) === filters.project));
        count.textContent = `共 ${items.length} 条`;
        const cards = items.map((i) => itemCard(i));
        if (filters.q && !filters.type && !filters.project) cards.push(...res.episodes.map(episodeCard));
        results.replaceChildren(...(cards.length ? cards : [emptyState("没有找到相关的记忆", "换个关键词，或者放宽筛选条件试试。")]));
      } catch (err) { count.textContent = ""; results.replaceChildren(h("p", { class: "dt-error", text: err.message })); }
    };
    let timer = null;
    input.addEventListener("input", () => { filters.q = input.value.trim(); clearTimeout(timer); timer = setTimeout(load, 250); });
    select.addEventListener("change", () => { filters.project = select.value; load(); });
    drawChips();
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "记忆库" }),
      h("p", { class: "dt-lede", text: "你所有的知识、项目和灵感都在这里，可以按类型、项目和关键词翻找。" }),
      degradedBanner(),
      h("div", { class: "dt-filters" }, chips, select, input), count, results));
    await load();
  }

  // ---- projects and next steps ------------------------------------------------------------------

  function stepsEditor(item, placeholder) {
    const id = item.item_id;
    const area = h("textarea", { class: "dt-steps", attrs: { id: `steps-${id}`, maxlength: 2000, rows: 4, placeholder: placeholder || "接下来想做什么？写在这里，下次回来还在。" } });
    area.value = item.next_step || "";
    const status = h("span", { class: "dt-meta", attrs: { "aria-live": "polite" }, text: item.updated_at && item.next_step ? `上次保存：${fmtDate(item.updated_at)}` : "" });
    const save = h("button", { class: "dt-btn primary", text: "保存", attrs: { type: "button" } });
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        const res = await api(`/projects/${enc(id)}`, { method: "PATCH", body: { next_step: area.value } });
        area.value = res.next_step;
        invalidate();
        status.textContent = "已保存";
        toast("「下一步」已保存");
      } catch (err) { status.textContent = err.message; toast(err.message, true); }
      save.disabled = false;
    });
    return h("div", {}, h("label", { class: "dt-label", text: "下一步", attrs: { for: `steps-${id}` } }), area, h("div", { class: "dt-row" }, save, status));
  }

  async function viewProjects(token) {
    const model = await getModel();
    if (stale(token)) return;
    const goals = model.items.filter((i) => i.kind !== "knowledge" && inScope(model, i));
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "项目" }),
      h("p", { class: "dt-lede", text: "每个项目留一句「下一步」，回来时一眼就知道从哪里接着做。" }),
      goals.length
        ? h("div", { class: "dt-grid" }, goals.map((p) => h("article", { class: "dt-card" },
          h("div", { class: "dt-row" }, kindBadge(p), h("h2", { text: p.title })),
          h("p", { class: "dt-meta", text: `已接受的做法 ${model.links.filter((l) => l.target_id === p.item_id).length} 条` }),
          h("p", {}, h("a", { text: "打开这个项目", attrs: { href: `#project/${enc(p.item_id)}` } })),
          stepsEditor(p))))
        : emptyState("还没有项目", "对话整理好以后，项目会出现在这里。")));
  }

  /** One project: the methods it received, its persistent next step, and what is waiting for a decision. */
  async function viewProjectPage(token, id) {
    const [p, model] = await Promise.all([api(`/projects/${enc(id)}`), getModel()]);
    if (stale(token)) return;
    const attached = p.linked_knowledge.map((k) => h("article", { class: "dt-card dt-suggest" },
      h("div", { class: "dt-row" }, kindBadge(k), h("strong", { text: `来自「${k.title}」` })),
      h("p", { class: "dt-method", text: `接过来的做法：${k.link_method}` }),
      ...(k.evidence || []).slice(0, 2).flatMap(evidenceBlock)));
    const hint = p.linked_knowledge.find((k) => k.link_method);
    const waiting = model.pending.filter((s) => s.target_id === id);
    mainEl.replaceChildren(h("div", { class: "dt-page" },
      h("p", {}, h("a", { text: "← 所有项目", attrs: { href: "#projects" } })),
      h("div", { class: "dt-row" }, kindBadge(p), h("h1", { text: p.title })),
      p.summary && p.summary !== p.title ? h("p", { class: "dt-lede", text: p.summary }) : null,
      ...(p.evidence || []).slice(0, 2).flatMap(evidenceBlock),
      h("section", {}, h("h2", { class: "dt-section-title", text: "接过来的做法" }),
        attached.length ? h("div", { class: "dt-attached", attrs: { id: "dt-attached" } }, attached) : h("p", { class: "dt-muted", text: "还没有接过来的做法。到「发现」里看看有没有可以接受的。" })),
      h("section", { class: "dt-card" }, h("h2", { class: "dt-section-title", text: "下一步" }),
        stepsEditor(p, hint ? `例如：把「${hint.link_method.slice(0, 24)}」试到这里` : undefined)),
      waiting.length ? h("section", {}, h("h2", { class: "dt-section-title", text: "等你看看的发现" }),
        h("div", { class: "dt-grid" }, waiting.map((s) => suggestionCard(s, (x) => { location.hash = `#discover/${enc(x.suggestion_id)}`; })))) : null));
  }

  // ---- review -----------------------------------------------------------------------------------

  async function viewReview(token) {
    const [stats, model] = await Promise.all([api("/review/stats"), getModel()]);
    if (stale(token)) return;
    const total = stats.knowledge_count + stats.project_count + stats.idea_count;
    if (!total && !stats.episode_count) {
      mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "回顾" }), emptyState("这里还很安静", "等你导入第一批对话，回顾页会把它们的故事慢慢讲给你听。")));
      return;
    }
    const goals = model.items.filter((i) => i.kind !== "knowledge");
    const yearBox = h("div", { attrs: { "aria-live": "polite" } });
    const button = h("button", { class: "dt-btn", text: "看看年度报告（可选）", attrs: { type: "button", "aria-expanded": "false" } });
    button.addEventListener("click", () => {
      const open = button.getAttribute("aria-expanded") === "true";
      button.setAttribute("aria-expanded", String(!open));
      if (open) { yearBox.replaceChildren(); return; }
      const year = new Date().getFullYear();
      const mine = model.items.filter((i) => new Date(i.created_at).getFullYear() === year).length;
      yearBox.replaceChildren(h("p", { text: `${year} 年，你新记下了 ${mine} 条整理过的记忆，接受了 ${stats.accepted_suggestions} 条连接。` }));
    });
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "回顾" }),
      h("p", { class: "dt-lede", text: "慢慢翻一翻，你一路都做了些什么。" }),
      h("div", { class: "dt-story" },
        h("section", {}, h("h2", { text: "这段日子" }),
          h("p", { text: `你导入了 ${stats.sessions} 段对话、${stats.episode_count} 条原话，其中 ${stats.organized_count} 条已经整理，${stats.unorganized_count} 条还没整理。` }),
          h("p", { text: `整理出 ${stats.knowledge_count} 条知识、${stats.project_count} 个项目和 ${stats.idea_count} 条灵感。` }),
          stats.unorganized_count ? h("a", { text: "看看哪些记录还没整理", attrs: { href: "#pending" } }) : null),
        h("section", {}, h("h2", { text: "悄悄长出的联系" }),
          h("p", { text: stats.accepted_suggestions ? `你接受了 ${stats.accepted_suggestions} 条连接。` : "你还没有接受过连接。" }),
          stats.dismissed_suggestions ? h("p", { text: `忽略了 ${stats.dismissed_suggestions} 条。` }) : null,
          stats.pending_suggestions ? h("p", { text: `还有 ${stats.pending_suggestions} 条发现在等你看看。` }) : null,
          stats.pending_suggestions ? h("a", { text: "去看看", attrs: { href: "#discover" } }) : null),
        h("section", {}, h("h2", { text: "正在做的事" }),
          goals.length
            ? h("div", { class: "dt-grid" }, goals.map((p) => h("div", { class: "dt-card" }, h("strong", { text: p.title }),
              p.next_step ? h("p", { class: "dt-text", text: p.next_step }) : h("p", { class: "dt-muted", text: "还没有写下一步。" }))))
            : h("p", { class: "dt-muted", text: "还没有项目。" })),
        h("section", {}, h("h2", { text: "年度报告" }), h("p", { text: "想看的话再点开，不看也完全没关系。" }), h("div", {}, button, yearBox)))));
  }

  async function viewAdmin(token) {
    if (isDemo()) {
      mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "高级管理" }),
        h("p", { class: "dt-lede", text: "示例模式里不提供高级管理，免得把示例和你的真实记忆混在一起。" }),
        h("button", { class: "dt-btn primary", text: "回到我的记忆", attrs: { type: "button" }, on: { click: () => switchMode("personal") } })));
      return;
    }
    const host = h("div", { class: "dt-admin" });
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "高级管理" }), host));
    await UI.mountAdmin(host, { view: state.route.sub });
  }

  // ---- shell -----------------------------------------------------------------------------

  const VIEWS = {
    home: viewHome, discover: viewDiscover, starmap: viewStarmap, library: viewLibrary, projects: viewProjects,
    review: viewReview, import: viewImport, pending: viewPending, admin: viewAdmin,
  };

  function parseRoute() {
    const raw = location.hash.replace(/^#/, "");
    const [view, ...rest] = raw.split("/");
    return { view: VIEWS[view] || view === "project" ? view : "home", sub: rest.join("/") };
  }

  function renderNav() {
    const current = state.route.view === "project" ? "projects" : state.route.view;
    document.getElementById("dt-nav").replaceChildren(...NAV.filter(([id]) => !(isDemo() && id === "admin")).map(([id, label]) =>
      h("a", { class: id === "admin" ? "secondary" : "", text: label, attrs: { href: `#${id}`, "aria-current": current === id ? "page" : null } })));
  }

  function renderModeBar() {
    const bar = document.getElementById("dt-modebar");
    if (isDemo()) {
      bar.replaceChildren(h("div", { class: "dt-mode sample" },
        h("strong", { text: DEMO_BANNER }),
        h("span", { class: "dt-row" },
          h("button", { class: "dt-btn small", text: "重置示例", attrs: { type: "button" }, on: { click: () => switchMode("demo", true) } }),
          h("button", { class: "dt-btn small", text: "回到我的记忆", attrs: { type: "button" }, on: { click: () => switchMode("personal") } }))));
      return;
    }
    bar.replaceChildren(h("div", { class: "dt-mode personal" },
      h("strong", { text: "我的记忆" }),
      h("button", { class: "dt-btn small", text: "试用示例", attrs: { type: "button" }, on: { click: () => switchMode("demo") } })));
  }

  async function render() {
    state.token += 1;
    const token = state.token;
    closeDrawer();
    state.route = parseRoute();
    renderNav();
    renderModeBar();
    mainEl.replaceChildren(h("p", { class: "dt-muted", text: "正在载入…" }));
    try {
      if (state.route.view === "project" && state.route.sub) await viewProjectPage(token, decodeURIComponent(state.route.sub));
      else await (VIEWS[state.route.view] || viewHome)(token);
    } catch (err) {
      if (!stale(token)) mainEl.replaceChildren(h("section", { class: "dt-card" }, h("p", { class: "dt-error", text: err.message })));
    }
  }

  /** Reload what the header depends on: which space, what it holds, which projects exist. */
  async function refreshShell() {
    const select = document.getElementById("dt-project");
    try { state.status = await api("/workspace/status"); } catch (err) { state.status = null; }
    let groups = [];
    if (state.status && !state.status.is_empty) {
      try { groups = [...(await getModel()).groups.values()]; } catch (err) { groups = []; }
    }
    if (!groups.some((g) => g.key === state.scope)) state.scope = "";
    select.replaceChildren(h("option", { text: "全部项目", attrs: { value: "" } }),
      ...groups.map((g) => h("option", { text: g.label, attrs: { value: g.key, selected: g.key === state.scope } })));
    renderNav();
    renderModeBar();
  }

  function setupTheme() {
    const select = document.getElementById("dt-theme");
    let theme = "sakura-paper";
    try { theme = localStorage.getItem("dreamtapir.theme") || theme; } catch (err) { /* private mode */ }
    if (!THEMES.some(([id]) => id === theme)) theme = "sakura-paper";
    document.documentElement.setAttribute("data-theme", theme);
    select.replaceChildren(...THEMES.map(([id, label]) => h("option", { text: label, attrs: { value: id, selected: id === theme } })));
    select.addEventListener("change", () => {
      document.documentElement.setAttribute("data-theme", select.value);
      try { localStorage.setItem("dreamtapir.theme", select.value); } catch (err) { /* private mode */ }
    });
  }

  async function start() {
    mainEl = document.getElementById("main");
    setupTheme();
    await refreshShell();
    document.getElementById("dt-project").addEventListener("change", (ev) => {
      state.scope = ev.target.value;
      render();
    });
    window.addEventListener("hashchange", render);
    await render();
  }

  globalThis.DreamTapirUI = { layoutNodes, createStarMap, buildGraph, itemCard, suggestionCard, fmtDate, provenanceLine };
  if (typeof document !== "undefined" && document.getElementById && document.getElementById("main")) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
  }
}());
