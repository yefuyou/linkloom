/* LinkLoom 记忆演变看板。原生 JS，无构建步骤。
 * 所有来自记忆库的文本都经 textContent / createTextNode 写入 DOM，
 * 这里从不把数据拼成 HTML 字符串。 */
(function () {
  "use strict";

  const UNKNOWN = "未知";
  const KIND_LABELS = {
    idea: "想法", code_decision: "代码决策", preference: "偏好",
    project_state: "项目状态", profile: "个人档案", fact: "事实",
  };
  const EPISTEMIC_LABELS = {
    confirmed_decision: "已确认的决定", idea: "想法",
    implementation_observation: "实现观察", unverified: "未核实",
  };
  const ACTION_LABELS = {
    ADD: "新增", SUPERSEDE: "取代", COEXIST: "并存", DISCARD: "丢弃",
    NORMALIZE: "时间归一", PROMOTE: "升入 L0", DEMOTE: "移出 L0",
    PIN: "锁定", UNPIN: "解除锁定", ROLLBACK: "回滚",
  };
  const DREAM_LABELS = {
    succeeded: "整理成功", noop: "无新内容", failed: "整理失败",
    locked: "已有整理在进行", stale: "结果已过期", running: "进行中",
  };
  const TRIGGER_LABELS = { dream: "整理", import: "导入", rollback: "回滚", pin: "锁定" };
  const SECTION_LABELS = { profile: "置顶 · 个人档案与 Pin", active: "当前活跃", directory: "主题目录" };
  const VIEWS = [
    ["home", "工作台"], ["timeline", "想法与代码时间线"], ["snapshots", "Dream 快照 Diff"],
    ["l0", "L0 顶层预算"], ["settings", "设置"],
  ];

  // ---- DOM helpers -----------------------------------------------------------

  /** h("div", {class, text, attrs, on}, ...children): children are nodes or strings. */
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    const p = props || {};
    if (p.class) el.className = p.class;
    if (p.text !== undefined && p.text !== null) el.textContent = String(p.text);
    for (const [k, v] of Object.entries(p.attrs || {})) {
      if (v !== false && v !== null && v !== undefined) el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const [k, fn] of Object.entries(p.on || {})) el.addEventListener(k, fn);
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      el.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return el;
  }

  const text = (value) => (value === null || value === undefined || value === "" ? UNKNOWN : String(value));

  function fmtTime(iso) {
    if (!iso) return UNKNOWN;
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  const badge = (label, extra) => h("span", { class: "badge" + (extra ? " " + extra : ""), text: label });
  const shortId = (id) => (id ? String(id).slice(0, 8) : UNKNOWN);

  function countsLabel(counts) {
    const parts = Object.entries(counts || {}).map(([a, n]) => `${ACTION_LABELS[a] || a} ${n}`);
    return parts.length ? parts.join(" · ") : "";
  }

  // ---- API -------------------------------------------------------------------

  async function api(path, options) {
    const opts = options || {};
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (err) {
      throw Object.assign(new Error("无法连接本地服务"), { status: 0 });
    }
    let data = {};
    try { data = await res.json(); } catch (err) { /* keep empty */ }
    if (!res.ok) throw Object.assign(new Error(data.error || `请求失败（${res.status}）`), { status: res.status, code: data.code });
    return data;
  }

  const enc = encodeURIComponent;
  const projectPath = (pid, rest) => `/api/projects/${enc(pid)}${rest}`;

  // ---- dialogs and toast ------------------------------------------------------

  function toast(message, isError) {
    const box = document.getElementById("toast");
    if (!box) return;
    box.textContent = message;
    box.className = "toast show" + (isError ? " error" : "");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { box.className = "toast"; }, 5000);
  }

  /** Modal confirmation. `expect` makes the user type that exact string first. */
  function confirmDialog(opts) {
    return new Promise((resolve) => {
      const dialog = h("dialog", { class: "dialog", attrs: { "aria-labelledby": "dlg-title" } });
      const confirmBtn = h("button", { class: "btn" + (opts.danger ? " danger" : " primary"), text: opts.confirmLabel || "确认", attrs: { type: "button" } });
      const cancelBtn = h("button", { class: "btn", text: "取消", attrs: { type: "button" } });
      let input = null;
      const body = [h("h2", { text: opts.title, attrs: { id: "dlg-title" } }), ...(opts.paragraphs || []).map((t) => h("p", { text: t }))];
      if (opts.expect) {
        input = h("input", { class: "text-input", attrs: { type: "text", autocomplete: "off", spellcheck: "false", "aria-label": `输入 ${opts.expect} 以确认` } });
        confirmBtn.disabled = true;
        input.addEventListener("input", () => { confirmBtn.disabled = input.value !== opts.expect; });
        body.push(h("label", { class: "field" }, h("span", { class: "label", text: "请输入项目 ID 以确认：" }), h("code", { class: "mono expect", text: opts.expect }), input));
      }
      body.push(h("div", { class: "dialog-actions" }, cancelBtn, confirmBtn));
      dialog.append(...body);
      let result = false;
      confirmBtn.addEventListener("click", () => { result = true; dialog.close(); });
      cancelBtn.addEventListener("click", () => dialog.close());
      dialog.addEventListener("close", () => { dialog.remove(); resolve(result); });
      document.body.appendChild(dialog);
      dialog.showModal();
      (input || cancelBtn).focus();
    });
  }

  async function copyText(value) {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch (err) { /* fall back below */ }
    const area = h("textarea", { class: "offscreen", attrs: { "aria-hidden": "true", readonly: true } });
    area.value = value;
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
    area.remove();
    return ok;
  }

  async function copyHandoff(value) {
    if (await copyText(value)) { toast("已复制，可粘贴到新会话"); return; }
    const area = h("textarea", { class: "text-input handoff-text", attrs: { readonly: true, rows: 12, "aria-label": "交接摘要" } });
    area.value = value;
    const close = h("button", { class: "btn", text: "关闭", attrs: { type: "button" } });
    const dialog = h("dialog", { class: "dialog" }, h("h2", { text: "请手动复制" }), h("p", { text: "浏览器不允许自动写入剪贴板。请选中全部文字后复制。" }), area, h("div", { class: "dialog-actions" }, close));
    close.addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => dialog.remove());
    document.body.appendChild(dialog);
    dialog.showModal();
    area.select();
  }

  // ---- renderers (pure: data in, element out) ----------------------------------

  function renderDreamStatus(dream) {
    const latest = dream && dream.latest;
    const success = dream && dream.last_success;
    const rows = [];
    const row = (label, value, mono) => rows.push(h("div", { class: "kv" }, h("dt", { text: label }), h("dd", { class: mono ? "mono" : "", text: value })));
    const box = h("section", { class: "status", attrs: { "aria-labelledby": "status-h" } },
      h("h2", { class: "section-label", text: "最近整理", attrs: { id: "status-h" } }));
    if (!latest) {
      box.append(h("p", { class: "unknown", text: "尚未运行过整理。运行 linkloom dream 后，这里会显示结果。" }));
      return box;
    }
    const failed = latest.status === "failed" || latest.status === "stale";
    box.append(h("p", { class: "status-line" + (failed ? " failed" : "") },
      badge(DREAM_LABELS[latest.status] || latest.status, failed ? "bad" : latest.status === "succeeded" ? "ok" : ""),
      h("span", { class: "mono", text: ` ${fmtTime(latest.finished_at || latest.started_at)}` })));
    if (failed) {
      row("本次失败时间", fmtTime(latest.finished_at || latest.started_at), true);
      row("失败原因", text(latest.error));
      if (success) {
        const snap = success.snapshot || {};
        row("上次成功时间", fmtTime(success.finished_at || success.started_at), true);
        row("保留的摘要", [snap.version ? `v${snap.version}` : UNKNOWN, snap.summary || countsLabel(snap.changes) || UNKNOWN].join(" · "));
      } else {
        row("上次成功", "没有成功记录");
      }
    } else {
      row("开始", fmtTime(latest.started_at), true);
      row("完成", fmtTime(latest.finished_at), true);
      if (success && success.snapshot) row("产出快照", `v${success.snapshot.version} · ${countsLabel(success.snapshot.changes) || UNKNOWN}`);
    }
    box.append(h("dl", { class: "kvs" }, rows));
    if (failed) box.append(h("p", { class: "note", text: "整理失败不会改变当前记忆。下方交接摘要仍是上次成功整理的结果。" }));
    return box;
  }

  function renderHandoff(handoff) {
    const wrap = h("div", { class: "handoff-body" });
    for (const section of handoff.sections) {
      const imported = section.key === "imported";
      const items = section.items.length
        ? section.items.map((item) => h("li", { class: section.key === "evidence" ? "mono" : "", text: item }))
        : [h("li", { class: "unknown", text: UNKNOWN })];
      wrap.append(h("section", { class: "handoff-section" + (imported ? " imported" : ""), attrs: { "data-section": section.key } },
        h("h3", { text: section.title }),
        imported ? h("p", { class: "tag-note", text: "来自导入，尚未确认" }) : null,
        h("ul", {}, items)));
    }
    return wrap;
  }

  function renderEpisode(ep) {
    const where = ep.source_path ? `${ep.source_path}:${text(ep.line_start)}-${text(ep.line_end)}` : UNKNOWN;
    return h("figure", { class: "episode" },
      h("figcaption", { class: "mono" },
        h("span", { class: "where", text: where }),
        h("span", { text: ` · ${text(ep.source)} · ${text(ep.actor)}/${text(ep.origin)} · ${fmtTime(ep.occurred_at || ep.recorded_at)}` }),
        h("span", { text: ` · 会话 ${text(ep.session_id)} · 已脱敏 ${ep.redaction_count || 0} 处` })),
      h("pre", { class: "snippet", text: ep.snippet === null ? UNKNOWN : ep.snippet }),
      ep.truncated ? h("p", { class: "note", text: "原文较长，仅显示前部。" }) : null);
  }

  function renderEvidence(data) {
    const box = h("div", { class: "evidence" });
    const chain = data.chain || [];
    for (const version of chain) {
      const current = version.node_id === data.node_id;
      box.append(h("div", { class: "evidence-version" },
        h("p", { class: "section-label", text: current ? "当前结论的依据" : "旧结论的依据" }),
        h("p", { class: "evidence-claim", text: version.text }),
        version.episodes.length ? version.episodes.map(renderEpisode) : h("p", { class: "unknown", text: "没有可追溯的原文（未知）" })));
    }
    if (!chain.length) box.append(h("p", { class: "unknown", text: UNKNOWN }));
    return box;
  }

  function renderTimelineEntry(entry, handlers) {
    const hooks = handlers || {};
    const previous = entry.previous || [];
    const old = previous.length ? previous[previous.length - 1] : null;
    const shift = h("p", { class: "shift" },
      old ? h("span", { class: "old", text: old.text }) : null,
      old ? h("span", { class: "arrow", text: " → ", attrs: { "aria-label": "演变为" } }) : null,
      h("span", { class: "new", text: entry.current.text }));
    const evidenceBox = h("div", { class: "evidence-slot", attrs: { hidden: true } });
    const toggle = h("button", { class: "btn small", text: "查看原文依据", attrs: { type: "button", "aria-expanded": "false" } });
    toggle.addEventListener("click", async () => {
      const open = toggle.getAttribute("aria-expanded") === "true";
      if (open) {
        evidenceBox.hidden = true;
        toggle.setAttribute("aria-expanded", "false");
        toggle.textContent = "查看原文依据";
        return;
      }
      toggle.setAttribute("aria-expanded", "true");
      toggle.textContent = "收起原文依据";
      evidenceBox.hidden = false;
      if (!evidenceBox.firstChild && hooks.loadEvidence) {
        evidenceBox.append(h("p", { class: "muted", text: "正在读取…" }));
        try {
          evidenceBox.replaceChildren(renderEvidence(await hooks.loadEvidence(entry)));
        } catch (err) {
          evidenceBox.replaceChildren(h("p", { class: "error-text", text: err.message }));
        }
      }
    });
    const actions = h("div", { class: "actions" }, toggle);
    if (entry.status === "active" && hooks.pin) {
      if (entry.pin_scope === "none") {
        const scope = h("select", { class: "select small", attrs: { "aria-label": "锁定范围" } },
          h("option", { text: "仅锁定 L1", attrs: { value: "l1" } }), h("option", { text: "置顶到 L0", attrs: { value: "l0" } }));
        actions.append(scope, h("button", { class: "btn small", text: "锁定 Pin", attrs: { type: "button" }, on: { click: () => hooks.pin(entry, scope.value) } }));
      } else {
        actions.append(h("button", { class: "btn small", text: `解除锁定（${entry.pin_scope}）`, attrs: { type: "button" }, on: { click: () => hooks.unpin(entry) } }));
      }
    }
    const src = entry.source;
    return h("article", { class: "entry status-" + entry.status_key, attrs: { "data-node-id": entry.node_id } },
      h("header", {},
        h("h3", { class: "topic", text: entry.topic || UNKNOWN }),
        h("div", { class: "badges" },
          badge(entry.status_label, "s-" + entry.status_key),
          badge(KIND_LABELS[entry.kind] || entry.kind),
          badge(EPISTEMIC_LABELS[entry.epistemic_status] || entry.epistemic_status),
          entry.pin_scope !== "none" ? badge(`pin:${entry.pin_scope}`, "pin") : null)),
      shift,
      old && old.reason ? h("p", { class: "reason", text: `原因：${old.reason}` }) : null,
      h("dl", { class: "meta mono" },
        h("div", {}, h("dt", { text: "生效" }), h("dd", { text: fmtTime(entry.effective_at) })),
        h("div", {}, h("dt", { text: "记录" }), h("dd", { text: fmtTime(entry.recorded_at) })),
        h("div", {}, h("dt", { text: "来源" }), h("dd", { text: src ? `v${src.version} · ${TRIGGER_LABELS[src.trigger] || src.trigger} · ${shortId(src.snapshot_id)}` : UNKNOWN })),
        h("div", {}, h("dt", { text: "会话" }), h("dd", { text: entry.session_ids && entry.session_ids.length ? entry.session_ids.join(", ") : UNKNOWN }))),
      actions, evidenceBox);
  }

  function renderChange(change) {
    // Show changelog payloads as readable "字段：值" lines instead of raw JSON.
    const FIELD_LABELS = {
      text: "内容", object: "取值", subject: "主题", predicate: "关系", status: "状态",
      pin_scope: "锁定范围", in_l0: "在 L0 中", valid_from: "生效开始", valid_to: "生效结束",
      time_expression: "原文时间表达", anchor: "时间锚点", source: "归一来源",
      epistemic_status: "认识论状态", head: "回滚前 HEAD", target: "回滚目标", version: "版本",
      superseded_by: "被取代为", kind: "类型",
    };
    const VALUE_LABELS = {
      active: "生效中", superseded: "已被取代", archived: "已归档", none: "未锁定",
      l1: "锁定 L1", l0: "置顶 L0", true: "是", false: "否",
    };
    const fmtValue = (v) => {
      if (v === null || v === undefined || v === "") return "—";
      if (typeof v === "boolean") return VALUE_LABELS[String(v)];
      if (typeof v === "object") return JSON.stringify(v);
      const s = String(v);
      return VALUE_LABELS[s] && !/^\d/.test(s) ? `${VALUE_LABELS[s]}（${s}）` : s;
    };
    const pretty = (v) => {
      if (v === null || v === undefined) return "—";
      if (typeof v !== "object" || Array.isArray(v)) return fmtValue(v);
      const lines = Object.entries(v).map(([k, val]) => `${FIELD_LABELS[k] || k}：${fmtValue(val)}`);
      return lines.length ? lines.join("\n") : "—";
    };
    return h("article", { class: "change" },
      h("header", {},
        badge(change.action, "act-" + change.action.toLowerCase()),
        h("span", { class: "gloss", text: ACTION_LABELS[change.action] || "" }),
        change.node_id ? h("code", { class: "mono id", text: shortId(change.node_id) }) : null),
      change.node_text ? h("p", { class: "node-text", text: change.node_text }) : null,
      h("div", { class: "before-after" },
        h("div", {}, h("p", { class: "section-label", text: "之前" }), h("pre", { class: "mono diff-before", text: pretty(change.before) })),
        h("div", {}, h("p", { class: "section-label", text: "之后" }), h("pre", { class: "mono diff-after", text: pretty(change.after) }))),
      h("p", { class: "reason", text: `原因：${text(change.reason)}` }),
      h("p", { class: "mono ids", text: `依据：${change.episode_ids && change.episode_ids.length ? change.episode_ids.join(", ") : UNKNOWN}` }));
  }

  function renderL0(data) {
    const pct = Math.min(100, (data.token_count / data.token_budget) * 100);
    const pinPct = Math.min(100, (data.pinned_token_count / data.pinned_token_cap) * 100);
    const meter = (label, value, max, percent, warn) => {
      const bar = h("div", { class: "meter" + (warn ? " warn" : ""), attrs: { role: "meter", "aria-valuemin": 0, "aria-valuemax": max, "aria-valuenow": value, "aria-label": label } }, h("span", { class: "fill" }));
      bar.firstChild.style.width = `${percent}%`;
      return h("div", { class: "meter-row" }, h("p", { class: "meter-label" }, h("span", { text: label }), h("span", { class: "mono", text: `${value} / ${max} tokens` })), bar);
    };
    const wrap = h("div", { class: "l0" },
      meter("L0 总占用", data.token_count, data.token_budget, pct, pct >= 90),
      meter("其中 Pin 到 L0 的占用（上限）", data.pinned_token_count, data.pinned_token_cap, pinPct, pinPct >= 90),
      h("p", { class: "note", text: `计数方式：${text(data.counter)}。超出预算的条目按最近更新时间截断，Pin 除外。` }));
    for (const section of data.sections) {
      wrap.append(h("section", { class: "l0-section" },
        h("h3", { text: SECTION_LABELS[section.section] || section.section }),
        section.entries.length
          ? h("ul", { class: "l0-list" }, section.entries.map((e) => h("li", {},
            h("span", { class: "l0-text", text: e.text }),
            e.pin_scope !== "none" ? badge(`pin:${e.pin_scope}`, "pin") : null,
            h("span", { class: "mono tokens", text: `${e.token_estimate} tokens` }))))
          : h("p", { class: "unknown", text: "空" })));
    }
    return wrap;
  }

  // ---- app ----------------------------------------------------------------------

  const state = { projects: [], pid: null, view: "home", backend: null, token: 0 };
  let mainEl = null;

  function show(node) { mainEl.replaceChildren(node); }
  function showError(err) {
    const children = [h("p", { class: "error-text", text: err.message })];
    if (err.status === 403) children.push(h("p", {}, h("a", { text: "前往设置重新授权", attrs: { href: "#admin/settings" } })));
    show(h("section", { class: "notice" }, children));
  }

  function emptyState(title, body) {
    return h("section", { class: "empty" }, h("h2", { text: title }), h("p", { text: body }));
  }

  async function renderHome(pid, token) {
    const data = await api(projectPath(pid, "/overview"));
    if (token !== state.token) return;
    state.backend = data.backend;
    const page = h("div", { class: "page home" },
      h("h1", { text: data.project.name || data.project.project_id }),
      h("p", { class: "lede mono", text: data.head ? `HEAD · v${data.head.version} · ${fmtTime(data.head.created_at)}` : "还没有记忆快照" }));
    page.append(renderDreamStatus(data.dream));
    if (!data.has_memory) {
      page.append(emptyState("还没有可交接的记忆", "先导入既有的对话记录，或授权采集后运行 linkloom dream。完成后，这里会出现可以复制给下一个 AI 的交接摘要。"));
    } else {
      const copy = h("button", { class: "btn primary", text: "复制到新会话", attrs: { type: "button" }, on: { click: () => copyHandoff(data.handoff.text) } });
      page.append(h("section", { class: "handoff", attrs: { "aria-labelledby": "handoff-h" } },
        h("div", { class: "section-head" }, h("h2", { class: "section-label", text: "交接摘要", attrs: { id: "handoff-h" } }), copy),
        renderHandoff(data.handoff)));
    }
    show(page);
  }

  async function renderTimeline(pid, token, kind) {
    const data = await api(projectPath(pid, "/timeline") + (kind ? `?kind=${enc(kind)}` : ""));
    if (token !== state.token) return;
    const reload = () => renderTimeline(pid, state.token, kind).catch(showError);
    const chips = h("div", { class: "chips", attrs: { role: "group", "aria-label": "按类型筛选" } },
      [["", "全部"], ...Object.entries(KIND_LABELS)].map(([value, label]) =>
        h("button", { class: "chip", text: label, attrs: { type: "button", "aria-pressed": String((kind || "") === value) }, on: { click: () => { state.token += 1; renderTimeline(pid, state.token, value).catch(showError); } } })));
    const hooks = {
      loadEvidence: (entry) => api(projectPath(pid, `/nodes/${enc(entry.node_id)}/evidence`)),
      pin: async (entry, scope) => {
        try { await api(projectPath(pid, `/nodes/${enc(entry.node_id)}/pin`), { method: "POST", body: { scope } }); toast("已锁定，生成了新快照"); reload(); } catch (err) { toast(err.message, true); }
      },
      unpin: async (entry) => {
        try { await api(projectPath(pid, `/nodes/${enc(entry.node_id)}/unpin`), { method: "POST", body: {} }); toast("已解除锁定，生成了新快照"); reload(); } catch (err) { toast(err.message, true); }
      },
    };
    const list = data.entries.length
      ? h("div", { class: "entries" }, data.entries.map((e) => renderTimelineEntry(e, hooks)))
      : emptyState("这里还没有条目", kind ? "当前类型下没有记忆，换一个类型试试。" : "还没有任何记忆演变记录。");
    show(h("div", { class: "page" }, h("h1", { text: "想法与代码时间线" }), h("p", { class: "lede", text: "最新的在前。每条记录都能回到 L2 原文。" }), chips, list));
  }

  async function renderSnapshots(pid, token, selected) {
    const data = await api(projectPath(pid, "/snapshots"));
    if (token !== state.token) return;
    if (!data.snapshots.length) { show(h("div", { class: "page" }, h("h1", { text: "Dream 快照 Diff" }), emptyState("还没有快照", "运行一次整理后，这里会像 git log 一样列出每个版本。"))); return; }
    const current = selected || data.snapshots[0].snapshot_id;
    const detail = h("div", { class: "diff-pane", attrs: { "aria-live": "polite" } }, h("p", { class: "muted", text: "正在读取…" }));
    const rollbackFor = async (snap) => {
      const ok = await confirmDialog({
        title: `回滚到 v${snap.version}？`,
        paragraphs: [
          `这会创建一个新的快照，内容与 v${snap.version}（${shortId(snap.snapshot_id)}）相同，并成为新的 HEAD。`,
          "现有历史全部保留，L2 原文不会被删除。当前 HEAD 中被撤销的结论会留下标记，避免之后被同一份证据重新写回。",
        ],
        confirmLabel: "创建回滚快照",
      });
      if (!ok) return;
      try {
        await api(projectPath(pid, `/snapshots/${enc(snap.snapshot_id)}/rollback`), { method: "POST", body: { confirm: true } });
        toast("已回滚：新快照已成为 HEAD");
        state.token += 1;
        renderSnapshots(pid, state.token, null).catch(showError);
      } catch (err) { toast(err.message, true); }
    };
    const items = data.snapshots.map((snap) => h("li", { class: "commit" + (snap.snapshot_id === current ? " selected" : "") },
      h("button", { class: "commit-main", attrs: { type: "button", "aria-current": snap.snapshot_id === current ? "true" : null }, on: { click: () => { state.token += 1; renderSnapshots(pid, state.token, snap.snapshot_id).catch(showError); } } },
        h("span", { class: "mono sha", text: shortId(snap.snapshot_id) }),
        h("span", { class: "commit-title", text: `v${snap.version} · ${TRIGGER_LABELS[snap.trigger] || snap.trigger}` }),
        snap.is_head ? badge("HEAD", "ok") : null,
        h("span", { class: "mono when", text: fmtTime(snap.created_at) }),
        h("span", { class: "counts", text: snap.summary || countsLabel(snap.changes) || "没有变更记录" })),
      snap.is_head ? null : h("button", { class: "btn small", text: "回滚到此", attrs: { type: "button" }, on: { click: () => rollbackFor(snap) } })));
    show(h("div", { class: "page" }, h("h1", { text: "Dream 快照 Diff" }), h("p", { class: "lede", text: "每次整理、锁定或回滚都会生成一个不可变的快照。" }),
      h("div", { class: "split" }, h("ol", { class: "log" }, items), detail)));
    try {
      const diff = await api(projectPath(pid, `/snapshots/${enc(current)}/diff`));
      if (token !== state.token) return;
      detail.replaceChildren(
        h("h2", { class: "section-label", text: `v${diff.snapshot.version} 的变更` }),
        ...(diff.changes.length ? diff.changes.map(renderChange) : [h("p", { class: "unknown", text: "这个快照没有记录变更。" })]));
    } catch (err) { detail.replaceChildren(h("p", { class: "error-text", text: err.message })); }
  }

  async function renderL0View(pid, token) {
    const data = await api(projectPath(pid, "/l0"));
    if (token !== state.token) return;
    show(h("div", { class: "page" }, h("h1", { text: "L0 顶层预算" }), h("p", { class: "lede", text: "新会话启动时预加载的内容。硬顶 2000 tokens，其中 Pin 最多 1400。" }), data.snapshot_id ? renderL0(data) : emptyState("L0 为空", "还没有快照。")));
  }

  function switchRow(label, hint, checked, onToggle) {
    const sw = h("button", { class: "switch", attrs: { type: "button", role: "switch", "aria-checked": String(checked), "aria-label": label } }, h("span", { class: "knob" }));
    sw.addEventListener("click", () => onToggle(sw.getAttribute("aria-checked") !== "true"));
    return h("div", { class: "setting" }, h("div", {}, h("p", { class: "setting-title", text: label }), h("p", { class: "note", text: hint })), sw);
  }

  async function renderSettings(pid, token) {
    const s = await api(projectPath(pid, "/settings"));
    if (token !== state.token) return;
    const update = async (patch) => {
      try { await api(projectPath(pid, "/settings"), { method: "POST", body: patch }); toast("设置已保存"); await loadProjects(); } catch (err) { toast(err.message, true); }
    };
    const purge = async () => {
      const ok = await confirmDialog({
        title: "清除这个项目的记忆",
        paragraphs: [
          "将删除该项目在 LinkLoom 中的原文副本、派生节点、快照、索引和整理记录，且无法恢复，回滚也无法找回。",
          "你的源日志文件和外部备份不受影响。重新授权前不会再次采集这个项目。",
        ],
        confirmLabel: "永久清除", danger: true, expect: pid,
      });
      if (!ok) return;
      try { await api(projectPath(pid, "/purge"), { method: "POST", body: { confirm: pid } }); toast("项目记忆已清除"); state.pid = null; await loadProjects(); } catch (err) { toast(err.message, true); }
    };
    show(h("div", { class: "page" }, h("h1", { text: "设置" }),
      h("section", {}, h("h2", { class: "section-label", text: "授权" }),
        switchRow("允许采集", "关闭后，该项目的记忆不再显示，也不会被读取或整理。", s.collection_authorized, (v) => update({ collection_authorized: v })),
        switchRow("允许外发", "默认关闭。开启后，才允许把这个项目的内容发送给外部模型。", s.egress_authorized, (v) => update({ egress_authorized: v }))),
      h("section", { class: "danger-zone" }, h("h2", { class: "section-label", text: "清除项目" }),
        h("p", { text: "清除会删除 LinkLoom 内该项目的全部记忆。需要再次确认并输入项目 ID。" }),
        h("button", { class: "btn danger", text: "清除项目记忆…", attrs: { type: "button" }, on: { click: purge } }))));
  }

  async function render() {
    state.token += 1;
    const token = state.token;
    renderTabs();
    if (!state.pid) {
      show(emptyState("还没有项目", "先导入既有的对话记录，或授权采集一个项目；完成后它会出现在这里。"));
      return;
    }
    show(h("p", { class: "muted", text: "正在载入…" }));
    try {
      const views = { home: renderHome, timeline: (p, t) => renderTimeline(p, t, ""), snapshots: (p, t) => renderSnapshots(p, t, null), l0: renderL0View, settings: renderSettings };
      await views[state.view](state.pid, token);
    } catch (err) {
      if (token === state.token) {
        showError(err);
      }
    }
  }

  let tabsEl = null;
  let selectEl = null;

  function renderTabs() {
    tabsEl.replaceChildren(...VIEWS.map(([id, label]) =>
      h("a", { class: "tab", text: label, attrs: { href: `#admin/${id}`, "aria-current": state.view === id ? "page" : null } })));
  }

  async function loadProjects() {
    const data = await api("/api/projects");
    state.projects = data.projects;
    state.backend = data.backend;
    const remembered = sessionStorage.getItem("linkloom.project");
    const ids = state.projects.map((p) => p.project_id);
    state.pid = [state.pid, data.default_project, remembered, ids[0]].find((id) => id && ids.includes(id)) || null;
    selectEl.replaceChildren(...state.projects.map((p) => h("option", { text: `${p.name || p.project_id}${p.authorized ? "" : "（已撤销采集）"}`, attrs: { value: p.project_id, selected: p.project_id === state.pid } })));
    selectEl.disabled = !state.projects.length;
    await render();
  }

  /** Mount the engineering views (工作台, 时间线, 快照 Diff, L0, 设置) into `root`. */
  function mountAdmin(root, opts) {
    const wanted = opts && opts.view;
    state.view = VIEWS.some(([v]) => v === wanted) ? wanted : "home";
    selectEl = h("select", { attrs: { id: "project-select", "aria-label": "选择项目" } });
    selectEl.addEventListener("change", (event) => {
      state.pid = event.target.value;
      try { sessionStorage.setItem("linkloom.project", state.pid); } catch (err) { /* private mode */ }
      render();
    });
    tabsEl = h("nav", { class: "tabs", attrs: { id: "tabs", "aria-label": "高级管理视图" } });
    mainEl = h("div", { class: "admin-main", attrs: { id: "admin-main" } }, h("p", { class: "muted", text: "正在载入…" }));
    root.replaceChildren(
      h("p", { class: "note", text: "这里保留了面向开发者的完整视图，日常使用不需要进来。" }),
      h("div", { class: "project-picker" }, h("label", { class: "label", text: "项目", attrs: { for: "project-select" } }), selectEl),
      tabsEl, mainEl);
    return loadProjects().catch((err) => show(h("section", { class: "notice" }, h("p", { class: "error-text", text: err.message }))));
  }

  const exported = { h, renderHandoff, renderTimelineEntry, renderEvidence, renderChange, renderL0, renderDreamStatus, confirmDialog, mountAdmin };
  if (typeof globalThis !== "undefined") globalThis.LinkLoomUI = exported;
}());
