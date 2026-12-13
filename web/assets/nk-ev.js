/* First-party page events for /call: navigator.sendBeacon to our own POST /api/ev. No third-party script, no cookie, no stored id.
   Before consent: no id at all (anonymous totals). After consent (voice or tap): the call's id, so events join metrics.jsonl.
   Never sent: transcript text, coordinates, phone numbers. "Where" (ward or district) only on 'sealed'. The server drops the IP. */
(() => {
  "use strict";
  const UI_VERSION = "ui-2026-12-06";
  const NET = ["slow-2g", "2g", "3g", "4g"];
  const ALLOWED = new Set(["page_loaded", "mic_allowed", "mic_denied", "connected", "reconnect", "consent", "readback", "sealed", "copy_tapped", "whatsapp_tapped", "typed_fallback_used", "error", "mute", "unmute", "leave_prompt", "mic_track_ended", "mic_restarted", "portal_tapped", "call_tapped"]);
  let callId = null, consented = false;
  // P7-5: browser family for mic help + mic_denied. In-app first (WhatsApp/Instagram/FB or Android WebView "; wv)").
  const browser = (ua = navigator.userAgent || "") => /WhatsApp|Instagram|FBAN|FBAV|FB_IAB|; wv\)/.test(ua) ? "inapp" : /SamsungBrowser/.test(ua) ? "samsung" : /Firefox|FxiOS/.test(ua) ? "firefox" : /Chrome|CriOS/.test(ua) ? "chrome" : /Safari/.test(ua) ? "safari" : "other";
  const once = new Set();
  function buckets() {
    const c = navigator.connection, m = navigator.deviceMemory, w = window.innerWidth;
    return {
      net: c && NET.includes(c.effectiveType) ? c.effectiveType : "unknown",
      mem: typeof m === "number" ? (m <= 2 ? "le2" : m <= 4 ? "le4" : "gt4") : "unknown",
      vw: w <= 360 ? "le360" : w <= 412 ? "le412" : "gt412",
    };
  }
  function send(ev, extra) {
    if (!ALLOWED.has(ev)) return;
    const body = { ev, ts: Math.round(Date.now() / 100) / 10, ui_version: UI_VERSION, ...buckets() };
    const x = extra || {};
    if (ev === "consent" && ["voice", "tap", "declined"].includes(x.source)) body.source = x.source;
    if (ev === "error" && /^[a-z_]{1,40}$/.test(x.code || "")) body.code = x.code;
    if (ev === "mic_denied" && /^[A-Za-z_]{1,40}$/.test(x.name || "")) body.name = x.name;
    if (ev === "mic_denied") Object.assign(body, { browser: browser(), perm_state: ["granted", "denied", "prompt"].includes(x.perm_state) ? x.perm_state : "unknown", fast_fail: x.fast_fail === true });
    if (ev === "sealed") { if (x.ward) body.ward = String(x.ward); else if (x.district) body.district = String(x.district); }
    if (consented && callId) body.call_id = callId;
    try {
      const blob = new Blob([JSON.stringify(body)], { type: "application/json" });
      if (!(navigator.sendBeacon && navigator.sendBeacon("/api/ev", blob))) fetch("/api/ev", { method: "POST", body: blob, keepalive: true }).catch(() => {});
    } catch (_) { /* analytics never breaks the call */ }
  }
  window.NKEv = {
    // the room name is the agent's call_id; it is held in memory only and attached after consent
    call(id) { callId = id || null; consented = false; once.clear(); },
    consent(source) {
      if (source === "declined") { callId = null; consented = false; return send("consent", { source }); }
      consented = true; send("consent", { source });
    },
    send, browser,
    once(ev, extra) { if (!once.has(ev)) { once.add(ev); send(ev, extra); } },
    end() { /* keep the id: Copy / WhatsApp taps after the agent hangs up must still join the call. call() resets it. */ },
  };
})();
