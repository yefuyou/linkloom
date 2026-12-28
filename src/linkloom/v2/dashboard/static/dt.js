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
    ["home", "首页"], ["discover", "发现"], ["starmap", "星图"], ["library", "记忆库"],
    ["projects", "项目"], ["review", "回顾"], ["import", "导入"], ["admin", "高级管理"],
  ];
  const TYPES = [["knowledge", "知识"], ["inspiration", "灵感"], ["project", "项目"]];
  const SOURCES = {
    claude_code: "Claude Code", codex: "Codex", grok_build: "Grok", import: "导入的对话", dropin: "投放", mcp: "智能体",
  };
  const MAP_W = 900;
  const MAP_H = 560;

  const MODE_KEY = "dreamtapir.mode";
  const THEMES = [["almanac", "星仪手札"], ["planetarium", "梦境星穹"]];
  const SAMPLE_BANNER = "示例模式 · 这里的数据是示例，不会写入你的个人记忆";
  const DEGRADED_TEXT = "部分记录尚未整理，当前可先搜索原话";
  const MAX_UPLOAD = 16 * 1024 * 1024;
  const state = { overview: [], scope: "", token: 0, route: { view: "home", sub: "" }, mode: "personal", status: null };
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

  /** Every request names its space, so the sample space can never touch personal data. */
  function withMode(path) {
    if (state.mode !== "sample") return path;
    return path + (path.includes("?") ? "&" : "?") + "mode=sample";
  }

  async function api(path, options) {
    const opts = options || {};
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(withMode(path), init);
    } catch (err) {
      throw Object.assign(new Error("无法连接本地服务"), { status: 0 });
    }
    let data = {};
    try { data = await res.json(); } catch (err) { /* keep empty */ }
    if (!res.ok) throw Object.assign(new Error(data.error || `请求失败（${res.status}）`), { status: res.status });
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

  const isSample = () => state.mode === "sample";
  const scopeQuery = (key) => (state.scope ? `${key}project=${enc(state.scope)}` : "");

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
      row(legendSwatch("evolution"), "细线：同一想法的演变"));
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
      const label = s("text", { x: r + 5, y: 4 });
      label.textContent = n.label || n.text;
      const g = s("g", {
        class: `dt-node type-${n.type}${n.is_hub ? " hub" : ""}${marked.has(n.id) ? " match" : ""}`,
        transform: `translate(${p.x.toFixed(1)} ${p.y.toFixed(1)})`,
        tabindex: "0", role: "button", "aria-label": `${n.type_label}：${n.label || n.text}`,
      }, s("circle", { class: "halo", r: r * 2.3 }), s("circle", { class: "core", r }), label);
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

    function apply() {
      world.setAttribute("transform", `translate(${view.tx.toFixed(1)} ${view.ty.toFixed(1)}) scale(${view.k.toFixed(3)})`);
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

    function fit() {
      if (!nodes.length) return;
      let x0 = Infinity; let y0 = Infinity; let x1 = -Infinity; let y1 = -Infinity;
      for (const p of positions.values()) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x); y1 = Math.max(y1, p.y); }
      const pad = 70;
      const bw = Math.max(x1 - x0, 1) + pad * 2;
      const bh = Math.max(y1 - y0, 1) + pad * 2;
      view.k = Math.max(0.2, Math.min(view.w / bw, view.h / bh, opts.mini ? 1.3 : 1.6));
      view.tx = view.w / 2 - ((x0 + x1) / 2) * view.k;
      view.ty = view.h / 2 - ((y0 + y1) / 2) * view.k;
      apply();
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
        h("div", { class: "dt-tools" }, tool("放大", "+", () => zoomBy(1.25)), tool("缩小", "−", () => zoomBy(1 / 1.25)), tool("回到全景", "◎", fit)),
        buildLegend());
    }

    drawField();
    fit();
    if (typeof ResizeObserver === "function") {
      let first = true;
      new ResizeObserver(() => { if (measure() && first) { first = false; fit(); } }).observe(root);
    } else if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => { if (measure()) fit(); });
    }
    apply();
    return { el: root, centerOn, mark, fit, zoomBy, select: (id) => { const n = nodes.find((x) => x.id === id); if (n) select(n); }, nodeEls, positions };
  }

  // ---- shared renderers (pure: data in, element out) ------------------------------------

  const shortId = (id) => (id && id.length > 10 ? id.slice(0, 8) : id);

  /** Who said it, when, and where it came from, in plain words. */
  function provenanceLine(src) {
    const who = src.speaker || src.quote_speaker || "未知";
    const when = fmtDate(src.time || src.quote_time);
    const where = [];
    const source = src.source || src.quote_source;
    const session = src.session_id || src.quote_session;
    const file = src.source_path || src.quote_source_path;
    if (source) where.push(`来自 ${sourceLabel(source)}`);
    if (session) where.push(`对话 ${shortId(session)}`);
    if (file) where.push(`文件 ${file}`);
    return h("p", { class: "dt-meta" },
      h("span", { class: "dt-who", text: `${who}说` }), ` · ${when}` + (where.length ? ` · ${where.join(" · ")}` : ""));
  }

  function quoteCard(sd, opts) {
    if (sd.is_hub) {
      return h("div", { class: "dt-card" },
        h("div", { class: "dt-row" }, typeBadge(sd.type, sd.type_label), h("strong", { text: sd.project_name })),
        h("p", { class: "dt-meta", text: "这是一个项目。" }));
    }
    const original = sd.quote_is_original;
    return h("div", { class: "dt-card" },
      h("div", { class: "dt-row" }, typeBadge(sd.type, sd.type_label), h("strong", { text: sd.project_name })),
      h("p", { class: "dt-quote", text: sd.quote || sd.text }),
      original ? provenanceLine(sd) : h("p", { class: "dt-meta", text: "没有找到原话，这是整理后的记忆文字。" }),
      opts && opts.method && sd.method ? h("p", { class: "dt-method", text: `这里写下的做法：${sd.method}` }) : null);
  }

  const pairTitle = (link) => (link.a.project_id === link.b.project_id
    ? `${link.a.project_name} 内部`
    : `${link.a.project_name} ⇄ ${link.b.project_name}`);

  function discoveryCard(link, onPick, current) {
    const body = [
      h("p", { class: "dt-reason", text: link.reason }),
      h("div", { class: "dt-row" }, typeBadge(link.a.type, link.a.type_label), typeBadge(link.b.type, link.b.type_label),
        h("span", { class: "dt-meta", text: pairTitle(link) })),
    ];
    return h("button", { class: "dt-card dt-pick dt-suggest", attrs: { type: "button", "aria-current": current ? "true" : null }, on: { click: () => onPick(link) } }, body);
  }

  function nodeDetail(detail, handlers) {
    const n = detail.node;
    const parts = [
      h("div", { class: "dt-row" }, typeBadge(n.type, n.type_label), h("strong", { text: n.project_name })),
      h("p", { class: "dt-text", text: n.text }),
      h("p", { class: "dt-meta", text: n.is_hub ? "这是一个项目" : `记于 ${fmtDate(n.time)}` + (n.raw ? " · 原话，还没整理" : "") }),
      n.method ? h("p", { class: "dt-method", text: `这里写下的做法：${n.method}` }) : null,
    ];
    if (detail.quotes.length) {
      parts.push(h("h3", { text: "原话", class: "dt-section-title" }));
      for (const q of detail.quotes.slice(0, 3)) {
        parts.push(h("p", { class: "dt-quote", text: q.content }), provenanceLine(q));
      }
    } else if (!n.is_hub) {
      parts.push(h("p", { class: "dt-meta", text: "没有找到对应的原话。" }));
    }
    const confirmed = detail.links.filter((l) => l.status === "confirmed");
    const pending = detail.links.filter((l) => l.status === "suggested");
    const other = (l) => (l.a.gid === n.id ? l.b : l.a);
    if (confirmed.length) {
      parts.push(h("h3", { text: "已接受的连接", class: "dt-section-title" }));
      for (const l of confirmed) {
        parts.push(h("p", { class: "dt-text", text: `${other(l).project_name}：${other(l).text}` }), h("p", { class: "dt-meta", text: l.reason }));
      }
    }
    if (pending.length) {
      parts.push(h("h3", { text: "等你看看的发现", class: "dt-section-title" }));
      for (const l of pending) {
        parts.push(h("p", { class: "dt-meta", text: `${other(l).project_name}：${other(l).text}` }),
          h("button", { class: "dt-btn small", text: "去看看", attrs: { type: "button" }, on: { click: () => handlers.openDiscovery(l.link_id) } }));
      }
    }
    return h("div", { class: "dt-page" }, parts);
  }

  function libraryCard(item) {
    const parts = [
      h("div", { class: "dt-row" }, typeBadge(item.type, item.type_label), h("span", { class: "dt-meta", text: `${item.project_name} · ${fmtDate(item.time)}` + (item.raw ? " · 还没整理" : "") })),
      h("p", { class: "dt-text", text: item.text }),
    ];
    if (item.method) parts.push(h("p", { class: "dt-method", text: `这里写下的做法：${item.method}` }));
    if (item.quote && item.quote_is_original) {
      parts.push(h("details", {}, h("summary", { text: "查看原话" }), h("p", { class: "dt-quote", text: item.quote }),
        h("p", { class: "dt-meta", text: `${item.quote_speaker || "未知"}说 · ${fmtDate(item.time)}` })));
    }
    if (item.confirmed_links) {
      parts.push(h("p", { class: "dt-meta", text: `已接受的连接 ${item.confirmed_links} 条` }));
      for (const l of item.links) parts.push(h("p", { class: "dt-meta", text: `⇄ ${l.counterpart.project_name}：${l.counterpart.text}` }));
    }
    return h("article", { class: "dt-card" }, parts);
  }

  // ---- views -----------------------------------------------------------------------------

  const stale = (token) => token !== state.token;

  function degradedBanner() {
    const st = state.status;
    if (!st || !st.pending) return null;
    return h("div", { class: "dt-degraded", attrs: { role: "status" } },
      h("p", { text: DEGRADED_TEXT }),
      h("a", { class: "dt-btn small", text: "看看哪些记录还没整理", attrs: { href: "#pending" } }));
  }

  // ---- importing ----------------------------------------------------------------------------

  function toBase64(bytes) {
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  async function uploadBody(file) {
    if (file.size > MAX_UPLOAD) throw new Error(`「${file.name}」太大了，单个文件请小于 ${MAX_UPLOAD / 1024 / 1024} MB`);
    if (file.name.toLowerCase().endsWith(".zip")) {
      return { filename: file.name, content_base64: toBase64(new Uint8Array(await file.arrayBuffer())) };
    }
    return { filename: file.name, content: await file.text() };
  }

  function dreaming() {
    return h("div", { class: "dt-dreaming", attrs: { role: "img", "aria-label": "食梦貘正在读取你的对话" } },
      h("span", { class: "f1" }), h("span", { class: "f2" }));
  }

  /** Where to find the files, in plain words. Loaded from the server so the text stays in one place. */
  function fileGuide() {
    const box = h("div", { class: "dt-help" });
    api("/api/import/guide").then((data) => {
      box.replaceChildren(...data.locations.map((l) => h("div", { class: "dt-card" },
        h("h3", { text: l.title }), h("p", { text: l.steps }), h("p", { class: "dt-meta", text: `要选的文件：${l.files}` }))));
    }).catch((err) => box.replaceChildren(h("p", { class: "dt-error", text: err.message })));
    return box;
  }

  function importResult(r) {
    const made = r.conversations.filter((c) => !c.skipped);
    const lines = [h("p", { class: "dt-success", text: `「${r.filename}」读好了（${r.format}）：${made.length} 组对话，新记下 ${r.episodes_created} 条` + (r.episodes_existing ? `，${r.episodes_existing} 条之前已经有了` : "") + "。" })];
    if (made.length) lines.push(h("p", { class: "dt-meta", text: `自动分成这些项目：${made.map((c) => c.name).join("、")}` }));
    for (const w of r.skipped.concat(r.warnings)) lines.push(h("p", { class: "dt-meta", text: w }));
    if (r.redactions) lines.push(h("p", { class: "dt-meta", text: `其中 ${r.redactions} 处疑似密码或密钥已经自动遮住。` }));
    return lines;
  }

  /** File picker for any number of files. Calls onDone(count) after at least one succeeded. */
  function importPanel(onDone) {
    const log = h("div", { class: "dt-import-log", attrs: { "aria-live": "polite" } });
    const input = h("input", { attrs: { type: "file", multiple: true, accept: ".json,.jsonl,.zip,.md,.txt", "aria-label": "选择要导入的对话文件" } });
    const drop = h("div", { class: "dt-drop" },
      h("strong", { text: "把对话文件放到这里，或者点下面选择文件（可以一次选两个）" }),
      input,
      h("p", { class: "dt-meta", text: "文件只在这台电脑上读取，不会发到外面，也不需要任何账号或密钥。" }));
    let busy = false;
    const run = async (files) => {
      if (busy || !files.length) return;
      busy = true;
      input.disabled = true;
      log.replaceChildren(dreaming(), h("p", { class: "dt-muted", text: "食梦貘正在读你的对话…" }));
      const lines = [];
      let ok = 0;
      for (const file of files) {
        try {
          lines.push(...importResult(await api("/api/import", { method: "POST", body: await uploadBody(file) })));
          ok += 1;
        } catch (err) {
          lines.push(h("p", { class: "dt-error", text: `「${file.name}」没能导入：${err.message}` }));
        }
      }
      busy = false;
      input.disabled = false;
      input.value = "";
      log.replaceChildren(...lines);
      if (ok) {
        log.append(h("button", { class: "dt-btn primary big", text: "去看看食梦貘发现了什么", attrs: { type: "button" }, on: { click: () => onDone(ok) } }));
        await refreshShell();
      }
    };
    input.addEventListener("change", () => run([...input.files]));
    for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (ev) => { ev.preventDefault(); drop.classList.add("over"); });
    for (const type of ["dragleave", "drop"]) drop.addEventListener(type, (ev) => { ev.preventDefault(); drop.classList.remove("over"); });
    drop.addEventListener("drop", (ev) => run([...(ev.dataTransfer ? ev.dataTransfer.files : [])]));
    return h("div", { class: "dt-page" }, drop, log, h("h2", { class: "dt-section-title", text: "文件去哪里拿" }), fileGuide());
  }

  async function viewImport(token) {
    if (stale(token)) return;
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "导入对话" }),
      h("p", { class: "dt-lede", text: isSample() ? "示例模式里导入的文件只会放进示例空间。" : "把你和 AI 聊过的记录交给食梦貘，它会自己按对话分好项目，不用先建任何东西。" }),
      importPanel(() => { location.hash = "#home"; })));
  }

  async function startSample() {
    try {
      setMode("sample");
      await api("/api/sample/load", { method: "POST", body: {} });
      await refreshShell();
      toast("已载入示例");
      if (location.hash === "#home" || !location.hash) await render(); else location.hash = "#home";
    } catch (err) {
      setMode("personal");
      await refreshShell();
      toast(err.message, true);
    }
  }

  function viewFirstOpen() {
    const guide = h("div", { class: "dt-page", attrs: { hidden: true, id: "dt-first-import" } });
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
          entry("导入对话", "从 ChatGPT、Claude 等导出的文件", true, open),
          entry("试用示例", "先看一个现成的例子，不会动你的记忆", false, startSample)))),
      guide));
  }

  // ---- home ----------------------------------------------------------------------------------

  async function viewHome(token) {
    if (state.status && state.status.empty && !isSample()) { viewFirstOpen(); return; }
    const [review, disc, links] = await Promise.all([
      api("/api/review"), api("/api/discoveries" + scopeQuery("?")), api("/api/links" + scopeQuery("?")),
    ]);
    if (stale(token)) return;
    const mine = state.scope ? review.projects.find((p) => p.project_id === state.scope) : null;
    const counts = mine
      ? { knowledge: mine.counts.knowledge, inspiration: mine.counts.inspiration, projects: 1, confirmed: mine.confirmed_links, suggested: mine.pending }
      : { knowledge: review.counts.knowledge, inspiration: review.counts.inspiration, projects: review.counts.projects, confirmed: review.links.confirmed, suggested: review.links.pending };
    const tile = (n, label, hash) => h("a", { class: "dt-card dt-count", attrs: { href: hash } }, h("strong", { text: n }), h("span", { text: label }));
    const page = h("div", { class: "dt-page" });
    page.append(h("section", { class: "dt-hero" },
      h("div", {}, h("h1", { text: "欢迎回来" }), h("p", { text: "你之前随口说过的话、一闪而过的点子，食梦貘都替你收着了。来看看它们之间悄悄长出了什么联系。" })),
      h("div", { class: "dt-hero-art", attrs: { "aria-hidden": "true" } })));
    const banner = degradedBanner();
    if (banner) page.append(banner);
    const pending = disc.discoveries.slice(0, 3);
    page.append(h("section", {}, h("h2", { class: "dt-section-title", text: "食梦貘发现了" }),
      pending.length
        ? h("div", { class: "dt-grid" }, pending.map((l) => discoveryCard(l, (x) => { location.hash = `#discover/${x.link_id}`; })))
        : h("p", { class: "dt-muted", text: "暂时没有新的发现，等你记下更多想法，食梦貘会继续留意。" })));
    page.append(h("section", { class: "dt-counts", attrs: { "aria-label": "数量一览" } },
      tile(counts.knowledge, "知识", "#library"), tile(counts.inspiration, "灵感", "#library"), tile(counts.projects, "项目", "#projects"),
      tile(counts.confirmed, "已接受的连接", "#review"), tile(counts.suggested, "待看发现", "#discover")));
    const recent = links.links.slice(0, 3);
    page.append(h("section", {}, h("h2", { class: "dt-section-title", text: "最近接受的连接" }),
      recent.length
        ? h("div", { class: "dt-grid" }, recent.map((l) => h("div", { class: "dt-card" }, h("strong", { text: pairTitle(l) }), h("p", { class: "dt-meta", text: l.reason }), h("p", { class: "dt-meta", text: `接受于 ${fmtDate(l.decided_at)}` }))))
        : h("p", { class: "dt-muted", text: "你还没有接受过连接。到「发现」里看看第一条吧。" })));
    const shown = review.projects.filter((p) => (!state.scope || p.project_id === state.scope) && !p.readonly);
    page.append(h("section", {}, h("h2", { class: "dt-section-title", text: "各个项目的下一步" }),
      shown.length
        ? h("div", { class: "dt-grid" }, shown.map((p) => h("div", { class: "dt-card" }, h("strong", { text: p.name }),
          p.next_steps ? h("p", { class: "dt-text", text: p.next_steps }) : h("p", { class: "dt-muted", text: "还没有写下一步。" }),
          h("a", { text: "去项目页修改", attrs: { href: `#projects/${enc(p.project_id)}` } }))))
        : emptyState("还没有项目", "导入一些对话后，它们会按对话分成项目，出现在这里。")));
    mainEl.replaceChildren(page);
  }

  // ---- records that are not organized yet ------------------------------------------------

  function recordCard(r) {
    return h("div", { class: "dt-card" },
      h("div", { class: "dt-row" }, h("strong", { text: r.project_name || "" })),
      h("p", { class: "dt-quote", text: r.quote }), provenanceLine(r));
  }

  async function viewPending(token) {
    const data = await api("/api/pending");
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
          const res = await api(`/api/records/search?q=${enc(q)}`);
          if (stale(token) || input.value.trim() !== q) return;
          results.replaceChildren(...(res.records.length ? res.records.map(recordCard) : [h("p", { class: "dt-muted", text: "没有找到包含这个词的原话。" })]));
        } catch (err) { results.replaceChildren(h("p", { class: "dt-error", text: err.message })); }
      }, 250);
    });
    const why = data.model_available
      ? "这些记录已经收好，等下一次整理时会被归纳成知识和灵感。"
      : "这台电脑上暂时没有找到可用的整理工具（Claude Code 或 Codex 命令行），所以还不能自动归纳。不影响你查看和搜索原话。";
    const groups = data.groups.map((g) => h("section", { class: "dt-card dt-pending-group" },
      h("div", { class: "dt-row" }, h("strong", { text: g.project_name }), h("span", { class: "dt-meta", text: `${g.count} 条还没整理` + (g.readonly ? " · 还没归入项目，只能查看" : "") })),
      h("ul", { class: "dt-pending-list" }, g.records.map((r) => h("li", {}, h("span", { text: r.quote }), provenanceLine(r)))),
      g.count > g.records.length ? h("p", { class: "dt-meta", text: `还有 ${g.count - g.records.length} 条，可以在记忆库里翻看。` }) : null));
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "哪些记录还没整理" }),
      h("p", { class: "dt-lede", text: data.total ? `一共 ${data.total} 条。${why}` : "所有记录都整理过了。" }),
      h("div", { class: "dt-starbar" }, input), results,
      data.total ? h("div", { class: "dt-grid" }, groups) : emptyState("没有待整理的记录", "新导入的对话会先出现在这里。")));
  }

  const goProject = (pid) => { location.hash = `#projects/${enc(pid)}`; };

  function discoveryDetail(data, hooks) {
    const link = data.discovery;
    const box = h("div", { class: "dt-page" });
    const mapHost = h("div", { class: "dt-mini-host" });
    const note = h("div", { attrs: { "aria-live": "polite" } });
    const actions = h("div", { class: "dt-actions" });
    const target = link.target_project_id || link.b.project_id;
    const drawMap = (graph, marked) => {
      mapHost.replaceChildren(createStarMap({ nodes: graph.nodes, edges: graph.edges, mini: true, marked: new Set(marked) }).el);
    };
    drawMap(data.graph, [link.a.gid, link.b.gid]);
    const done = (text) => { actions.replaceChildren(); note.replaceChildren(h("p", { class: "dt-success", text }), hooks.next ? h("button", { class: "dt-btn", text: "看下一条", attrs: { type: "button" }, on: { click: hooks.next } }) : null); };
    const decide = async (which) => {
      for (const b of actions.querySelectorAll("button")) b.disabled = true;
      let res;
      try {
        res = await api(`/api/discoveries/${enc(link.link_id)}/${which}`, { method: "POST", body: {} });
      } catch (err) {
        for (const b of actions.querySelectorAll("button")) b.disabled = false;
        toast(err.message, true);
        return;
      }
      hooks.decided(link, which);
      if (which === "confirm") {
        toast("已接受，带你去看看这个项目");
        hooks.accepted(res.target_project_id || target);
      } else {
        done("已忽略，这条发现之后不会再出现。");
        toast("已忽略");
      }
    };
    if (link.status === "suggested") {
      actions.append(
        h("button", { class: "dt-btn primary", text: "接受", attrs: { type: "button" }, on: { click: () => decide("confirm") } }),
        h("button", { class: "dt-btn", text: "忽略", attrs: { type: "button" }, on: { click: () => decide("ignore") } }));
    } else if (link.status === "confirmed") {
      note.append(h("p", { class: "dt-success", text: "这条连接你已经接受过了。" }),
        h("button", { class: "dt-btn", text: "去项目里看看", attrs: { type: "button" }, on: { click: () => hooks.accepted(target) } }));
    } else {
      note.append(h("p", { class: "dt-success", text: "这条发现已被忽略。" }));
    }
    const first = link.method_gid && link.method_gid === link.b.gid ? [link.b, link.a] : [link.a, link.b];
    box.append(mapHost, h("p", { class: "dt-reason", text: link.reason }),
      h("div", { class: "dt-pair" }, first.map((sd) => quoteCard(sd, { method: true }))), actions, note);
    return box;
  }

  async function viewDiscover(token) {
    const data = await api("/api/discoveries" + scopeQuery("?"));
    if (stale(token)) return;
    let list = data.discoveries;
    let currentId = state.route.sub || null;
    const listEl = h("div", { class: "dt-list", attrs: { role: "list", "aria-label": "待看的发现" } });
    const pane = h("div", { class: "dt-card dt-detail", attrs: { "aria-live": "polite" } });
    const intro = h("p", { class: "dt-lede" });

    const renderList = () => {
      intro.textContent = list.length ? `有 ${list.length} 条发现在等你看看。点开一条，对照两边的原话，再决定要不要接受。` : "这一批都看完了。";
      listEl.replaceChildren(...list.map((l) => h("div", { attrs: { role: "listitem" } }, discoveryCard(l, (x) => open(x.link_id), l.link_id === currentId))));
    };
    const hooks = {
      decided: (link) => { list = list.filter((x) => x.link_id !== link.link_id); },
      next: null,
    };
    const open = async (id) => {
      currentId = id;
      try {
        const detail = await api(`/api/discoveries/${enc(id)}`);
        if (stale(token)) return;
        const index = list.findIndex((x) => x.link_id === id);
        const following = list[index + 1] || list[index - 1] || null;
        const local = {
          accepted: (pid) => { closeDrawer(); goProject(pid); },
          decided: (link, which) => { hooks.decided(link, which); renderList(); },
          next: () => { closeDrawer(); const target = list.find((x) => following && x.link_id === following.link_id); if (target) open(target.link_id); },
        };
        const content = discoveryDetail(detail, local);
        if (isNarrow()) {
          openDrawer({ title: "这两段记录可能有关", content, onClose: () => { renderList(); } });
        } else {
          pane.replaceChildren(content);
          renderList();
        }
      } catch (err) { toast(err.message, true); }
    };

    if (!list.length) {
      mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "发现" }), emptyState("暂时没有新的发现", "等你记下更多想法，食梦貘会继续留意，有联系时会第一时间告诉你。")));
      return;
    }
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "发现" }), intro,
      h("div", { class: "dt-discover" }, listEl, isNarrow() ? null : pane)));
    renderList();
    if (currentId && list.some((x) => x.link_id === currentId)) open(currentId);
    else if (!isNarrow()) { currentId = list[0].link_id; open(currentId); }
  }

  async function viewStarmap(token) {
    const graph = await api("/api/graph");
    if (stale(token)) return;
    if (!graph.nodes.length) { mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "星图" }), emptyState("星图还是空的", "导入一些对话后，这里就会亮起第一批星星。"))); return; }
    const side = h("aside", { class: "dt-card", attrs: { "aria-live": "polite", "aria-label": "所选内容" } }, h("p", { class: "dt-muted", text: "点一颗星星，看看它背后的原话和连接。" }));
    const hits = h("div", { class: "dt-hits", attrs: { "aria-live": "polite" } });
    const handlers = { openDiscovery: (id) => { closeDrawer(); location.hash = `#discover/${id}`; } };
    const show = async (n) => {
      try {
        const ref = n.is_hub ? `project:${n.project_id}` : n.node_id;
        const detail = await api(`/api/graph/nodes/${enc(n.project_id)}/${enc(ref)}`);
        if (stale(token)) return;
        const content = nodeDetail(detail, handlers);
        if (isNarrow()) openDrawer({ title: "这颗星星", content });
        else side.replaceChildren(content);
      } catch (err) { toast(err.message, true); }
    };
    const map = createStarMap({ nodes: graph.nodes, edges: graph.edges, onSelect: show });
    const input = h("input", { attrs: { type: "search", placeholder: "搜索关键词，定位星星", "aria-label": "搜索星图", autocomplete: "off" } });
    let found = [];
    let cursor = 0;
    let timer = null;
    const runSearch = async () => {
      const q = input.value.trim();
      if (!q) { found = []; map.mark(null); hits.replaceChildren(); return; }
      try {
        const res = await api(`/api/graph/search?q=${enc(q)}`);
        if (stale(token) || input.value.trim() !== q) return;
        found = res.nodes.filter((n) => map.nodeEls.has(n.id));
        cursor = 0;
        map.mark(found.map((n) => n.id));
        hits.replaceChildren(...(found.length
          ? found.slice(0, 8).map((n) => h("button", { class: "dt-chip", text: `${n.type_label} · ${n.label}`, attrs: { type: "button" }, on: { click: () => { map.centerOn(n.id); map.select(n.id); } } }))
          : [h("span", { class: "dt-muted", text: "没有找到相关的星星。" })]));
        if (found.length) map.centerOn(found[0].id);
      } catch (err) { toast(err.message, true); }
    };
    input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(runSearch, 250); });
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && found.length) { ev.preventDefault(); cursor = (cursor + 1) % found.length; map.centerOn(found[cursor].id); }
    });
    const c = graph.counts;
    mainEl.replaceChildren(h("div", { class: "dt-page" },
      h("h1", { text: "星图" }),
      h("p", { class: "dt-lede", text: `${c.projects} 个项目、${c.knowledge + c.inspiration + c.project} 条记忆连成的星图。拖动可以平移，滚轮或双指缩放，点一颗星星看详情。` }),
      h("div", { class: "dt-starbar" }, input), hits,
      h("div", { class: "dt-star-layout" }, h("div", { class: "dt-starwrap" }, map.el), side)));
  }

  async function viewLibrary(token) {
    const filters = { type: "", project: state.scope, q: "" };
    const results = h("div", { class: "dt-grid", attrs: { "aria-live": "polite" } });
    const count = h("p", { class: "dt-meta" });
    const chips = h("div", { class: "dt-row", attrs: { role: "group", "aria-label": "按类型筛选" } });
    const select = h("select", { attrs: { "aria-label": "按项目筛选" } },
      h("option", { text: "全部项目", attrs: { value: "" } }),
      ...state.overview.map((p) => h("option", { text: p.name, attrs: { value: p.project_id, selected: p.project_id === filters.project } })));
    const input = h("input", { attrs: { type: "search", placeholder: "在记忆里搜索", "aria-label": "搜索记忆库", autocomplete: "off" } });
    const drawChips = () => chips.replaceChildren(...[["", "全部"], ...TYPES.map(([v, l]) => [v, l])].map(([v, l]) =>
      h("button", { class: "dt-chip", text: l, attrs: { type: "button", "aria-pressed": String(filters.type === v) }, on: { click: () => { filters.type = v; drawChips(); load(); } } })));
    let seq = 0;
    const load = async () => {
      const mine = ++seq;
      const qs = new URLSearchParams();
      for (const [k, v] of Object.entries(filters)) if (v) qs.set(k, v);
      try {
        const data = await api("/api/library?" + qs.toString());
        if (stale(token) || mine !== seq) return;
        count.textContent = `共 ${data.total} 条`;
        results.replaceChildren(...(data.items.length ? data.items.map(libraryCard) : [emptyState("没有找到相关的记忆", "换个关键词，或者放宽筛选条件试试。")]));
      } catch (err) { count.textContent = ""; results.replaceChildren(h("p", { class: "dt-error", text: err.message })); }
    };
    let timer = null;
    input.addEventListener("input", () => { filters.q = input.value.trim(); clearTimeout(timer); timer = setTimeout(load, 250); });
    select.addEventListener("change", () => { filters.project = select.value; load(); });
    drawChips();
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "记忆库" }),
      h("p", { class: "dt-lede", text: "你所有的知识和灵感都在这里，可以按类型、项目和关键词翻找。" }),
      degradedBanner(),
      h("div", { class: "dt-filters" }, chips, select, input), count, results));
    await load();
  }

  function stepsEditor(p, onSaved, placeholder) {
    const area = h("textarea", { class: "dt-steps", attrs: { id: `steps-${p.project_id}`, maxlength: 2000, rows: 4, placeholder: placeholder || "接下来想做什么？写在这里，下次回来还在。" } });
    area.value = p.next_steps || "";
    const status = h("span", { class: "dt-meta", attrs: { "aria-live": "polite" }, text: p.next_steps_updated_at ? `上次保存：${fmtDate(p.next_steps_updated_at)}` : "" });
    const save = h("button", { class: "dt-btn primary", text: "保存", attrs: { type: "button" } });
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        const res = await api(`/api/projects/${enc(p.project_id)}/next-steps`, { method: "POST", body: { next_steps: area.value } });
        area.value = res.next_steps;
        status.textContent = "已保存";
        toast("「下一步」已保存");
        if (onSaved) onSaved(res);
      } catch (err) { status.textContent = err.message; toast(err.message, true); }
      save.disabled = false;
    });
    return h("div", {}, h("label", { class: "dt-label", text: "下一步", attrs: { for: `steps-${p.project_id}` } }), area, h("div", { class: "dt-row" }, save, status));
  }

  function projectCard(p, onSaved) {
    return h("article", { class: "dt-card" },
      h("h2", { text: p.name }),
      h("p", { class: "dt-meta", text: `知识 ${p.counts.knowledge} · 灵感 ${p.counts.inspiration} · 项目记录 ${p.counts.project}` }),
      h("p", { class: "dt-meta", text: `已接受的连接 ${p.confirmed_links} 条，其中带来跨项目复用 ${p.reused_links} 次` + (p.pending ? ` · ${p.pending} 条发现待看` : "") }),
      h("p", {}, h("a", { text: "打开这个项目", attrs: { href: `#projects/${enc(p.project_id)}` } })),
      p.readonly ? h("p", { class: "dt-meta", text: "这些记录还没有归入项目，只能查看。" }) : stepsEditor(p, onSaved));
  }

  async function viewProjects(token) {
    const data = await api("/api/projects-overview");
    if (stale(token)) return;
    state.overview = data.projects;
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "项目" }),
      h("p", { class: "dt-lede", text: "每个项目留一句「下一步」，回来时一眼就知道从哪里接着做。" }),
      data.projects.length ? h("div", { class: "dt-grid" }, data.projects.map((p) => projectCard(p))) : emptyState("还没有项目", "导入一些对话后，它们会按对话分成项目，出现在这里。")));
  }

  /** One project: the methods it received, its persistent next steps, and recent memories. */
  async function viewProjectPage(token, pid) {
    const data = await api(`/api/project-view/${enc(pid)}`);
    if (stale(token)) return;
    const p = data.project;
    const attached = data.attached.map((a) => {
      const other = a.counterpart;
      return h("article", { class: "dt-card dt-suggest" },
        h("p", { class: "dt-reason", text: a.reason }),
        h("div", { class: "dt-row" }, typeBadge(other.type, other.type_label), h("strong", { text: `来自「${other.project_name}」` })),
        a.method_text && a.from_other ? h("p", { class: "dt-method", text: `接过来的做法：${a.method_text}` }) : null,
        h("p", { class: "dt-quote", text: other.quote || other.text }),
        provenanceLine(other),
        h("p", { class: "dt-meta", text: `接受于 ${fmtDate(a.decided_at)}` }));
    });
    const hint = data.attached.find((a) => a.method_text && a.from_other);
    const memories = data.memories.map((m) => h("div", { class: "dt-card" },
      h("div", { class: "dt-row" }, typeBadge(m.type, m.type_label), h("span", { class: "dt-meta", text: fmtDate(m.time) + (m.raw ? " · 原话" : "") })),
      h("p", { class: "dt-text", text: m.text })));
    mainEl.replaceChildren(h("div", { class: "dt-page" },
      h("p", {}, h("a", { text: "← 所有项目", attrs: { href: "#projects" } })),
      h("h1", { text: p.name }),
      h("p", { class: "dt-lede", text: `知识 ${p.counts.knowledge} · 灵感 ${p.counts.inspiration} · 已接受的连接 ${p.confirmed_links} 条` }),
      h("section", {}, h("h2", { class: "dt-section-title", text: "接过来的做法" }),
        attached.length ? h("div", { class: "dt-attached", attrs: { id: "dt-attached" } }, attached) : h("p", { class: "dt-muted", text: "还没有从别的项目接过来的做法。到「发现」里看看有没有可以接受的。" })),
      h("section", { class: "dt-card" }, h("h2", { class: "dt-section-title", text: "下一步" }),
        stepsEditor(p, null, hint ? `例如：把「${hint.method_text.slice(0, 24)}」试到这里` : undefined)),
      h("section", {}, h("h2", { class: "dt-section-title", text: "最近的记录" }),
        memories.length ? h("div", { class: "dt-grid" }, memories) : h("p", { class: "dt-muted", text: "这个项目里还没有记录。" }))));
  }

  function reviewStory(r, yearBox) {
    const c = r.counts;
    const total = c.knowledge + c.inspiration + c.project;
    if (!total && !r.links.confirmed) return emptyState("这里还很安静", "等你记下第一批想法，回顾页会把它们的故事慢慢讲给你听。");
    const story = h("div", { class: "dt-story" });
    const span = r.span.first_at
      ? `从 ${fmtDate(r.span.first_at)} 到 ${fmtDate(r.span.last_at)}，一共 ${r.span.days} 天。`
      : "";
    story.append(h("section", {}, h("h2", { text: "这段日子" }),
      h("p", { text: `${span}你在 ${c.projects} 个项目里，留下了 ${c.knowledge} 条知识和 ${c.inspiration} 条灵感。` })));
    const reuse = r.links.cross_project;
    story.append(h("section", {}, h("h2", { text: "悄悄长出的联系" }),
      h("p", { text: r.links.confirmed ? `你接受了 ${r.links.confirmed} 条连接。` : "你还没有接受过连接。" }),
      reuse ? h("p", { text: `其中 ${reuse} 次，是把一个项目里学到的东西，带进了另一个项目。` }) : null,
      r.links.pending ? h("p", { text: `还有 ${r.links.pending} 条发现在等你看看。` }) : null,
      r.links.pending ? h("a", { text: "去看看", attrs: { href: "#discover" } }) : null));
    story.append(h("section", {}, h("h2", { text: "正在做的事" }),
      h("div", { class: "dt-grid" }, r.projects.map((p) => h("div", { class: "dt-card" }, h("strong", { text: p.name }),
        p.next_steps ? h("p", { class: "dt-text", text: p.next_steps }) : h("p", { class: "dt-muted", text: "还没有写下一步。" }))))));
    if (r.milestones.length) {
      story.append(h("section", {}, h("h2", { text: "一路走来" }),
        h("ul", { class: "dt-milestones" }, r.milestones.map((m) => h("li", {}, h("span", { text: m.text }), h("div", { class: "dt-meta", text: fmtDate(m.at) }))))));
    }
    story.append(h("section", {}, h("h2", { text: "年度报告" }),
      h("p", { text: "想看的话再点开，不看也完全没关系。" }), yearBox));
    return story;
  }

  async function viewReview(token) {
    const r = await api("/api/review");
    if (stale(token)) return;
    const yearBox = h("div", { attrs: { "aria-live": "polite" } });
    const button = h("button", { class: "dt-btn", text: "看看年度报告（可选）", attrs: { type: "button", "aria-expanded": "false" } });
    button.addEventListener("click", () => {
      const open = button.getAttribute("aria-expanded") === "true";
      button.setAttribute("aria-expanded", String(!open));
      if (open) { yearBox.replaceChildren(); return; }
      yearBox.replaceChildren(r.yearly
        ? h("p", { text: `${r.yearly.year} 年，你新记下了 ${r.yearly.memories_added} 条记忆，接受了 ${r.yearly.links_confirmed} 条连接。` })
        : h("p", { class: "dt-muted", text: "还没有足够的记录，年度报告即将推出。" }));
    });
    const wrap = h("div", {}, button, yearBox);
    mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "回顾" }),
      h("p", { class: "dt-lede", text: "慢慢翻一翻，你一路都做了些什么。" }), reviewStory(r, wrap)));
  }

  async function viewAdmin(token) {
    if (isSample()) {
      mainEl.replaceChildren(h("div", { class: "dt-page" }, h("h1", { text: "高级管理" }),
        h("p", { class: "dt-lede", text: "示例模式里不提供高级管理，免得把示例和你的真实记忆混在一起。" }),
        h("button", { class: "dt-btn primary", text: "回到我的记忆", attrs: { type: "button" }, on: { click: () => leaveSample() } })));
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
    return { view: VIEWS[view] ? view : "home", sub: rest.join("/") };
  }

  function renderNav() {
    document.getElementById("dt-nav").replaceChildren(...NAV.filter(([id]) => !(isSample() && id === "admin")).map(([id, label]) =>
      h("a", { class: id === "admin" ? "secondary" : "", text: label, attrs: { href: `#${id}`, "aria-current": state.route.view === id ? "page" : null } })));
  }

  function renderModeBar() {
    const bar = document.getElementById("dt-modebar");
    if (isSample()) {
      bar.replaceChildren(h("div", { class: "dt-mode sample" },
        h("strong", { text: SAMPLE_BANNER }),
        h("button", { class: "dt-btn small", text: "回到我的记忆", attrs: { type: "button" }, on: { click: () => leaveSample() } })));
      return;
    }
    const st = state.status;
    bar.replaceChildren(h("div", { class: "dt-mode personal" },
      h("strong", { text: "我的记忆" }),
      st && st.sample_exists
        ? h("button", { class: "dt-btn small", text: "看看示例", attrs: { type: "button" }, on: { click: () => startSample() } })
        : h("button", { class: "dt-btn small", text: "试用示例", attrs: { type: "button" }, on: { click: () => startSample() } })));
  }

  function setMode(mode) {
    state.mode = mode === "sample" ? "sample" : "personal";
    try { sessionStorage.setItem(MODE_KEY, state.mode); } catch (err) { /* private mode */ }
    state.scope = "";
  }

  async function leaveSample() {
    setMode("personal");
    await refreshShell();
    location.hash = "#home";
    await render();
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
      if (state.route.view === "projects" && state.route.sub) await viewProjectPage(token, decodeURIComponent(state.route.sub));
      else await VIEWS[state.route.view](token);
    } catch (err) {
      if (!stale(token)) mainEl.replaceChildren(h("section", { class: "dt-card" }, h("p", { class: "dt-error", text: err.message })));
    }
  }

  /** Reload what the header depends on: which space, what it holds, which projects exist. */
  async function refreshShell() {
    const select = document.getElementById("dt-project");
    try { state.status = await api("/api/status"); } catch (err) { state.status = null; }
    try {
      state.overview = (await api("/api/projects-overview")).projects;
    } catch (err) { state.overview = []; }
    let remembered = "";
    try { remembered = sessionStorage.getItem("dreamtapir.scope") || ""; } catch (err) { /* private mode */ }
    if (!state.scope) state.scope = state.overview.some((p) => p.project_id === remembered) ? remembered : "";
    if (!state.overview.some((p) => p.project_id === state.scope)) state.scope = "";
    select.replaceChildren(h("option", { text: "全部项目", attrs: { value: "" } }),
      ...state.overview.map((p) => h("option", { text: p.name, attrs: { value: p.project_id, selected: p.project_id === state.scope } })));
    renderModeBar();
  }

  function setupTheme() {
    const select = document.getElementById("dt-theme");
    let theme = "almanac";
    try { theme = localStorage.getItem("dreamtapir.theme") || theme; } catch (err) { /* private mode */ }
    if (!THEMES.some(([id]) => id === theme)) theme = "almanac";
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
    try { state.mode = sessionStorage.getItem(MODE_KEY) === "sample" ? "sample" : "personal"; } catch (err) { state.mode = "personal"; }
    await refreshShell();
    document.getElementById("dt-project").addEventListener("change", (ev) => {
      state.scope = ev.target.value;
      try { sessionStorage.setItem("dreamtapir.scope", state.scope); } catch (err) { /* private mode */ }
      render();
    });
    window.addEventListener("hashchange", render);
    await render();
  }

  globalThis.DreamTapirUI = { layoutNodes, createStarMap, quoteCard, discoveryCard, nodeDetail, libraryCard, reviewStory, projectCard, discoveryDetail, fmtDate, provenanceLine };
  if (typeof document !== "undefined" && document.getElementById && document.getElementById("main")) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
  }
}());
