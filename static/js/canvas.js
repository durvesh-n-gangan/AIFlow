/* AIFlow canvas — a dependency-free node editor.
   Nodes are absolutely-positioned divs inside a transformed .world layer;
   edges are SVG cubic beziers recomputed from live port DOM positions. */
(function () {
  "use strict";
  const el = window.AF.el;

  let UID = 0;
  function nuid(prefix) {
    UID += 1;
    return prefix + Date.now().toString(36).slice(-5) + UID.toString(36);
  }

  /* Client-side mirror of backend dynamic ports (blocks/base.py). */
  function runtimeInputs(spec, config) {
    return (spec.inputs || []).slice();
  }
  function runtimeOutputs(spec, config) {
    config = config || {};
    if (spec.key === "input") {
      const fields = (config.fields || []).filter(function (f) { return f.key; });
      if (!fields.length) return [{ key: "value", type: "text", label: "value" }];
      return fields.map(function (f) { return { key: f.key, type: f.type || "text", label: f.key }; });
    }
    if (spec.key === "conditional") {
      const routes = (config.routes || []).filter(function (r) { return r.key; });
      const ports = routes.map(function (r) { return { key: r.key, type: "any", label: r.key }; });
      ports.push({ key: "else", type: "any", label: "else" });
      return ports;
    }
    return (spec.outputs || []).slice();
  }

  function compatible(srcType, dstType) {
    return srcType === dstType || srcType === "any" || dstType === "any" ||
      (srcType === "file" && dstType === "image") || (srcType === "image" && dstType === "file");
  }

  function Canvas(container, opts) {
    this.opts = opts || {};
    this.specs = this.opts.specs || {};       // type → spec
    this.nodes = new Map();                   // uid → {uid,type,name,x,y,config,el}
    this.edges = new Map();                   // uid → {uid,source,source_port,target,target_port,el}
    this.scale = 1; this.ox = 60; this.oy = 40;
    this.selection = null;                    // {kind:"node"|"edge", uid}
    this.container = container;
    container.classList.add("canvas");

    this.world = el("div", { class: "world" });
    this.svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    this.svg.setAttribute("class", "wires");
    this.svg.setAttribute("width", "1"); this.svg.setAttribute("height", "1");
    this.world.appendChild(this.svg);
    container.appendChild(this.world);

    this._bind();
    this._applyTransform();
  }

  Canvas.prototype._applyTransform = function () {
    this.world.style.transform =
      "translate(" + this.ox + "px," + this.oy + "px) scale(" + this.scale + ")";
  };

  /* screen → world coords */
  Canvas.prototype.toWorld = function (clientX, clientY) {
    const r = this.container.getBoundingClientRect();
    return { x: (clientX - r.left - this.ox) / this.scale,
             y: (clientY - r.top - this.oy) / this.scale };
  };

  Canvas.prototype._bind = function () {
    const self = this;

    // pan + background click
    this.container.addEventListener("pointerdown", function (e) {
      if (e.target !== self.container && e.target !== self.world && e.target !== self.svg) return;
      self.select(null);
      const sx = e.clientX, sy = e.clientY, ox0 = self.ox, oy0 = self.oy;
      self.container.classList.add("panning");
      function move(ev) {
        self.ox = ox0 + (ev.clientX - sx); self.oy = oy0 + (ev.clientY - sy);
        self._applyTransform();
      }
      function up() {
        self.container.classList.remove("panning");
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
      }
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    });

    // zoom
    this.container.addEventListener("wheel", function (e) {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.1 : 1 / 1.1;
      const next = Math.min(2, Math.max(0.4, self.scale * factor));
      const r = self.container.getBoundingClientRect();
      const cx = e.clientX - r.left, cy = e.clientY - r.top;
      // keep the cursor anchored
      self.ox = cx - ((cx - self.ox) / self.scale) * next;
      self.oy = cy - ((cy - self.oy) / self.scale) * next;
      self.scale = next;
      self._applyTransform();
    }, { passive: false });

    // delete key
    window.addEventListener("keydown", function (e) {
      if ((e.key === "Delete" || e.key === "Backspace") && self.selection) {
        const t = e.target.tagName;
        if (t === "INPUT" || t === "TEXTAREA" || t === "SELECT" || e.target.isContentEditable) return;
        e.preventDefault();
        if (self.selection.kind === "node") self.removeNode(self.selection.uid);
        else self.removeEdge(self.selection.uid);
      }
    });
  };

  /* ── selection ─────────────────────────────────────────────────── */
  Canvas.prototype.select = function (sel) {
    if (this.selection) {
      if (this.selection.kind === "node") {
        const n = this.nodes.get(this.selection.uid);
        if (n) n.el.classList.remove("selected");
      } else {
        const ed = this.edges.get(this.selection.uid);
        if (ed) ed.el.classList.remove("selected");
      }
    }
    this.selection = sel;
    if (sel) {
      if (sel.kind === "node") {
        const n = this.nodes.get(sel.uid);
        if (n) n.el.classList.add("selected");
      } else {
        const ed = this.edges.get(sel.uid);
        if (ed) ed.el.classList.add("selected");
      }
    }
    if (this.opts.onSelect) this.opts.onSelect(sel);
  };

  Canvas.prototype._changed = function () {
    if (this.opts.onChange) this.opts.onChange();
  };

  /* ── nodes ─────────────────────────────────────────────────────── */
  Canvas.prototype.addNode = function (type, x, y, preset) {
    const spec = this.specs[type];
    if (!spec) return null;
    preset = preset || {};
    const node = {
      uid: preset.uid || nuid("n"),
      type: type,
      name: preset.name || spec.label,
      x: x, y: y,
      config: preset.config || defaultConfig(spec),
    };
    node.el = this._renderNode(node, spec);
    this.world.appendChild(node.el);
    this.nodes.set(node.uid, node);
    if (!preset.uid) { this.select({ kind: "node", uid: node.uid }); this._changed(); }
    return node;
  };

  function defaultConfig(spec) {
    const cfg = {};
    (spec.config || []).forEach(function (f) {
      if (f.default !== undefined && f.default !== null) {
        cfg[f.key] = JSON.parse(JSON.stringify(f.default));
      }
    });
    return cfg;
  }

  Canvas.prototype._renderNode = function (node, spec) {
    const self = this;
    const root = el("div", { class: "node", dataset: { uid: node.uid } });
    root.style.left = node.x + "px";
    root.style.top = node.y + "px";

    const head = el("div", { class: "head" }, [
      el("span", { class: "ic" }, spec.icon || "▣"),
      el("span", { class: "nm" }, node.name),
    ]);
    root.appendChild(head);
    root.appendChild(el("div", { class: "typ" }, spec.label));
    root.appendChild(el("span", { class: "stat" }));

    const ports = el("div", { class: "ports" });
    root.appendChild(ports);
    this._renderPorts(node, spec, ports);

    // select
    root.addEventListener("pointerdown", function (e) {
      if (e.target.classList.contains("dot")) return;
      self.select({ kind: "node", uid: node.uid });
    });

    // drag by head
    head.addEventListener("pointerdown", function (e) {
      if (e.target.classList.contains("dot")) return;
      e.preventDefault();
      const start = self.toWorld(e.clientX, e.clientY);
      const x0 = node.x, y0 = node.y;
      let moved = false;
      function move(ev) {
        const p = self.toWorld(ev.clientX, ev.clientY);
        node.x = Math.round(x0 + p.x - start.x);
        node.y = Math.round(y0 + p.y - start.y);
        root.style.left = node.x + "px";
        root.style.top = node.y + "px";
        self._redrawEdgesFor(node.uid);
        moved = true;
      }
      function up() {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
        if (moved) self._changed();
      }
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    });

    return root;
  };

  Canvas.prototype._renderPorts = function (node, spec, portsBox) {
    const self = this;
    portsBox.innerHTML = "";
    runtimeInputs(spec, node.config).forEach(function (p) {
      const row = el("div", { class: "prow in", dataset: { port: p.key } }, [
        el("span", { class: "dot t-" + (p.type || "any"),
                     dataset: { uid: node.uid, port: p.key, dir: "in", ptype: p.type || "any" } }),
        el("span", {}, p.label || p.key),
      ]);
      portsBox.appendChild(row);
    });
    runtimeOutputs(spec, node.config).forEach(function (p) {
      const row = el("div", { class: "prow out", dataset: { port: p.key } }, [
        el("span", {}, p.label || p.key),
        el("span", { class: "dot t-" + (p.type || "any"),
                     dataset: { uid: node.uid, port: p.key, dir: "out", ptype: p.type || "any" } }),
      ]);
      portsBox.appendChild(row);
    });
    portsBox.querySelectorAll(".dot").forEach(function (dot) {
      dot.addEventListener("pointerdown", function (e) { self._startWire(e, dot); });
    });
  };

  /* Re-render a node's ports after config changes; drop edges whose port vanished. */
  Canvas.prototype.refreshNodePorts = function (uid) {
    const node = this.nodes.get(uid);
    if (!node) return;
    const spec = this.specs[node.type];
    this._renderPorts(node, spec, node.el.querySelector(".ports"));

    const ins = runtimeInputs(spec, node.config).map(function (p) { return p.key; });
    const outs = runtimeOutputs(spec, node.config).map(function (p) { return p.key; });
    const dead = [];
    this.edges.forEach(function (ed) {
      if (ed.source === uid && outs.indexOf(ed.source_port) === -1) dead.push(ed.uid);
      if (ed.target === uid && ins.indexOf(ed.target_port) === -1) dead.push(ed.uid);
    });
    const self = this;
    dead.forEach(function (id) { self.removeEdge(id, true); });
    this._redrawEdgesFor(uid);
    if (dead.length) this._changed();
  };

  Canvas.prototype.setNodeName = function (uid, name) {
    const node = this.nodes.get(uid);
    if (!node) return;
    node.name = name;
    node.el.querySelector(".nm").textContent = name || this.specs[node.type].label;
  };

  Canvas.prototype.removeNode = function (uid) {
    const node = this.nodes.get(uid);
    if (!node) return;
    const dead = [];
    this.edges.forEach(function (ed) {
      if (ed.source === uid || ed.target === uid) dead.push(ed.uid);
    });
    const self = this;
    dead.forEach(function (id) { self.removeEdge(id, true); });
    node.el.remove();
    this.nodes.delete(uid);
    if (this.selection && this.selection.uid === uid) this.select(null);
    this._changed();
  };

  /* ── edges ─────────────────────────────────────────────────────── */
  Canvas.prototype._portCenter = function (uid, port, dir) {
    const node = this.nodes.get(uid);
    if (!node) return null;
    const dot = node.el.querySelector('.dot[data-port="' + CSS.escape(port) + '"][data-dir="' + dir + '"]');
    if (!dot) return null;
    // position relative to world layer = node offset + dot offset within node
    const nr = node.el.getBoundingClientRect();
    const dr = dot.getBoundingClientRect();
    return {
      x: node.x + (dr.left + dr.width / 2 - nr.left) / this.scale,
      y: node.y + (dr.top + dr.height / 2 - nr.top) / this.scale,
    };
  };

  function bezier(a, b) {
    const dx = Math.max(40, Math.abs(b.x - a.x) * 0.5);
    return "M" + a.x + "," + a.y +
      " C" + (a.x + dx) + "," + a.y + " " + (b.x - dx) + "," + b.y +
      " " + b.x + "," + b.y;
  }

  Canvas.prototype.addEdge = function (source, sport, target, tport, silent) {
    // one wire per input port — replace any existing
    const dupes = [];
    this.edges.forEach(function (ed) {
      if (ed.target === target && ed.target_port === tport) dupes.push(ed.uid);
    });
    const self = this;
    dupes.forEach(function (id) { self.removeEdge(id, true); });

    const edge = { uid: nuid("e"), source: source, source_port: sport,
                   target: target, target_port: tport };
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("class", "wire");
    path.addEventListener("pointerdown", function (e) {
      e.stopPropagation();
      self.select({ kind: "edge", uid: edge.uid });
    });
    path.addEventListener("dblclick", function () { self.removeEdge(edge.uid); });
    edge.el = path;
    this.svg.appendChild(path);
    this.edges.set(edge.uid, edge);
    this._drawEdge(edge);
    if (!silent) this._changed();
    return edge;
  };

  Canvas.prototype._drawEdge = function (edge) {
    const a = this._portCenter(edge.source, edge.source_port, "out");
    const b = this._portCenter(edge.target, edge.target_port, "in");
    if (!a || !b) return;
    edge.el.setAttribute("d", bezier(a, b));
  };

  Canvas.prototype._redrawEdgesFor = function (uid) {
    const self = this;
    this.edges.forEach(function (ed) {
      if (ed.source === uid || ed.target === uid) self._drawEdge(ed);
    });
  };

  Canvas.prototype.redrawAll = function () {
    const self = this;
    this.edges.forEach(function (ed) { self._drawEdge(ed); });
  };

  Canvas.prototype.removeEdge = function (uid, silent) {
    const edge = this.edges.get(uid);
    if (!edge) return;
    edge.el.remove();
    this.edges.delete(uid);
    if (this.selection && this.selection.kind === "edge" && this.selection.uid === uid) this.select(null);
    if (!silent) this._changed();
  };

  /* drag-to-connect */
  Canvas.prototype._startWire = function (e, dot) {
    e.preventDefault(); e.stopPropagation();
    const self = this;
    const fromOut = dot.dataset.dir === "out";
    const srcUid = dot.dataset.uid, srcPort = dot.dataset.port, srcType = dot.dataset.ptype;

    const temp = document.createElementNS("http://www.w3.org/2000/svg", "path");
    temp.setAttribute("class", "wire temp");
    this.svg.appendChild(temp);
    const anchor = this._portCenter(srcUid, srcPort, fromOut ? "out" : "in");

    function move(ev) {
      const p = self.toWorld(ev.clientX, ev.clientY);
      temp.setAttribute("d", fromOut ? bezier(anchor, p) : bezier(p, anchor));
    }
    function up(ev) {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      temp.remove();
      const target = document.elementFromPoint(ev.clientX, ev.clientY);
      if (!target || !target.classList || !target.classList.contains("dot")) return;
      const d = target.dataset;
      if (d.uid === srcUid) return;
      let s, sp, st, t, tp, tt;
      if (fromOut && d.dir === "in") {
        s = srcUid; sp = srcPort; st = srcType; t = d.uid; tp = d.port; tt = d.ptype;
      } else if (!fromOut && d.dir === "out") {
        s = d.uid; sp = d.port; st = d.ptype; t = srcUid; tp = srcPort; tt = srcType;
      } else { return; }
      if (!compatible(st, tt)) {
        target.style.boxShadow = "0 0 0 4px rgba(255,107,107,.45)";
        setTimeout(function () { target.style.boxShadow = ""; }, 420);
        if (window.AF) window.AF.toast("Incompatible port types: " + st + " → " + tt, true);
        return;
      }
      self.addEdge(s, sp, t, tp);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  /* ── status overlay ────────────────────────────────────────────── */
  Canvas.prototype.setNodeStatus = function (uid, status) {
    const node = this.nodes.get(uid);
    if (!node) return;
    ["s-running", "s-succeeded", "s-failed", "s-waiting", "s-skipped"].forEach(function (c) {
      node.el.classList.remove(c);
    });
    if (status) node.el.classList.add("s-" + status);
    const active = status === "running";
    this.edges.forEach(function (ed) {
      if (ed.target === uid) ed.el.classList.toggle("active", active);
    });
  };

  Canvas.prototype.clearStatuses = function () {
    const self = this;
    this.nodes.forEach(function (n) { self.setNodeStatus(n.uid, null); });
    this.edges.forEach(function (ed) { ed.el.classList.remove("active"); });
  };

  /* ── load / serialize ──────────────────────────────────────────── */
  Canvas.prototype.load = function (graph) {
    const self = this;
    this.nodes.forEach(function (n) { n.el.remove(); });
    this.edges.forEach(function (ed) { ed.el.remove(); });
    this.nodes.clear(); this.edges.clear();
    (graph.nodes || []).forEach(function (n) {
      if (!self.specs[n.type]) return; // unknown block — skip rather than crash
      self.addNode(n.type, n.x || 0, n.y || 0,
        { uid: n.uid, name: n.name, config: n.config || {} });
    });
    (graph.edges || []).forEach(function (e) {
      if (!self.nodes.has(e.source) || !self.nodes.has(e.target)) return;
      self.addEdge(e.source, e.source_port, e.target, e.target_port, true);
    });
    // ports lay out after append — settle edges next frame
    requestAnimationFrame(function () { self.redrawAll(); });
  };

  Canvas.prototype.serialize = function () {
    const nodes = [], edges = [];
    this.nodes.forEach(function (n) {
      nodes.push({ uid: n.uid, type: n.type, name: n.name,
                   x: n.x, y: n.y, config: n.config });
    });
    this.edges.forEach(function (e) {
      edges.push({ uid: e.uid, source: e.source, source_port: e.source_port,
                   target: e.target, target_port: e.target_port });
    });
    return { nodes: nodes, edges: edges };
  };

  window.AFCanvas = Canvas;
})();
