/* AIFlow shared helpers — no framework, no build step. */
(function () {
  "use strict";

  function getCookie(name) {
    const row = document.cookie.split("; ").find(function (r) { return r.startsWith(name + "="); });
    return row ? decodeURIComponent(row.split("=").slice(1).join("=")) : "";
  }

  /** api("/api/workflows/", {method, json, multipart}) → parsed JSON (or null for 204). Throws Error with .status and best-effort message. */
  async function api(path, opts) {
    opts = opts || {};
    const init = { method: opts.method || "GET", headers: {} };
    if (init.method !== "GET") init.headers["X-CSRFToken"] = getCookie("csrftoken");
    if (opts.json !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.json);
    } else if (opts.multipart) {
      init.body = opts.multipart; // FormData — browser sets the boundary
    }
    const resp = await fetch(path, init);
    if (resp.status === 204) return null;
    let data = null;
    try { data = await resp.json(); } catch (e) { /* non-JSON body */ }
    if (!resp.ok) {
      let msg = "Request failed (" + resp.status + ")";
      if (data) {
        if (data.detail) msg = data.detail;
        else if (typeof data === "object") {
          const k = Object.keys(data)[0];
          if (k) msg = k + ": " + (Array.isArray(data[k]) ? data[k].join(" ") : JSON.stringify(data[k]));
        }
      }
      const err = new Error(msg);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  /** el("div", {class:"card", onclick:fn, dataset:{id:3}}, [children|string]) */
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    attrs = attrs || {};
    for (const k in attrs) {
      const v = attrs[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "dataset") { for (const d in v) node.dataset[d] = v[d]; }
      else if (k.slice(0, 2) === "on" && typeof v === "function") node.addEventListener(k.slice(2), v);
      else if (k === "html") node.innerHTML = v;
      else if (v === true) node.setAttribute(k, "");
      else node.setAttribute(k, v);
    }
    (children === undefined ? [] : Array.isArray(children) ? children : [children]).forEach(function (c) {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function escapeHtml(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function fmtCost(v) {
    if (v === null || v === undefined) return "—";
    if (v === 0) return "$0.00";
    if (v < 0.01) return "$" + v.toFixed(4);
    return "$" + v.toFixed(2);
  }

  function fmtTokens(n) {
    n = n || 0;
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "k";
    return String(n);
  }

  function timeAgo(iso) {
    if (!iso) return "—";
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (s < 50) return Math.max(1, Math.round(s)) + "s ago";
    if (s < 3600) return Math.round(s / 60) + "m ago";
    if (s < 86400) return Math.round(s / 3600) + "h ago";
    return Math.round(s / 86400) + "d ago";
  }

  function fmtDuration(sec) {
    if (sec === null || sec === undefined) return "—";
    if (sec < 60) return sec.toFixed(1) + "s";
    return Math.floor(sec / 60) + "m " + Math.round(sec % 60) + "s";
  }

  let toastTimer = null;
  function toast(msg, isErr) {
    let t = document.querySelector(".toast");
    if (!t) { t = el("div", { class: "toast" }); document.body.appendChild(t); }
    t.textContent = msg;
    t.classList.toggle("err", !!isErr);
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove("show"); }, 3400);
  }

  function jdump(v) { try { return JSON.stringify(v, null, 2); } catch (e) { return String(v); } }

  function debounce(fn, ms) {
    let h = null;
    return function () {
      const args = arguments, self = this;
      clearTimeout(h);
      h = setTimeout(function () { fn.apply(self, args); }, ms);
    };
  }

  window.AF = { api: api, el: el, escapeHtml: escapeHtml, fmtCost: fmtCost,
                fmtTokens: fmtTokens, timeAgo: timeAgo, fmtDuration: fmtDuration,
                toast: toast, jdump: jdump, debounce: debounce, getCookie: getCookie };
})();
