/* AIFlow workflow editor. Hydrates from the JSON API, drives AFCanvas, and
   renders every block's config panel straight from its schema — new blocks
   need zero edits here. */
(function () {
  "use strict";
  const AF = window.AF, el = AF.el;

  const root = document.getElementById("editor-root");
  if (!root) return;
  const WF_ID = root.dataset.workflowId;
  const WF_UUID = root.dataset.workflowUuid;

  /* ── state ─────────────────────────────────────────────────────── */
  const S = {
    specs: {},        // type → spec
    portTypes: [],
    wf: null,
    credentials: [],
    providers: {},    // id → meta
    kbs: [],
    workflows: [],
    settings: {},
    canvas: null,
    dirty: false,
    saving: false,
    pollTimer: null,
  };

  function markDirty() {
    S.dirty = true;
    setSaveState("Unsaved changes");
  }
  function setSaveState(text) {
    const n = document.querySelector(".savestate");
    if (n) n.textContent = text;
  }

  /* ── boot ──────────────────────────────────────────────────────── */
  async function boot() {
    let blocks;
    try {
      const res = await Promise.all([
        AF.api("/api/blocks/"),
        AF.api("/api/workflows/" + WF_ID + "/"),
        AF.api("/api/credentials/"),
        AF.api("/api/providers/"),
        AF.api("/api/kb/"),
        AF.api("/api/workflows/"),
        AF.api("/api/settings/"),
      ]);
      blocks = res[0]; S.wf = res[1]; S.credentials = res[2];
      (res[3] || []).forEach(function (p) { S.providers[p.id] = p; });
      S.kbs = res[4] || []; S.workflows = res[5] || []; S.settings = res[6] || {};
    } catch (e) {
      AF.toast("Failed to load editor: " + e.message, true);
      return;
    }
    S.portTypes = blocks.port_types || [];
    (blocks.categories || []).forEach(function (cat) {
      cat.blocks.forEach(function (b) { S.specs[b.key] = b; });
    });

    S.canvas = new window.AFCanvas(document.getElementById("canvas"), {
      specs: S.specs,
      onSelect: renderPanel,
      onChange: markDirty,
    });
    S.canvas.load(S.wf.graph || { nodes: [], edges: [] });
    S.dirty = false;
    setSaveState("Saved");

    renderPalette(blocks.categories || []);
    bindTopbar();
    renderPanel(null);
  }

  /* ── palette ───────────────────────────────────────────────────── */
  function renderPalette(categories) {
    const pal = document.getElementById("palette");
    pal.innerHTML = "";
    categories.forEach(function (cat) {
      pal.appendChild(el("div", { class: "nav-label" }, cat.name));
      cat.blocks.forEach(function (spec) {
        const item = el("div", {
          class: "pal-item", draggable: "true", title: spec.description || "",
        }, [el("span", { class: "ic" }, spec.icon || "▣"), el("span", {}, spec.label)]);
        item.addEventListener("click", function () { addAtCenter(spec.key); });
        item.addEventListener("dragstart", function (e) {
          e.dataTransfer.setData("text/aiflow-block", spec.key);
          e.dataTransfer.effectAllowed = "copy";
        });
        pal.appendChild(item);
      });
    });
    const cv = document.getElementById("canvas");
    cv.addEventListener("dragover", function (e) {
      if (e.dataTransfer.types.indexOf("text/aiflow-block") !== -1) e.preventDefault();
    });
    cv.addEventListener("drop", function (e) {
      const type = e.dataTransfer.getData("text/aiflow-block");
      if (!type) return;
      e.preventDefault();
      const p = S.canvas.toWorld(e.clientX, e.clientY);
      S.canvas.addNode(type, Math.round(p.x - 94), Math.round(p.y - 20));
    });
  }

  let cascade = 0;
  function addAtCenter(type) {
    const cv = document.getElementById("canvas");
    const r = cv.getBoundingClientRect();
    const p = S.canvas.toWorld(r.left + r.width / 2, r.top + r.height / 2);
    cascade = (cascade + 1) % 7;
    S.canvas.addNode(type, Math.round(p.x - 94 + cascade * 22),
                     Math.round(p.y - 40 + cascade * 22));
  }

  /* ── config panel ──────────────────────────────────────────────── */
  function renderPanel(sel) {
    const panel = document.getElementById("cfgpanel");
    panel.innerHTML = "";

    if (!sel) {
      panel.appendChild(el("p", { class: "eyebrow" }, "Pipeline"));
      panel.appendChild(el("h3", { style: "margin:0 0 8px" }, S.wf.name));
      const desc = el("textarea", { rows: 3, placeholder: "Description…" });
      desc.value = S.wf.description || "";
      desc.addEventListener("change", async function () {
        try {
          S.wf = await AF.api("/api/workflows/" + WF_ID + "/",
            { method: "PATCH", json: { description: desc.value } });
        } catch (e) { AF.toast(e.message, true); }
      });
      panel.appendChild(el("label", { class: "f" }, [el("span", {}, "Description"), desc]));
      panel.appendChild(el("p", { class: "blockdesc" },
        "Click a block to configure it. Drag from a port dot to wire blocks " +
        "together. Scroll to zoom, drag the background to pan, Delete removes " +
        "the selection."));
      panel.appendChild(el("button", { class: "btn sm", onclick: openVariables }, "Variables…"));
      return;
    }

    if (sel.kind === "edge") {
      const ed = S.canvas.edges.get(sel.uid);
      if (!ed) return;
      panel.appendChild(el("p", { class: "eyebrow" }, "Wire"));
      panel.appendChild(el("p", { class: "blockdesc" },
        nodeName(ed.source) + " · " + ed.source_port + "  →  " +
        nodeName(ed.target) + " · " + ed.target_port));
      panel.appendChild(el("button", {
        class: "btn sm danger",
        onclick: function () { S.canvas.removeEdge(sel.uid); },
      }, "Delete wire"));
      return;
    }

    const node = S.canvas.nodes.get(sel.uid);
    if (!node) return;
    const spec = S.specs[node.type];

    panel.appendChild(el("p", { class: "eyebrow" }, spec.label));
    const nameIn = el("input", { type: "text", value: node.name });
    nameIn.addEventListener("input", function () {
      S.canvas.setNodeName(node.uid, nameIn.value);
      markDirty();
    });
    panel.appendChild(el("label", { class: "f" }, [el("span", {}, "Name"), nameIn]));
    if (spec.description) panel.appendChild(el("p", { class: "blockdesc" }, spec.description));

    const plain = [], advanced = [];
    (spec.config || []).forEach(function (f) { (f.advanced ? advanced : plain).push(f); });
    plain.forEach(function (f) { panel.appendChild(renderField(node, spec, f)); });
    if (advanced.length) {
      const box = el("div", {});
      advanced.forEach(function (f) { box.appendChild(renderField(node, spec, f)); });
      panel.appendChild(el("details", { class: "adv" },
        [el("summary", {}, "Advanced"), box]));
    }

    panel.appendChild(el("hr", {}));
    panel.appendChild(el("button", {
      class: "btn sm danger",
      onclick: function () { S.canvas.removeNode(node.uid); },
    }, "Delete block"));
  }

  function nodeName(uid) {
    const n = S.canvas.nodes.get(uid);
    return n ? n.name : uid;
  }

  function setCfg(node, key, value, refreshPorts) {
    node.config[key] = value;
    markDirty();
    if (refreshPorts) S.canvas.refreshNodePorts(node.uid);
  }

  function wrap(field, control, extraHelp) {
    const kids = [el("span", {}, field.label)];
    kids.push(control);
    const help = extraHelp || field.help;
    if (help) kids.push(el("span", { class: "help" }, help));
    return el("label", { class: "f" }, kids);
  }

  /* One renderer per config type — driven entirely by the block schema. */
  function renderField(node, spec, f) {
    const refresh = !!spec.dynamic_ports && (f.type === "fields" || f.type === "routes");
    const cur = node.config[f.key];

    switch (f.type) {
      case "textarea": {
        const t = el("textarea", { rows: f.rows || 4, placeholder: f.placeholder || "" });
        t.value = cur === undefined || cur === null ? "" : cur;
        t.addEventListener("change", function () { setCfg(node, f.key, t.value); });
        return wrap(f, t);
      }
      case "number": {
        const i = el("input", { type: "number", placeholder: f.placeholder || "" });
        if (f.min !== undefined) i.min = f.min;
        if (f.max !== undefined) i.max = f.max;
        if (f.step !== undefined) i.step = f.step;
        i.value = cur === undefined || cur === null ? "" : cur;
        i.addEventListener("change", function () {
          setCfg(node, f.key, i.value === "" ? null : Number(i.value));
        });
        return wrap(f, i);
      }
      case "checkbox": {
        const c = el("input", { type: "checkbox" });
        c.checked = !!cur;
        c.addEventListener("change", function () { setCfg(node, f.key, c.checked); });
        return el("label", { class: "checkrow" }, [c, el("span", {}, f.label)]);
      }
      case "select": {
        const s = el("select", {});
        (f.options || []).forEach(function (o) {
          s.appendChild(el("option", { value: o.value }, o.label));
        });
        s.value = cur === undefined || cur === null ? (f.default || "") : cur;
        s.addEventListener("change", function () { setCfg(node, f.key, s.value); });
        return wrap(f, s);
      }
      case "json": {
        const t = el("textarea", { rows: f.rows || 5, placeholder: f.placeholder || "{}" });
        t.value = cur === undefined || cur === null ? "" :
          (typeof cur === "string" ? cur : AF.jdump(cur));
        t.addEventListener("change", function () {
          const raw = t.value.trim();
          if (!raw) { setCfg(node, f.key, null); t.style.borderColor = ""; return; }
          try {
            setCfg(node, f.key, JSON.parse(raw));
            t.style.borderColor = "";
          } catch (e) {
            t.style.borderColor = "var(--red)";
            AF.toast(f.label + ": invalid JSON", true);
          }
        });
        return wrap(f, t);
      }
      case "keyvalue": return kvEditor(node, f, cur);
      case "credential": return credentialPicker(node, f, cur);
      case "model": return modelPicker(node, spec, f, cur);
      case "kb": {
        const s = el("select", {});
        s.appendChild(el("option", { value: "" }, "— select a knowledge base —"));
        S.kbs.forEach(function (kb) {
          s.appendChild(el("option", { value: kb.id }, kb.name));
        });
        s.value = cur === undefined || cur === null ? "" : String(cur);
        s.addEventListener("change", function () {
          setCfg(node, f.key, s.value ? Number(s.value) : null);
        });
        return wrap(f, s, S.kbs.length ? f.help : "No knowledge bases yet — create one under Knowledge.");
      }
      case "workflow": {
        const s = el("select", {});
        s.appendChild(el("option", { value: "" }, "— select a pipeline —"));
        S.workflows.forEach(function (w) {
          if (String(w.id) === String(WF_ID)) return; // no self-reference
          s.appendChild(el("option", { value: w.id }, w.name));
        });
        s.value = cur === undefined || cur === null ? "" : String(cur);
        s.addEventListener("change", function () {
          setCfg(node, f.key, s.value ? Number(s.value) : null);
        });
        return wrap(f, s);
      }
      case "fields": return fieldsDesigner(node, f, refresh);
      case "routes": return routesDesigner(node, f, refresh);
      case "tools": return toolsDesigner(node, f, cur);
      case "agents": return agentsDesigner(node, f);
      default: { // text
        const i = el("input", { type: "text", placeholder: f.placeholder || "" });
        i.value = cur === undefined || cur === null ? "" : cur;
        i.addEventListener("change", function () { setCfg(node, f.key, i.value); });
        return wrap(f, i);
      }
    }
  }

  function credentialPicker(node, f, cur) {
    const s = el("select", {});
    s.appendChild(el("option", { value: "" }, "— select credential —"));
    const matches = S.credentials.filter(function (c) {
      return !f.capability || (c.capabilities || []).indexOf(f.capability) !== -1;
    });
    matches.forEach(function (c) {
      s.appendChild(el("option", { value: c.id },
        c.name + " · " + (S.providers[c.provider] ? S.providers[c.provider].label : c.provider)));
    });
    s.value = cur === undefined || cur === null ? "" : String(cur);
    s.addEventListener("change", function () {
      setCfg(node, f.key, s.value ? Number(s.value) : null);
      // model suggestions depend on the chosen provider
      renderPanel({ kind: "node", uid: node.uid });
    });
    const help = matches.length ? f.help :
      "No " + (f.capability || "") + " credentials yet — add one under Credentials.";
    return wrap(f, s, help);
  }

  function modelPicker(node, spec, f, cur) {
    // suggestions come from the provider of the node's chosen credential
    let providerMeta = null;
    const credField = (spec.config || []).find(function (c) { return c.type === "credential"; });
    if (credField) {
      const cred = S.credentials.find(function (c) {
        return String(c.id) === String(node.config[credField.key]);
      });
      if (cred) providerMeta = S.providers[cred.provider] || null;
    }
    let models = [];
    if (providerMeta) {
      const key = (f.capability || "chat") + "_models";
      models = providerMeta[key] || [];
    }
    const listId = "dl_" + node.uid + "_" + f.key;
    const i = el("input", { type: "text", list: listId,
      placeholder: f.placeholder || (models[0] || "model id") });
    i.value = cur === undefined || cur === null ? "" : cur;
    i.addEventListener("change", function () { setCfg(node, f.key, i.value); });
    const dl = el("datalist", { id: listId },
      models.map(function (m) { return el("option", { value: m }); }));
    const box = el("div", {}, [i, dl]);
    return wrap(f, box, f.help ||
      (models.length ? "" : "Pick a credential first to see model suggestions."));
  }

  function kvEditor(node, f, cur) {
    const obj = (cur && typeof cur === "object" && !Array.isArray(cur)) ? cur : {};
    const box = el("div", {});
    const rows = [];
    function commit() {
      const next = {};
      rows.forEach(function (r) { if (r.k.value.trim()) next[r.k.value.trim()] = r.v.value; });
      setCfg(node, f.key, next);
    }
    const addBtn = el("button", { class: "btn sm ghost", type: "button",
      onclick: function () { addRow("", ""); } }, "+ Add row");
    box.appendChild(addBtn);
    function addRow(k, v) {
      const ki = el("input", { type: "text", placeholder: "key", value: k });
      const vi = el("input", { type: "text", placeholder: "value", value: v === undefined ? "" : v });
      const row = { k: ki, v: vi };
      rows.push(row);
      const rowEl = el("div", { class: "kvrow" }, [ki, vi,
        el("button", { class: "btn sm ghost rowdel", type: "button",
          onclick: function () {
            rows.splice(rows.indexOf(row), 1); rowEl.remove(); commit();
          } }, "✕")]);
      [ki, vi].forEach(function (inp) {
        inp.addEventListener("change", commit);
      });
      box.insertBefore(rowEl, addBtn);
    }
    Object.keys(obj).forEach(function (k) { addRow(k, obj[k]); });
    return wrap(f, box);
  }

  const FIELD_TYPES = ["text", "number", "boolean", "json", "list", "file"];

  function fieldsDesigner(node, f, refresh) {
    const list = Array.isArray(node.config[f.key]) ? node.config[f.key] : [];
    const box = el("div", {});
    function commit() { setCfg(node, f.key, list.slice(), refresh); }
    function draw() {
      box.innerHTML = "";
      list.forEach(function (row, idx) {
        const key = el("input", { type: "text", placeholder: "key", value: row.key || "" });
        const typ = el("select", { class: "mini" }, FIELD_TYPES.map(function (t) {
          return el("option", { value: t }, t);
        }));
        typ.value = row.type || "text";
        const req = el("input", { type: "checkbox", title: "required" });
        req.checked = !!row.required;
        const del = el("button", { class: "btn sm ghost rowdel", type: "button",
          onclick: function () { list.splice(idx, 1); commit(); draw(); } }, "✕");
        key.addEventListener("change", function () { row.key = key.value.trim(); row.label = row.label || row.key; commit(); });
        typ.addEventListener("change", function () { row.type = typ.value; commit(); });
        req.addEventListener("change", function () { row.required = req.checked; commit(); });
        box.appendChild(el("div", { class: "fieldrow" }, [key, typ, req, del]));
      });
      box.appendChild(el("button", { class: "btn sm ghost", type: "button",
        onclick: function () {
          list.push({ key: "", type: "text", label: "", required: false, default: "" });
          draw();
        } }, "+ Add field"));
    }
    draw();
    return wrap(f, box, f.help);
  }

  function routesDesigner(node, f, refresh) {
    const list = Array.isArray(node.config[f.key]) ? node.config[f.key] : [];
    const box = el("div", {});
    function commit() { setCfg(node, f.key, list.slice(), refresh); }
    function draw() {
      box.innerHTML = "";
      list.forEach(function (row, idx) {
        const key = el("input", { type: "text", placeholder: "branch key", class: "mini", value: row.key || "" });
        const expr = el("input", { type: "text",
          placeholder: "expression / description", value: row.expression || row.description || "" });
        const del = el("button", { class: "btn sm ghost rowdel", type: "button",
          onclick: function () { list.splice(idx, 1); commit(); draw(); } }, "✕");
        key.addEventListener("change", function () { row.key = key.value.trim(); row.label = row.key; commit(); });
        expr.addEventListener("change", function () {
          row.expression = expr.value; row.description = expr.value; commit();
        });
        box.appendChild(el("div", { class: "fieldrow" }, [key, expr, del]));
      });
      box.appendChild(el("button", { class: "btn sm ghost", type: "button",
        onclick: function () {
          list.push({ key: "", label: "", expression: "", description: "" });
          draw();
        } }, "+ Add branch"));
    }
    draw();
    return wrap(f, box, f.help);
  }

  const BUILTIN_TOOLS = [
    { key: "calculator", label: "Calculator (safe math)" },
    { key: "http_get", label: "HTTP GET (fetch a URL)" },
    { key: "kb_search", label: "Knowledge-base search" },
    { key: "now", label: "Current date/time" },
  ];

  function toolsDesigner(node, f, cur) {
    const val = (cur && typeof cur === "object") ? cur : { builtin: [], custom: [] };
    if (!Array.isArray(val.builtin)) val.builtin = [];
    if (!Array.isArray(val.custom)) val.custom = [];
    const box = el("div", {});
    BUILTIN_TOOLS.forEach(function (t) {
      const c = el("input", { type: "checkbox" });
      c.checked = val.builtin.indexOf(t.key) !== -1;
      c.addEventListener("change", function () {
        const i = val.builtin.indexOf(t.key);
        if (c.checked && i === -1) val.builtin.push(t.key);
        if (!c.checked && i !== -1) val.builtin.splice(i, 1);
        setCfg(node, f.key, val);
      });
      box.appendChild(el("label", { class: "checkrow" }, [c, el("span", {}, t.label)]));
    });
    const t = el("textarea", { rows: 4,
      placeholder: '[{"name":"weather","description":"…","url":"https://…?q={input}"}]' });
    t.value = val.custom.length ? AF.jdump(val.custom) : "";
    t.addEventListener("change", function () {
      const raw = t.value.trim();
      if (!raw) { val.custom = []; setCfg(node, f.key, val); t.style.borderColor = ""; return; }
      try {
        const parsed = JSON.parse(raw);
        val.custom = Array.isArray(parsed) ? parsed : [];
        setCfg(node, f.key, val);
        t.style.borderColor = "";
      } catch (e) {
        t.style.borderColor = "var(--red)";
        AF.toast("Custom tools: invalid JSON", true);
      }
    });
    box.appendChild(el("label", { class: "f", style: "margin-top:8px" },
      [el("span", {}, "Custom HTTP tools (JSON)"), t]));
    return wrap(f, box, f.help);
  }

  function agentsDesigner(node, f) {
    const list = Array.isArray(node.config[f.key]) ? node.config[f.key] : [];
    const box = el("div", {});
    function commit() { setCfg(node, f.key, list.slice()); }
    function draw() {
      box.innerHTML = "";
      list.forEach(function (row, idx) {
        const name = el("input", { type: "text", placeholder: "Name", class: "mini", value: row.name || "" });
        const role = el("input", { type: "text", placeholder: "Role / system prompt", value: row.role || "" });
        const del = el("button", { class: "btn sm ghost rowdel", type: "button",
          onclick: function () { list.splice(idx, 1); commit(); draw(); } }, "✕");
        name.addEventListener("change", function () { row.name = name.value; commit(); });
        role.addEventListener("change", function () { row.role = role.value; commit(); });
        box.appendChild(el("div", { class: "fieldrow" }, [name, role, del]));
      });
      box.appendChild(el("button", { class: "btn sm ghost", type: "button",
        onclick: function () { list.push({ name: "", role: "" }); draw(); } }, "+ Add agent"));
    }
    draw();
    return wrap(f, box, f.help || "Each agent may override credential/model via Import/Export JSON; defaults above apply otherwise.");
  }

  /* ── topbar actions ────────────────────────────────────────────── */
  function bindTopbar() {
    const nameIn = document.querySelector(".wfname");
    nameIn.value = S.wf.name;
    nameIn.addEventListener("change", async function () {
      try {
        S.wf = await AF.api("/api/workflows/" + WF_ID + "/",
          { method: "PATCH", json: { name: nameIn.value } });
        AF.toast("Renamed");
      } catch (e) { AF.toast(e.message, true); }
    });

    document.getElementById("btn-save").addEventListener("click", save);
    document.getElementById("btn-validate").addEventListener("click", validate);
    document.getElementById("btn-run").addEventListener("click", openRun);
    document.getElementById("btn-deploy").addEventListener("click", openDeploy);
    document.getElementById("btn-versions").addEventListener("click", openVersions);
    document.getElementById("btn-export").addEventListener("click", doExport);
    document.querySelectorAll(".edit-topbar button").forEach(function (b) { b.disabled = false; });

    window.addEventListener("keydown", function (e) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault(); save();
      }
    });
    window.addEventListener("beforeunload", function (e) {
      if (S.dirty) { e.preventDefault(); e.returnValue = ""; }
    });
  }

  async function save() {
    if (S.saving) return;
    S.saving = true;
    setSaveState("Saving…");
    try {
      const g = S.canvas.serialize();
      S.wf = await AF.api("/api/workflows/" + WF_ID + "/graph/",
        { method: "PUT", json: g });
      S.dirty = false;
      setSaveState("Saved");
    } catch (e) {
      setSaveState("Save failed");
      AF.toast(e.message, true);
    }
    S.saving = false;
  }

  async function validate() {
    if (S.dirty) await save();
    try {
      const res = await AF.api("/api/workflows/" + WF_ID + "/validate/");
      const body = el("div", {});
      if (!res.errors.length && !res.warnings.length) {
        body.appendChild(el("p", {}, "✓ No problems found — ready to run."));
      }
      res.errors.forEach(function (p) {
        body.appendChild(el("p", { style: "color:var(--red);margin:6px 0" }, "✕ " + p.message));
      });
      res.warnings.forEach(function (p) {
        body.appendChild(el("p", { style: "color:var(--amber);margin:6px 0" }, "△ " + p.message));
      });
      modal("Validation", body);
    } catch (e) { AF.toast(e.message, true); }
  }

  function doExport() {
    // navigate — backend serves JSON; use fetch + blob for a nice filename
    AF.api("/api/workflows/" + WF_ID + "/export/").then(function (data) {
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = el("a", { href: URL.createObjectURL(blob),
        download: (S.wf.name || "workflow").replace(/[^\w\- ]+/g, "") + ".aiflow.json" });
      document.body.appendChild(a); a.click(); a.remove();
    }).catch(function (e) { AF.toast(e.message, true); });
  }

  /* ── modal helper ──────────────────────────────────────────────── */
  function modal(title, bodyEl, opts) {
    opts = opts || {};
    const back = el("div", { class: "modal-back open" });
    const m = el("div", { class: "modal" + (opts.large ? " lg" : "") }, [
      el("div", { class: "modal-head" }, [
        el("p", { class: "eyebrow" }, title),
        el("button", { class: "x", onclick: close }, "✕"),
      ]),
      el("div", { class: "modal-body" }, bodyEl),
    ]);
    back.appendChild(m);
    back.addEventListener("pointerdown", function (e) { if (e.target === back) close(); });
    document.body.appendChild(back);
    function close() {
      if (opts.onClose) opts.onClose();
      back.remove();
    }
    return { close: close, el: m };
  }

  /* ── run modal ─────────────────────────────────────────────────── */
  function inputFields() {
    const fields = [];
    S.canvas.nodes.forEach(function (n) {
      if (n.type !== "input") return;
      (n.config.fields || []).forEach(function (f) { if (f.key) fields.push(f); });
    });
    return fields;
  }

  async function openRun() {
    if (S.dirty) await save();
    const fields = inputFields();
    const body = el("div", {});
    const controls = {};

    if (!fields.length) {
      body.appendChild(el("p", { class: "blockdesc" },
        "No Input block fields — the run starts with an empty payload."));
    }
    fields.forEach(function (f) {
      let c;
      if (f.type === "file") c = el("input", { type: "file" });
      else if (f.type === "boolean") c = el("input", { type: "checkbox" });
      else if (f.type === "number") c = el("input", { type: "number", value: f.default || "" });
      else if (f.type === "json" || f.type === "list")
        c = el("textarea", { rows: 3, placeholder: f.type === "list" ? "[…]" : "{…}" });
      else c = el("input", { type: "text", value: f.default || "" });
      controls[f.key] = { field: f, control: c };
      if (f.type === "boolean") {
        body.appendChild(el("label", { class: "checkrow" }, [c, el("span", {}, f.label || f.key)]));
      } else {
        body.appendChild(wrap({ label: (f.label || f.key) + (f.required ? " *" : "") }, c));
      }
    });

    const statusBox = el("div", { style: "margin-top:8px" });
    const goBtn = el("button", { class: "btn primary", onclick: go }, "Run pipeline");
    body.appendChild(el("div", { style: "display:flex;gap:8px;align-items:center;margin-top:6px" },
      [goBtn, statusBox]));

    const dlg = modal("Run “" + S.wf.name + "”", body, { onClose: stopPoll });

    async function go() {
      goBtn.disabled = true;
      try {
        const inputs = {};
        for (const key in controls) {
          const f = controls[key].field, c = controls[key].control;
          if (f.type === "file") {
            if (c.files && c.files[0]) {
              const fd = new FormData();
              fd.append("file", c.files[0]);
              inputs[key] = await AF.api("/api/runs/upload/", { method: "POST", multipart: fd });
            }
          } else if (f.type === "boolean") inputs[key] = c.checked;
          else if (f.type === "number") inputs[key] = c.value === "" ? null : Number(c.value);
          else inputs[key] = c.value;
        }
        const res = await AF.api("/api/workflows/" + WF_ID + "/run/",
          { method: "POST", json: { inputs: inputs } });
        statusBox.innerHTML = "";
        statusBox.appendChild(el("span", { class: "pill queued" }, "queued"));
        statusBox.appendChild(el("a", { href: "/runs/" + res.run_id + "/",
          style: "margin-left:10px" }, "Open run ↗"));
        S.canvas.clearStatuses();
        pollRun(res.run_id, statusBox, goBtn);
      } catch (e) {
        goBtn.disabled = false;
        if (e.data && e.data.validation) {
          statusBox.textContent = "";
          (e.data.validation.errors || []).forEach(function (p) {
            statusBox.appendChild(el("p", { style: "color:var(--red);margin:4px 0;font-size:12px" }, p.message));
          });
        }
        AF.toast(e.message, true);
      }
    }
  }

  function stopPoll() {
    if (S.pollTimer) { clearTimeout(S.pollTimer); S.pollTimer = null; }
  }

  const TERMINAL = { succeeded: 1, failed: 1, cancelled: 1 };

  function pollRun(runId, statusBox, goBtn) {
    stopPoll();
    async function tick() {
      let run;
      try { run = await AF.api("/api/runs/" + runId + "/"); }
      catch (e) { S.pollTimer = setTimeout(tick, 2000); return; }

      (run.steps || []).forEach(function (st) {
        const map = { running: "running", succeeded: "succeeded", failed: "failed",
                      waiting: "waiting", skipped: "skipped" };
        S.canvas.setNodeStatus(st.node_uid, map[st.status] || null);
      });
      const pill = statusBox.querySelector(".pill");
      if (pill) { pill.className = "pill " + run.status; pill.textContent = run.status.replace("_", " "); }

      if (TERMINAL[run.status]) {
        if (goBtn) goBtn.disabled = false;
        if (run.status === "failed" && run.error) AF.toast(run.error, true);
        return;
      }
      if (run.status === "waiting") {
        if (goBtn) goBtn.disabled = false;
        if (!statusBox.querySelector(".waitnote")) {
          statusBox.appendChild(el("span", { class: "waitnote",
            style: "margin-left:8px;color:var(--amber);font-size:12px" },
            "needs your approval → open the run"));
        }
      }
      S.pollTimer = setTimeout(tick, 1000);
    }
    tick();
  }

  /* ── deploy modal ──────────────────────────────────────────────── */
  async function openDeploy() {
    if (S.dirty) await save();
    const body = el("div", {});
    const tabBar = el("div", { class: "tabs" });
    const pane = el("div", {});
    body.appendChild(tabBar); body.appendChild(pane);
    const tabs = [
      { id: "api", label: "API", draw: drawApi },
      { id: "hook", label: "Webhook", draw: drawHook },
      { id: "sched", label: "Schedules", draw: drawSched },
    ];
    tabs.forEach(function (t, i) {
      const b = el("button", { class: "tab" + (i === 0 ? " active" : ""), onclick: function () {
        tabBar.querySelectorAll(".tab").forEach(function (x) { x.classList.remove("active"); });
        b.classList.add("active");
        t.draw();
      } }, t.label);
      tabBar.appendChild(b);
    });
    modal("Deploy “" + S.wf.name + "”", body, { large: true });
    drawApi();

    function codebox(text) {
      const pre = el("pre", { class: "io" }, text);
      const btn = el("button", { class: "btn sm copy", onclick: function () {
        navigator.clipboard.writeText(text).then(function () { AF.toast("Copied"); });
      } }, "Copy");
      return el("div", { class: "codebox" }, [pre, btn]);
    }

    async function drawApi() {
      pane.innerHTML = "Loading…";
      let keys;
      try { keys = await AF.api("/api/workflows/" + WF_ID + "/apikeys/"); }
      catch (e) { pane.textContent = e.message; return; }
      pane.innerHTML = "";
      pane.appendChild(el("p", { class: "blockdesc" },
        "POST JSON inputs to this pipeline from anywhere. Keys are shown once " +
        "on creation; only a hash is stored."));

      const base = location.origin + "/api/run/" + WF_UUID + "/";
      pane.appendChild(codebox(
        "# discover the input schema\n" +
        "curl -H 'X-API-Key: pk_…' " + base + "\n\n" +
        "# OpenAPI document for client generators\n" +
        "curl -H 'X-API-Key: pk_…' " + base + "openapi.json\n\n" +
        "# run and wait for the result\n" +
        "curl -X POST '" + base + "?sync=1' \\\n" +
        "  -H 'X-API-Key: pk_…' -H 'Content-Type: application/json' \\\n" +
        "  -d '" + JSON.stringify(exampleInputs()) + "'"));

      const list = el("div", { style: "margin:12px 0" });
      if (!keys.length) list.appendChild(el("p", { class: "blockdesc" }, "No keys yet."));
      keys.forEach(function (k) {
        list.appendChild(el("div", { class: "kvrow" }, [
          el("span", { style: "font-family:var(--mono);font-size:12px;flex:1" },
            k.prefix + "…  ·  " + k.name + "  ·  created " + AF.timeAgo(k.created_at)),
          el("button", { class: "btn sm danger", onclick: async function () {
            await AF.api("/api/workflows/" + WF_ID + "/apikeys/" + k.id + "/", { method: "DELETE" });
            drawApi();
          } }, "Revoke"),
        ]));
      });
      pane.appendChild(list);

      const nameIn = el("input", { type: "text", placeholder: "key name (e.g. zapier)", style: "flex:1" });
      pane.appendChild(el("div", { class: "kvrow" }, [
        nameIn,
        el("button", { class: "btn primary sm", onclick: async function () {
          try {
            const k = await AF.api("/api/workflows/" + WF_ID + "/apikeys/",
              { method: "POST", json: { name: nameIn.value || "default" } });
            pane.insertBefore(el("div", { class: "approvalcard" }, [
              el("p", { class: "eyebrow" }, "Copy this key now — it will not be shown again"),
              codebox(k.key),
            ]), pane.children[2]);
          } catch (e) { AF.toast(e.message, true); }
        } }, "Create key"),
      ]));
    }

    async function drawHook() {
      pane.innerHTML = "Loading…";
      let hook;
      try { hook = await AF.api("/api/workflows/" + WF_ID + "/webhook/"); }
      catch (e) { pane.textContent = e.message; return; }
      pane.innerHTML = "";
      pane.appendChild(el("p", { class: "blockdesc" },
        "Anyone with this URL can trigger the pipeline — the POSTed JSON " +
        "becomes the trigger payload ({{trigger.*}} and Input fields)."));

      if (hook.token) {
        const url = location.origin + hook.url;
        pane.appendChild(codebox("curl -X POST " + url + " \\\n" +
          "  -H 'Content-Type: application/json' -d '" +
          JSON.stringify(exampleInputs()) + "'"));
        pane.appendChild(el("p", { style: "margin:10px 0" }, [
          el("span", { class: "pill " + (hook.enabled ? "succeeded" : "cancelled") },
            hook.enabled ? "enabled" : "disabled"),
        ]));
      }
      const row = el("div", { style: "display:flex;gap:8px" });
      if (!hook.token) {
        row.appendChild(el("button", { class: "btn primary sm", onclick: async function () {
          await AF.api("/api/workflows/" + WF_ID + "/webhook/", { method: "POST", json: {} });
          drawHook();
        } }, "Create webhook"));
      } else {
        row.appendChild(el("button", { class: "btn sm", onclick: async function () {
          await AF.api("/api/workflows/" + WF_ID + "/webhook/",
            { method: "POST", json: { enabled: !hook.enabled } });
          drawHook();
        } }, hook.enabled ? "Disable" : "Enable"));
        row.appendChild(el("button", { class: "btn sm", onclick: async function () {
          await AF.api("/api/workflows/" + WF_ID + "/webhook/",
            { method: "POST", json: { enabled: hook.enabled, rotate: true } });
          AF.toast("Token rotated");
          drawHook();
        } }, "Rotate token"));
        row.appendChild(el("button", { class: "btn sm danger", onclick: async function () {
          await AF.api("/api/workflows/" + WF_ID + "/webhook/", { method: "DELETE" });
          drawHook();
        } }, "Delete"));
      }
      pane.appendChild(row);
    }

    async function drawSched() {
      pane.innerHTML = "Loading…";
      let scheds;
      try { scheds = await AF.api("/api/workflows/" + WF_ID + "/schedules/"); }
      catch (e) { pane.textContent = e.message; return; }
      pane.innerHTML = "";
      pane.appendChild(el("p", { class: "blockdesc" },
        "5-field cron, UTC. Schedules fire only while the worker is running " +
        "(TASKS_EAGER=false + `manage.py run_huey`)."));

      scheds.forEach(function (s) {
        pane.appendChild(el("div", { class: "kvrow" }, [
          el("span", { style: "flex:1;font-size:12.5px" }, [
            el("b", {}, s.name + "  "),
            el("span", { style: "font-family:var(--mono);color:var(--muted)" }, s.cron),
          ]),
          el("button", { class: "btn sm", onclick: async function () {
            await AF.api("/api/workflows/" + WF_ID + "/schedules/" + s.id + "/",
              { method: "PUT", json: { enabled: !s.enabled } });
            drawSched();
          } }, s.enabled ? "Disable" : "Enable"),
          el("button", { class: "btn sm danger", onclick: async function () {
            await AF.api("/api/workflows/" + WF_ID + "/schedules/" + s.id + "/", { method: "DELETE" });
            drawSched();
          } }, "✕"),
        ]));
      });

      const name = el("input", { type: "text", placeholder: "name", class: "mini" });
      const cron = el("input", { type: "text", placeholder: "0 9 * * 1-5" });
      const inputsJson = el("input", { type: "text", placeholder: '{"topic":"…"} (optional)' });
      pane.appendChild(el("div", { class: "fieldrow", style: "margin-top:10px" }, [
        name, cron, inputsJson,
        el("button", { class: "btn primary sm", onclick: async function () {
          let inputs = {};
          if (inputsJson.value.trim()) {
            try { inputs = JSON.parse(inputsJson.value); }
            catch (e) { AF.toast("Inputs: invalid JSON", true); return; }
          }
          try {
            await AF.api("/api/workflows/" + WF_ID + "/schedules/",
              { method: "POST", json: { name: name.value || "schedule",
                cron: cron.value, inputs: inputs, enabled: true } });
            drawSched();
          } catch (e) { AF.toast(e.message, true); }
        } }, "Add"),
      ]));
    }
  }

  function exampleInputs() {
    const ex = {};
    inputFields().forEach(function (f) {
      if (f.type === "file") return;
      ex[f.key] = f.type === "number" ? 1 : f.type === "boolean" ? true : "…";
    });
    return ex;
  }

  /* ── versions ──────────────────────────────────────────────────── */
  async function openVersions() {
    let versions;
    try { versions = await AF.api("/api/workflows/" + WF_ID + "/versions/"); }
    catch (e) { AF.toast(e.message, true); return; }
    const body = el("div", {});
    body.appendChild(el("p", { class: "blockdesc" },
      "A version is captured on every graph save. Restoring also saves the " +
      "current state first, so nothing is lost."));
    if (!versions.length) body.appendChild(el("p", {}, "No versions yet — save the graph once."));
    const dlg = modal("Versions", body);
    versions.forEach(function (v) {
      body.appendChild(el("div", { class: "kvrow" }, [
        el("span", { style: "flex:1;font-size:12.5px" },
          "v" + v.number + " · " + AF.timeAgo(v.created_at)),
        el("button", { class: "btn sm", onclick: async function () {
          try {
            S.wf = await AF.api("/api/workflows/" + WF_ID + "/versions/" + v.number + "/restore/",
              { method: "POST" });
            S.canvas.load(S.wf.graph || { nodes: [], edges: [] });
            S.dirty = false;
            setSaveState("Saved");
            dlg.close();
            AF.toast("Restored v" + v.number);
          } catch (e) { AF.toast(e.message, true); }
        } }, "Restore"),
      ]));
    });
  }

  /* ── variables ─────────────────────────────────────────────────── */
  async function openVariables() {
    let vars;
    try { vars = await AF.api("/api/variables/?workflow=" + WF_ID); }
    catch (e) { AF.toast(e.message, true); return; }
    const body = el("div", {});
    body.appendChild(el("p", { class: "blockdesc" },
      "Reference variables anywhere in block config as {{var.key}}. " +
      "Variables without a pipeline are global to your account."));
    const dlg = modal("Variables", body, { large: true });

    function row(v) {
      const keyIn = el("input", { type: "text", value: v.key || "", placeholder: "key", class: "mini" });
      const valIn = el("input", { type: "text", placeholder: "value",
        value: v.is_json ? AF.jdump(v.value) : (v.value === null || v.value === undefined ? "" : v.value) });
      const scope = el("span", { style: "font-size:11px;color:var(--faint);flex:0 0 52px" },
        v.workflow ? "local" : "global");
      const save = el("button", { class: "btn sm", onclick: async function () {
        let value = valIn.value, isJson = false;
        const t = value.trim();
        if (t && (t[0] === "{" || t[0] === "[" || t === "true" || t === "false" || !isNaN(Number(t)))) {
          try { value = JSON.parse(t); isJson = true; } catch (e) { /* keep as text */ }
        }
        try {
          if (v.id) {
            await AF.api("/api/variables/" + v.id + "/", { method: "PATCH",
              json: { key: keyIn.value, value: value, is_json: isJson } });
          } else {
            const created = await AF.api("/api/variables/", { method: "POST",
              json: { key: keyIn.value, value: value, is_json: isJson,
                      workflow: v.workflow } });
            v.id = created.id;
          }
          AF.toast("Saved");
        } catch (e) { AF.toast(e.message, true); }
      } }, "Save");
      const del = el("button", { class: "btn sm danger", onclick: async function () {
        if (v.id) await AF.api("/api/variables/" + v.id + "/", { method: "DELETE" });
        line.remove();
      } }, "✕");
      const line = el("div", { class: "fieldrow" }, [scope, keyIn, valIn, save, del]);
      return line;
    }

    vars.forEach(function (v) { body.appendChild(row(v)); });
    body.appendChild(el("div", { style: "display:flex;gap:8px;margin-top:10px" }, [
      el("button", { class: "btn sm ghost", onclick: function () {
        body.insertBefore(row({ workflow: Number(WF_ID) }), body.lastChild);
      } }, "+ Pipeline variable"),
      el("button", { class: "btn sm ghost", onclick: function () {
        body.insertBefore(row({ workflow: null }), body.lastChild);
      } }, "+ Global variable"),
    ]));
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
