/* NammaKural citizen call screen (/call). Renders the agent's nk.card and lk.agent.state; sends only nk.control
   consent / confirm / text (and gps after Pass 3). The UI never chooses what the agent says next.
   ?demo=pass3|today|hazard plays a synthetic fixture instead of LiveKit (assets/demo.js). */
(() => {
  "use strict";
  const { h, icon } = window.NK;
  const EV = window.NKEv || { call() {}, consent() {}, send() {}, once() {}, end() {} };
  const MIC = { st: "unknown", fast: false }, UA = navigator.userAgent || ""; // P7-5: mic permission state (granted/denied/prompt/unknown) + fast-fail flag
  try { navigator.permissions.query({ name: "microphone" }).then((p) => { const up = () => { MIC.st = p.state; const el = document.getElementById("mic-primer"); if (el && p.state === "granted") el.remove(); }; up(); p.onchange = up; }, () => {}); } catch (_) { /* no Permissions API: unknown */ }
  const $app = document.getElementById("app");
  const q = new URLSearchParams(location.search);
  const AGENT = q.get("agent") || "civic-grievance";
  const DEMO = q.get("demo");
  const LK_SRC = "/assets/vendor/livekit-client-2.15.8.umd.js";
  const LEAFLET_JS = "/assets/vendor/leaflet/leaflet.js";
  const LEAFLET_CSS = "/assets/vendor/leaflet/leaflet.css";
  const DETAILS_MAX = 400;
  // Interface strings [ta, en] — pending native review (O4). Values from 37-O4-TAMIL-REVIEW.md appendix K.
  const S = {
    brand: ["நம்ம குரல்", "NammaKural"], end: ["முடி", "End"], help: ["உதவி", "Help"],
    conn: ["இணைக்கிறோம்…", "Connecting…"], listen: ["கேட்கிறேன்", "Listening"], speak: ["பேசுறேன்", "Speaking"],
    think: ["யோசிக்கிறேன்…", "Thinking…"], muted: ["மைக் ஆஃப்", "Mic off"],
    you: ["நீங்க", "You"], mute: ["மைக்கை அணை", "Mute"], unmute: ["மைக்கை இயக்கு", "Unmute"], type: ["டைப்", "Type"], attach: ["இணைக்க", "Attach"],
    end_q: ["அழைப்பை முடிக்கவா?", "End the call?"], end_n: ["இல்லை, தொடரு", "No, keep going"], end_y: ["ஆம், முடி", "Yes, end it"],
    end_p: ["உறுதி செய்யாத புகார் அனுப்பப்படாது.", "A complaint you haven't confirmed is never sent."],
    w_title: ["டைப் செய்யுங்க", "Type your message"], send: ["அனுப்பு", "Send"], close: ["மூடு", "Close"],
    remove: ["நீக்கு", "Remove"], paste_cut: ["கடைசி பகுதி சேரலை. இதை அனுப்பிட்டு, மீதியை ஒட்டுங்க.", "The end didn't fit. Send this, then paste the rest."],
    too_long: ["400 எழுத்துக்கு மேல் அனுப்ப முடியாது. கொஞ்சம் சுருக்கி அனுப்புங்க.", "Over 400 characters. Please shorten it and send."],
    too_fast: ["ஒரு நொடி பொறுத்து மறுபடியும் அனுப்புங்க.", "Wait a moment and send again."],
    at_h: ["படம் அல்லது கோப்பு", "Add a photo or file"], at_cam: ["படம் எடுக்க", "Take a photo"], at_gal: ["கேலரியிலிருந்து", "From the gallery"],
    at_file: ["கோப்பு (PDF)", "A file (PDF)"], at_note: ["இது உங்க போன்லயே இருக்கும். நீங்க அனுப்பும்போது சேர்க்கலாம்.", "It stays on your phone. Add it when you send the complaint."],
    draft: ["உங்க புகார்", "Your complaint"], f_prob: ["பிரச்சனை", "Problem"], f_place: ["இடம்", "Place"],
    f_since: ["எப்போதிருந்து", "Since"], f_ward: ["வார்டு", "Ward"], pend: ["இன்னும் சொல்லலை", "Not said yet"],
    rb_h: ["சரியா இருக்கா?", "Is this right?"], rb_0: ["சரின்னா சொல்லுங்க", "If it's right, say so"],
    rb_1: ["இன்னும் ஒரு முறை சரின்னு சொல்லுங்க", "Say it's right once more"],
    rb_change: ["மாற்றணும்னா, என்ன மாற்றணும்னு சொல்லுங்க.", "To change something, just say what."],
    rb_reset: ["மாற்றியதால், மீண்டும் இரண்டு முறை உறுதி செய்யணும்.", "You changed it, so please confirm twice again."],
    ok_h: ["வரைவு தயார்", "Your draft is ready"], ok_p: ["இன்னும் எந்த அலுவலகத்துக்கும் அனுப்பப்படவில்லை. நீங்களே அனுப்புங்க.", "It has not gone to any office. You send it."],
    refn: ["வரைவு எண்", "Reference"], wa: ["WhatsApp-ல் அனுப்ப", "Send on WhatsApp"], portal: ["{b} portal-ல பதிவு", "File on the {b} portal"],
    for_portal: ["Portal-க்கு தேவையானவை", "For the portal"], copy: ["நகல்", "Copy"], copied: ["நகலானது", "Copied"],
    copy_all: ["எல்லாம் நகல்", "Copy all"], choose: ["தேர்வு செய்யுங்க", "Choose"], more_fields: ["மீதி {n} விவரம்", "{n} more details"],
    open_spot: ["இந்த இடத்தை திறக்க", "Open this spot"], you_add: ["Portal-ல நீங்க சேர்க்க வேண்டியது: {f}", "On the portal you add: {f}"],
    att_rem: ["உங்க {n} படங்களை portal-ல இணைங்க (அதிகபட்சம் {mb} MB)", "Attach your {n} photos on the portal (max {mb} MB each)"],
    att_opt: ["தேவைப்பட்டா படம் இணைக்கலாம் (அதிகபட்சம் {mb} MB)", "You can attach photos on the portal (max {mb} MB each)"],
    too_big: ["அதிக அளவு (>{mb} MB)", "Over {mb} MB"],
    copy_err: ["நகலாகலை, அழுத்திப் பிடிச்சு நகல் எடுங்க", "Couldn't copy, long-press to copy"],
    route_p: ["இதை நீங்களே {n}-க்கு அழைச்சு சொல்லுங்க, இல்லன்னா portal-ல பதிவு பண்ணுங்க.", "Call {n} and tell them this, or file it on the portal."],
    wa_hint: ["WhatsApp-ல மெனு வந்தா, முதல்ல “Hi” அனுப்பி புகார் பிரிவைத் தேர்வு செஞ்சு, இந்த வரைவைப் பேஸ்ட் பண்ணுங்க.", "If WhatsApp shows a menu, send “Hi”, pick complaint, and paste this draft."],
    f_group: ["பிரிவு", "Complaint Type"], f_subtype: ["துணைப் பிரிவு", "Sub-Type"], f_details: ["விவரம்", "Details"],
    otp: ["Portal-ல் மொபைல் எண் பகிர “No” தேர்வு செய்யலாம்.", "On the portal you may choose “No” for sharing your mobile."],
    ward_tbc: ["portal-ல நீங்க போடும் pin வெச்சு வார்டு உறுதியாகும்", "The portal will confirm the ward from the pin you drop there"],
    out_h: ["இது சென்னை மாநகராட்சிக்கு வெளியே", "This is outside Greater Chennai Corporation"],
    out_p: ["இப்போதைக்கு சென்னை மாநகராட்சி பகுதி மட்டும். 1100-க்கு அழைக்கலாம்.", "For now we cover the GCC area only. You can call 1100."],
    w_h: ["உங்க தெரு பிரச்சனையை சொல்லுங்க", "Tell us about a problem on your street"],
    w_p: ["பேசுங்க போதும். நாங்க புகாரா எழுதி, திரும்ப படிச்சு காட்டுவோம்.", "Just talk. We write it up as a complaint and read it back to you."],
    w_1: ["பிரச்சனையும் இடமும் சொல்லுங்க", "Say the problem and where it is"],
    w_2: ["நாங்க திரும்ப படிப்போம். சரின்னா இரண்டு முறை சொல்லுங்க", "We read it back. If it's right, say so twice"],
    w_3: ["நீங்களே WhatsApp-லயோ portal-லயோ அனுப்புங்க", "You send it on WhatsApp or the GCC portal"],
    w_priv: ["நீங்க ஒப்புக்கொள்ளும் வரை எதுவும் சேமிக்கப்படாது.", "Nothing is saved until you agree."],
    start: ["பேச ஆரம்பிங்க", "Start talking"], typein: ["டைப் செய்ய", "Type instead"],
    blk_h: ["மைக் தடுக்கப்பட்டிருக்கு", "The microphone is blocked"], retry_mic: ["மைக் மீண்டும் முயற்சி", "Retry mic"],
    mic_not_allowed: ["மைக் அனுமதி தடுக்கப்பட்டிருக்கு", "Microphone permission blocked"],
    mic_lock: ["மேல address bar-ல 🔒 தொட்டு மைக்கை அனுமதிங்க", "Tap 🔒 in the address bar and allow the microphone"],
    mic_primer: ["பேசுவதற்கு Allow தட்டுங்க — உங்க குரல் agent-க்கு கேட்கணும்", "Tap Allow so you can speak — the agent needs to hear you"], mic_android: ["🔒 → Permissions → Microphone → Allow தட்டுங்க", "Tap 🔒 → Permissions → Microphone → Allow"], // pending O4 (P7-5)
    mic_samsung: ["☰ → Settings → Sites and downloads → Site permissions → Microphone → அனுமதிங்க", "☰ → Settings → Sites and downloads → Site permissions → Microphone → Allow"], mic_ios: ["aA → Website settings → Microphone → Allow தட்டுங்க", "aA → Website settings → Microphone → Allow"], // pending O4 (P7-5)
    mic_os: ["Phone Settings → Apps → {b} → Permissions → Microphone → Allow பண்ணுங்க", "Phone Settings → Apps → {b} → Permissions → Microphone → Allow"], inapp: ["இந்த app-க்குள்ள மைக் வேலை செய்யாம போகலாம். Link-ஐ copy பண்ணி Chrome-ல திறங்க", "The mic may not work inside this app. Copy the link and open it in Chrome"], copy_link: ["Link copy", "Copy link"], // pending O4 (P7-5)
    mic_not_found: ["இந்த சாதனத்தில் மைக் கிடைக்கலை", "No microphone found on this device"],
    mic_not_readable: ["வேற செயலி மைக்கை பயன்படுத்துது", "Microphone is busy in another app"],
    mic_err: ["மைக் தொடங்க முடியலை", "Couldn't start microphone"],
    agree: ["சரி, ஒப்புக்கொள்கிறேன்", "Yes, I agree"], or_say: ["“ஆமா” என்று சொன்னாலும் போதும்.", "You can also just say yes."],
    dec_h: ["சரி. எதுவும் சேமிக்கப்படவில்லை.", "Okay. Nothing was saved."], dec_p: ["நீங்க சொன்னது எல்லாம் அழிக்கப்பட்டது.", "Everything you said has been erased."],
    newcall: ["புதிய அழைப்பு", "New call"], hz_h: ["ஆபத்து! முதல்ல அழைங்க", "Danger. Call first"], hz_safe: ["நான் பாதுகாப்பா இருக்கேன் · தொடரு", "I'm safe · continue"],
    weak: ["இணையம் மெதுவா இருக்கு. கொஞ்சம் மெதுவா பேசுங்க, அல்லது டைப் செய்யுங்க.", "Weak network. Speak a little slower, or type."],
    off: ["இணையம் இல்லை. உங்க வரைவு பாதுகாப்பா இருக்கு.", "No internet. Your draft is safe."], reconn: ["மீண்டும் இணைக்கிறோம்…", "Reconnecting…"],
    ended: ["அழைப்பு முடிந்தது", "Call ended"], ended_p: ["எதுவும் அனுப்பப்படவில்லை.", "Nothing was sent."],
    loc_h: ["நீங்க இருக்கும் இடத்தை பகிரலாமா?", "Share where you are?"],
    loc_p: ["பிரச்சனை இருக்கும் இடத்துல இருந்தா மட்டும். ஒரு முறை தான்; சுமார் 100 மீட்டர் அளவுக்கு மட்டுமே வைத்திருப்போம்.", "Only if you're at the problem. Once only; we keep it rounded to about 100 m."],
    loc_tiles: ["வரைபடம் OpenStreetMap-இல் இருந்து வருகிறது.", "The map is loaded from OpenStreetMap."],
    loc_tiles_g: ["வரைபடம் Google Maps-இல் இருந்து வருகிறது.", "The map is loaded from Google Maps."], // pending O4
    loc_google: ["இடப் பெயருக்காக pin Google-க்கு அனுப்பப்படும்", "The pin is sent to Google to name the place"], // pending native review (O4)
    loc_y: ["இடத்தை பகிர", "Share location"], loc_n: ["வேண்டாம், அடையாளம் சொல்றேன்", "No, I'll name a landmark"],
    map_h: ["பிரச்சனை இங்கே தானா?", "Is the problem here?"], map_p: ["வரைபடத்தை நகர்த்தி, பின்னை சரியான இடத்தில் வைங்க.", "Drag the map to put the pin on the spot."],
    map_y: ["ஆம், இங்கே தான்", "Yes, it's here"], map_n: ["இல்லை, வேறு இடம்", "No, somewhere else"], map_me: ["என் இடம்", "My location"],
    callNum: ["அழைக்க", "Call"], confirmBtn: ["உறுதி", "Confirm"], attList: ["உங்க படங்கள், ஆவணங்கள்", "Your photos and files"],
    errSend: ["அனுப்ப முடியவில்லை.", "Could not send. Try again."], errChanged: ["வரைவு மாறிவிட்டது.", "The draft changed. Wait for read-back."],
    errConfirm: ["உறுதிப்படுத்துதல் ஏற்கப்படவில்லை.", "Confirmation not accepted. Try again."],
    my_drafts: ["என் வரைவுகள்", "My drafts"], drafts_local: ["வரைவுகள் இந்த phone-ல மட்டும்", "Drafts stay only on this phone"], clear_all: ["எல்லாம் அழி", "Clear all"], // pending O4
    spk_hint: ["Speaker / earphones பயன்படுத்துங்க", "Use speaker or earphones"], // pending O4
    gcc_pin_hint: ["வரைபடத்துல {lm} பக்கம் pin போடுங்க, அப்புறம் தெருவை தேர்ந்தெடுங்க", "Drop the pin near {lm} on the map, then pick the street"], // pending O4
  };
  let L = "ta";
  try { const sv = localStorage.getItem("nk.lang"); if (sv === "en" || sv === "ta") L = sv; } catch (_) {}
  document.documentElement.lang = L;
  const t = (k) => (S[k] ? S[k][L === "ta" ? 0 : 1] : k);
  const tl = (ta, en) => (L === "ta" ? ta : en) || ta || en || "";
  const isTa = (s) => /[\u0B80-\u0BFF]/.test(s || "");
  const ST_KEY = { connecting: "conn", initializing: "conn", listening: "listen", thinking: "think", speaking: "speak", idle: "ended" };
  const DRAFT_KEY = "nk.sealed", DRAFTS_KEY = "nk.drafts";
  let call = null, turnSeq = 0;
  function loadDrafts() { try { const a = JSON.parse(localStorage.getItem(DRAFTS_KEY) || "[]"); return Array.isArray(a) ? a : []; } catch (_) { return []; } }
  function saveDrafts(a) { try { if (a.length) localStorage.setItem(DRAFTS_KEY, JSON.stringify(a)); else localStorage.removeItem(DRAFTS_KEY); } catch (_) {} }
  function saveSealed(c, keep = true) {
    if (!c || c.stage !== "sealed") return;
    const snap = { stage: "sealed", case_id: c.case_id, facts: c.facts || [], copy: c.copy || null, submission: c.submission || null, draft_route: c.draft_route || null, gcc_draft: c.gcc_draft || null };
    try { sessionStorage.setItem(DRAFT_KEY, JSON.stringify(snap)); } catch (_) {}
    if (!keep) return;
    const id = snap.case_id || "—", route = (snap.copy && snap.copy.portal_id) || (snap.draft_route && (snap.draft_route.portal_id || snap.draft_route.department)) || "";
    saveDrafts([{ id, route, ts: Date.now(), card: snap }, ...loadDrafts().filter((x) => x.id !== id)].slice(0, 5));
  }
  function loadSealed() { try { const r = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || "null"); return r && r.stage === "sealed" ? r : null; } catch (_) { return null; } }
  function clearSealed() { try { sessionStorage.removeItem(DRAFT_KEY); } catch (_) {} }
  function newCall() { clearSealed(); dropFiles(); call = null; welcome(); }
  function restoreSealed(saved) { call = { mic: false, typing: false, ended: true, state: "idle", card: saved, talk: [], net: "ok", t0: Date.now(), consented: true, sealedSeen: true, hazardOff: false, gpsDone: true, note: "", files: [] }; renderCall(); }
  function draftsBtn() { const n = loadDrafts().length; return n ? h("button", { class: "btn block", type: "button", onclick: openDraftsSheet }, icon("list"), `${t("my_drafts")} (${n})`) : null; }
  function openDraftsSheet() {
    if (document.getElementById("drafts-dlg")) return;
    const d = h("dialog", { class: "attach", id: "drafts-dlg", "aria-labelledby": "md-h" });
    let dirty = false;
    const paint = () => {
      const list = loadDrafts();
      if (!list.length) { dirty = false; d.close(); if (call) renderMain(); else welcome(); return; }
      d.replaceChildren(h("div", { class: "grab", "aria-hidden": "true" }),
        h("div", { class: "shead" }, h("h2", { id: "md-h" }, `${t("my_drafts")} (${list.length})`), h("button", { class: "round", type: "button", "aria-label": t("close"), onclick: () => d.close() }, icon("x"))),
        h("p", { class: "hint" }, t("drafts_local")),
        h("ul", { class: "tray" }, list.map((x) => h("li", {},
          h("button", { class: "draft-item", type: "button", onclick: () => { dirty = false; d.close(); saveSealed(x.card, false); restoreSealed(x.card); } },
            h("b", { class: "mono" }, x.id), h("small", {}, [PORTAL_BODY[x.route] || x.route, NK.when(x.ts / 1000)].filter(Boolean).join(" · "))),
          h("button", { class: "x", type: "button", "aria-label": `${t("remove")} ${x.id}`, onclick: () => { dirty = true; saveDrafts(list.filter((y) => y !== x)); paint(); } }, icon("x"))))),
        h("button", { class: "btn quiet block", type: "button", onclick: () => { dirty = true; saveDrafts([]); paint(); } }, t("clear_all")));
    };
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => { d.remove(); if (dirty) { if (call) renderMain(); else welcome(); } });
    document.body.append(d); paint(); d.showModal();
  }

  // light / dark switch (follows the phone until tapped); the icon shows what a tap switches to
  function themeBtn() {
    const b = h("button", { class: "theme-btn", type: "button" });
    const paint = () => { const d = NK.theme.effective() === "dark"; b.replaceChildren(icon(d ? "sun" : "moon")); b.setAttribute("aria-label", d ? "Light theme" : "Dark theme"); };
    b.addEventListener("click", () => { NK.theme.toggle(); paint(); });
    paint();
    return b;
  }
  // wordmark: three rust bars (+ name on welcome)
  const mark = () => h("span", { class: "mark", "aria-hidden": "true" }, h("i"), h("i"), h("i"));
  const brand = () => h("span", { class: "brand" }, mark(), h("span", {}, t("brand")));
  function setLang(v) {
    if (v !== "ta" && v !== "en") return;
    L = v;
    document.documentElement.lang = v;
    try { localStorage.setItem("nk.lang", v); } catch (_) {}
    if (call) {
      renderHeader(); renderMain(); renderDock();
      if (call.mapPos) paintMapText();
      const gd = document.getElementById("gps-dlg");
      if (gd && gd.open) { gd.dataset.reopen = "1"; gd.close(); openGpsSheet(); }
    } else welcome();
  }
  const langSw = () => h("span", { class: "lang", role: "group", "aria-label": "Language" },
    h("button", { type: "button", "aria-pressed": String(L === "ta"), onclick: () => setLang("ta") }, "தமிழ்"),
    h("button", { type: "button", "aria-pressed": String(L === "en"), onclick: () => setLang("en") }, "EN"));
  function renderHeader() {
    const top = document.getElementById("top");
    if (!top || !call) return;
    const showEnd = !call.ended;
    top.replaceChildren(...[
      mark(),
      h("button", { class: "round", type: "button", hidden: true, "aria-label": t("help") }, "?"),
      h("span", { class: "spacer" }),
      langSw(),
      showEnd ? h("button", { class: "endb", type: "button", onclick: openEndSheet }, icon("hangup"), t("end")) : null,
    ].filter(Boolean));
  }

  // ---------- welcome ----------
  function welcome() {
    const insecure = !window.isSecureContext;
    $app.replaceChildren(h("div", { class: "c-wrap" },
      h("header", { class: "ph-top" }, brand(), h("span", { class: "spacer" }), themeBtn(), langSw()),
      h("main", { class: "ph-body welcome", id: "main" },
        h("h1", { class: "lead" }, t("w_h")),
        h("p", { class: "sub" }, t("w_p")),
        insecure ? h("p", { class: "banner warn", role: "status" }, icon("alert"), t("blk_h")) : null,
        EV.browser && EV.browser() === "inapp" ? h("section", { class: "banner warn mic-err", id: "inapp", role: "status" }, h("div", { class: "row" }, icon("alert"), h("span", {}, t("inapp"))), copyBtn(location.href, t("copy_link"), t("copy_link"))) : null, // P7-5e
        h("div", { class: "stack" },
          MIC.st !== "granted" && !(EV.browser && EV.browser() === "inapp") ? h("p", { class: "hint", id: "mic-primer" }, t("mic_primer")) : null, // P7-5a primer
          h("button", { class: "btn primary big block", type: "button", disabled: insecure, onclick: () => start(true) }, icon("mic"), t("start")),
          h("button", { class: "btn big block", type: "button", onclick: () => start(false) }, icon("key"), t("typein")),
          draftsBtn(),
          h("p", { class: "hint", id: "msg", "aria-live": "polite" }, t("w_priv")))),
      h("section", { class: "sheet" },
        h("ol", { class: "steps" },
          h("li", {}, h("b", {}, t("w_1"))),
          h("li", {}, h("b", {}, t("w_2"))),
          h("li", {}, h("b", {}, t("w_3")))))));
  }
  // ---------- start ----------
  function loadScript(src, ready) {
    if (ready()) return Promise.resolve();
    return new Promise((ok, bad) => { const s = h("script", { src }); s.onload = ok; s.onerror = () => bad(new Error("the call library did not load")); document.head.append(s); });
  }
  function pushTalk(who, text, id) {
    if (!call || !text) return;
    const list = call.talk, last = list[list.length - 1];
    const hit = id ? list.find((x) => x.id === id) : null;
    if (hit) hit.text = text;
    else if (!id && last && last.who === who && last.text === text) return;
    else list.push({ who, text, id });
    paintTalk();
  }
  const talkNode = (ln) => h("div", { class: `ln${ln.who === "you" ? " me" : ""}` },
    h("span", { class: "who" }, ln.who === "you" ? t("you") : [mark(), t("brand")]),
    h("p", { class: "tx", lang: isTa(ln.text) ? "ta" : null }, ln.text));
  function paintTalk() {
    const el = document.getElementById("talk");
    if (!el || !call) return;
    el.replaceChildren(...call.talk.map(talkNode));
    const m = document.getElementById("main"), c = call.card || {};
    if (m && c.stage !== "sealed" && !hazFull(c) && !m.querySelector(".sheet")) m.scrollTop = m.scrollHeight;
  }
  const hooks = {
    state: (s) => { if (call) { call.state = s; paintState(); } },
    them: (tx, id) => pushTalk("them", tx, id),
    you: (tx, id) => pushTalk("you", tx, id),
    card: (c) => onCard(c),
    net: (k) => { if (call) { if (k === "reconnecting" && call.net !== k) EV.send("reconnect"); call.net = k; paintBanner(); } },
    ended: () => endCall(),
  };
  const AUDIO_OPTS = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  function grabMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return Promise.reject({ name: "NotSupportedError" });
    MIC.pre = MIC.st; MIC.fast = false; const t0 = Date.now(); // P7-5: state before asking; fast_fail = NotAllowedError in < 300 ms (OS block, no prompt)
    if (MIC.st === "denied") return Promise.reject({ name: "NotAllowedError" }); // P7-5b: already denied -> straight to help, no prompt
    return navigator.mediaDevices.getUserMedia({ audio: AUDIO_OPTS }).then((s) => {
      const tr = s.getAudioTracks()[0];
      if (!tr) throw { name: "NotFoundError" };
      return tr;
    }, (e) => { MIC.fast = !!e && e.name === "NotAllowedError" && Date.now() - t0 < 300; throw e; });
  }
  function onMicFail(e) {
    if (!call || call.ended) return;
    const name = (e && e.name) || "Error";
    call.micErr = name; call.mic = false;
    EV.send("mic_denied", { name, perm_state: MIC.pre || MIC.st, fast_fail: MIC.fast });
    renderDock(); renderMain();
  }
  function retryMic(btn) {
    if (!call || call.ended) return;
    const useReal = !DEMO || q.get("mic") === "live";
    const p = useReal ? grabMic() : Promise.resolve(null);
    if (btn) btn.disabled = true;
    p.then(async (track) => {
      if (!call || call.ended) { if (track) track.stop(); return; }
      if (track && call.lk) {
        const pub = await call.lk.localParticipant.publishTrack(track, { source: window.LivekitClient.Track.Source.Microphone });
        call.micTrack = (pub && pub.track) || track;
      } else if (track) call.micTrack = track;
      call.mic = true; call.micErr = null; call.muted = false;
      EV.send("mic_allowed");
      renderDock(); renderMain();
    }).catch((e) => { if (btn) btn.disabled = false; onMicFail(e); });
  }
  async function start(mic) {
    // Acquire mic inside the Start tap gesture before any await so Android Chrome keeps user activation.
    clearSealed();
    const wantRealMic = mic && (!DEMO || q.get("mic") === "live");
    const micP = wantRealMic ? grabMic().then((track) => ({ track }), (err) => ({ err })) : null;
    const msg = document.getElementById("msg");
    call = { mic, typing: !mic, state: "connecting", card: { stage: "consent", facts: [], missing: [] }, talk: [], net: "ok", t0: Date.now(), consented: false, sealedSeen: false, hazardOff: false, gpsDone: false, note: "", files: [], maps: { provider: "leaflet" } };
    if (DEMO) {
      renderCall();
      EV.call(`demo-${Math.random().toString(16).slice(2, 10)}`);
      if (micP) {
        const res = await micP;
        if (res.track) { call.micTrack = res.track; EV.send("mic_allowed"); } else onMicFail(res.err);
      } else if (mic) {
        const dm = q.get("mic");
        if (dm && dm !== "ok") onMicFail({ name: dm === "denied" ? "NotAllowedError" : dm });
        else EV.send("mic_allowed");
      }
      try { await loadScript("/assets/demo.js", () => window.NKDemo); call.room = await window.NKDemo.start(DEMO, hooks); EV.send("connected"); } catch (e) { call.note = e.message; EV.send("error", { code: "demo_failed" }); }
      if (!mic) EV.once("typed_fallback_used");
      return renderMain();
    }
    try {
      msg.textContent = t("conn");
      await loadScript(LK_SRC, () => window.LivekitClient);
      msg.textContent = t("conn");
      const r = await fetch("/v1/public/calls", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ agent_id: AGENT }) });
      const c = await r.json();
      if (!r.ok) throw new Error(r.statusText);
      call.maps = c.maps || { provider: "leaflet" };
      if (/^(localhost|127\.0\.0\.1)$/.test(location.hostname)) { try { call.maps = JSON.parse(localStorage.getItem("nk-maps")) || call.maps; } catch (_) {} }
      EV.call(c.room_name);
      await connect(c, mic, micP);
    } catch (e) {
      if (micP) micP.then((r) => r && r.track && r.track.stop());
      call = null; EV.send("error", { code: "start_failed" }); msg.textContent = `${t("errSend")} (${e.message})`;
    }
  }
  async function connect(c, mic, micP) {
    const LK = window.LivekitClient, E = LK.RoomEvent;
    const room = new LK.Room({ disconnectOnPageLeave: false, audioCaptureDefaults: AUDIO_OPTS });
    call.lk = room; call.conn = c;
    call.room = { control: (p) => rpc(p), stop: () => room.disconnect() };
    renderCall();
    room.on(E.TrackSubscribed, (t) => { if (t.kind === "audio") { const a = t.attach(h("audio", { autoplay: true, playsinline: true })); call.rTrack = t.mediaStreamTrack || (a.srcObject && a.srcObject.getAudioTracks && a.srcObject.getAudioTracks()[0]) || null; document.body.append(a); } });
    room.on(E.ParticipantAttributesChanged, (ch) => { if (ch["lk.agent.state"]) hooks.state(ch["lk.agent.state"]); });
    room.on(E.ParticipantDisconnected, (p) => { if (p.kind === LK.ParticipantKind.AGENT && (!audioLive() || call.card.stage === "sealed" || call.card.stage === "ended" || !call.consented)) room.disconnect(); });
    room.on(E.Disconnected, () => onDrop());
    room.on(E.Reconnecting, () => hooks.net("reconnecting"));
    room.on(E.SignalReconnecting, () => hooks.net("reconnecting"));
    room.on(E.Reconnected, async () => { hooks.net("ok"); await ensureMic(false); rpc({ action: "rejoin" }).catch(() => {}); });
    room.on(E.ConnectionQualityChanged, (qual, p) => { if (p === room.localParticipant) hooks.net(qual === "poor" ? "poor" : call && call.net === "poor" ? "ok" : call && call.net); });
    room.on(E.DataReceived, (payload, _p, _k, topic) => { if (topic === "nk.card") { try { onCard(JSON.parse(new TextDecoder().decode(payload))); } catch (_) { /* bad packet */ } } });
    room.registerTextStreamHandler("lk.transcription", async (reader, info) => {
      const mine = info.identity === room.localParticipant.identity;
      const attrs = (reader && reader.info && reader.info.attributes) || (info && info.attributes) || {};
      const seg = attrs["lk.segment_id"];
      const id = seg ? `${mine ? "u" : "a"}:${seg}` : ++turnSeq;
      let text = "";
      for await (const chunk of reader) { text += chunk; (mine ? hooks.you : hooks.them)(text, id); }
    });
    await room.connect(c.livekit_url, c.token);
    EV.send("connected");
    if (mic) {
      const res = micP ? await micP : { err: { name: "NotSupportedError" } };
      if (call && !call.ended && res.track) {
        try {
          const pub = await room.localParticipant.publishTrack(res.track, { source: LK.Track.Source.Microphone });
          call.micTrack = (pub && pub.track) || res.track;
          call.micErr = null;
          EV.send("mic_allowed");
        } catch (e) { res.track.stop(); onMicFail(e); }
      } else {
        if (res.track) res.track.stop();
        onMicFail(res.err);
      }
    } else EV.once("typed_fallback_used");
  }
  const audioLive = () => !!(call && call.rTrack && call.rTrack.readyState === "live");
  async function ensureMic(repub) {
    if (!call || call.ended || !call.mic || !call.lk) return;
    const mt = call.micTrack && (call.micTrack.mediaStreamTrack || call.micTrack), dead = !call.micTrack || (mt && mt.readyState === "ended");
    if (!dead && !repub) return;
    let tr = call.micTrack;
    if (dead) { EV.send("mic_track_ended"); try { tr = await grabMic(); } catch (e) { return onMicFail(e); } if (!call || call.ended) return tr.stop(); }
    if (call.muted && "enabled" in tr) tr.enabled = false;
    try { const pub = await call.lk.localParticipant.publishTrack(tr, { source: window.LivekitClient.Track.Source.Microphone }); call.micTrack = (pub && pub.track) || tr; if (call.muted && typeof call.micTrack.mute === "function") call.micTrack.mute(); if (dead) EV.send("mic_restarted"); } catch (_) {}
  }
  function onDrop() {
    if (!call || call.ended) return;
    const c = call.card || {};
    if (call.userEnd || c.stage === "sealed" || c.stage === "ended" || call.serverOutcome || !call.lk || !call.conn) return endCall();
    hooks.net("reconnecting");
    if (call.reconnT) return;
    const retry = async (n) => {
      if (!call || call.ended || call.card.stage === "sealed") return;
      try { await call.lk.connect(call.conn.livekit_url, call.conn.token); call.reconnT = null; hooks.net("ok"); await ensureMic(true); rpc({ action: "rejoin" }).catch(() => {}); }
      catch (_) { if (call && !call.ended) { if (n < 5 || audioLive()) call.reconnT = setTimeout(() => retry(n + 1), Math.min(5000, 1000 * (n + 1))); else { call.reconnT = null; fetch(`/v1/public/calls/${encodeURIComponent(call.conn.room_name)}/card`).then((r) => r.ok ? r.json() : null).then((d) => { if (d && d.card) onCard(d.card); else endCall(); }).catch(() => endCall()); } } }
    };
    call.reconnT = setTimeout(() => retry(0), 800);
  }
  async function rpc(payload) {
    const room = call.lk, LK = window.LivekitClient;
    const agent = [...room.remoteParticipants.values()].find((p) => p.kind === LK.ParticipantKind.AGENT || p.attributes["lk.agent.state"]);
    if (!agent) throw new Error("the helper hasn't joined yet");
    return JSON.parse(await room.localParticipant.performRpc({ destinationIdentity: agent.identity, method: "nk.control", payload: JSON.stringify(payload) }) || "{}");
  }
  async function control(payload) {
    try { return await call.room.control(payload); }
    catch (_) { call.note = t("errSend"); EV.send("error", { code: "control_failed" }); renderMain(); return null; }
  }
  // End asks once in a bottom sheet; Keep going is the bigger primary button
  function openEndSheet() {
    const d = h("dialog", { class: "attach", "aria-labelledby": "end-h" },
      h("div", { class: "grab", "aria-hidden": "true" }),
      h("h2", { id: "end-h" }, t("end_q")),
      h("p", { class: "hint" }, t("end_p")),
      h("div", { class: "stack" },
        h("button", { class: "btn primary big block", type: "button", onclick: () => d.close() }, t("end_n")),
        h("button", { class: "btn end-confirm block", type: "button", onclick: () => { d.close(); call.userEnd = true; endCall(); } }, icon("hangup"), t("end_y"))));
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => { d.remove(); const b = document.querySelector(".dock-row button:nth-child(3)"); if (b) b.focus(); });
    document.body.append(d); d.showModal();
  }
  function endCall() {
    if (!call || call.ended) return;
    closeMap(); clearTimeout(call.reconnT); call.reconnT = null;
    call.ended = true; call.state = "idle";
    if (!call.consented) EV.consent("declined");
    EV.end();
    try { if (call.micTrack) { call.micTrack.stop(); call.micTrack = null; } } catch (_) { /* gone */ }
    try { call.lk && call.lk.localParticipant.setMicrophoneEnabled(false); } catch (_) { /* gone */ }
    try { call.room && call.room.stop(); } catch (_) { /* gone */ }
    if (call.card.stage !== "sealed") { const saved = loadSealed(); if (saved) call.card = saved; }
    renderHeader(); renderMain(); paintState(); renderDock();
  }
  function onCard(c) {
    if (!call) return;
    const prev = call.card || {};
    if (!isReadback(c) || (c.confirmations || 0) > (prev.confirmations || 0)) call.confirmErr = null;
    if ((c.revision || 0) > (prev.revision || 0) && (c.confirmations || 0) === 0 && (prev.confirmations || 0) > 0) call.revReset = true;
    else if ((c.confirmations || 0) > 0 || !isReadback(c)) call.revReset = false;
    call.card = c;
    if (call.net === "reconnecting") call.net = "ok";
    if (c.outcome) call.serverOutcome = c.outcome; else if (c.stage === "ended") call.serverOutcome = call.consented ? "incomplete" : "declined";
    if (!call.consented && c.stage !== "consent" && c.stage !== "ended") { call.consented = true; EV.consent(call.consentTapped ? "tap" : "voice"); if (!call.typing) renderDock(); }
    if (isReadback(c)) EV.once("readback");
    if (c.stage === "sealed") {
      saveSealed(c);
      if (!call.sealedSeen) {
        call.sealedSeen = true; call.justSealed = true; chime();
        const g = c.gcc_draft;
        EV.send("sealed", g && g.ward_confident === true && g.ward ? { ward: g.ward } : { district: (c.draft_route || {}).district || "unknown" });
      }
    }
    renderMain();
    call.justSealed = false;
  }

  // ---------- live screen ----------
  function renderCall() {
    $app.replaceChildren(h("div", { class: "c-wrap in-call" },
      h("header", { class: "ph-top", id: "top" }),
      h("div", { id: "banner" }),
      h("main", { class: "ph-body", id: "main" }),
      h("div", { class: "strip-bar", id: "strip", hidden: true }),
      h("footer", { class: "ph-dock", id: "dock" })));
    renderHeader(); renderDock(); renderMain();
  }
  // Bottom dock: three equal columns — Type | Mic (64 px round) | Place (after consent).
  function renderDock() {
    const dock = document.getElementById("dock");
    if (!dock || !call) return;
    const sealed = call.card.stage === "sealed";
    if (sealed || call.mapPos) { dock.hidden = true; dock.replaceChildren(); return; }
    dock.hidden = false;
    if (call.ended) {
      dock.replaceChildren(h("button", { class: "btn primary big block", type: "button", onclick: newCall }, t("newcall")));
      return;
    }
    if (call.typing) { dock.replaceChildren(writerForm()); return; }
    const n = call.files.length, offMic = call.muted || !call.mic;
    const row = h("div", { class: "dock-row" },
      h("button", { class: "side", type: "button", onclick: () => { call.typing = true; renderDock(); const ta = document.getElementById("t"); if (ta) ta.focus(); } }, icon("key"), t("type")),
      h("button", { class: `micb${offMic ? " off" : ""}`, type: "button", disabled: !call.mic, "aria-pressed": String(!!call.muted), onclick: () => setMuted(!call.muted) },
        h("span", { class: "c" }, icon(offMic ? "micoff" : "mic")), t(offMic ? "unmute" : "mute")),
      // D57: hidden until document reading lands
      // h("button", { class: "side", type: "button", "aria-haspopup": "dialog", onclick: openAttach },
      //   icon("clip"), n ? h("span", { class: "badge", "aria-hidden": "true" }, String(n)) : null, t("attach")),
      call.consented && "geolocation" in navigator
        ? h("button", { class: "side", id: "dock-pin", type: "button", "aria-haspopup": "dialog", onclick: openGpsSheet }, icon("pin"), t("f_place"))
        : h("span", { class: "side", "aria-hidden": "true" }));
    dock.replaceChildren(row);
  }

  // ---------- writer: full-width textarea above the keyboard, 400-char cap, clean() on paste/send ----------
  const TEXT_MAX = 400;
  const coarse = matchMedia("(pointer: coarse)").matches;
  const clean = (s) => s.replace(/[\u200B\u200C\u200D\uFEFF]/g, (c) => (c === "\u200C" || c === "\u200D" ? c : "")).replace(/\r\n?/g, "\n").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n");
  function writerForm() {
    const count = h("span", { class: "count", id: "t-count", "aria-live": "polite" });
    const cut = h("p", { class: "hint", id: "t-cut", role: "status", hidden: true });
    const ta = h("textarea", { id: "t", name: "t", lang: "ta", rows: "3", placeholder: t("w_title"), autocomplete: "off", maxlength: String(TEXT_MAX), enterkeyhint: coarse ? "enter" : "send", "aria-describedby": "t-count" });
    ta.value = call.draft || "";
    const fit = () => {
      ta.style.height = "auto";
      ta.style.height = `${Math.max(96, Math.min(ta.scrollHeight + 2, 180))}px`;
      const len = ta.value.length;
      count.textContent = len > 200 ? `${len}/${TEXT_MAX}` : "";
      count.className = `count${len > TEXT_MAX * 0.9 ? " near" : ""}`;
      call.draft = ta.value;
    };
    const sendBtn = h("button", { class: "btn primary big", type: "submit" }, icon("send"), t("send"));
    const close = () => { call.typing = false; renderDock(); const b = document.querySelector(".dock-row button:nth-child(1)"); if (b) b.focus(); };
    const send = async () => {
      const tx = clean(ta.value).trim();
      if (!tx) return;
      if (tx.length > TEXT_MAX) { cut.textContent = t("too_long"); cut.hidden = false; return; }
      sendBtn.disabled = true;
      const r = await control({ action: "text", text: tx });
      sendBtn.disabled = false;
      if (!r || r.ok === false) {
        if (r) { cut.textContent = t(r.reason === "too_long" ? "too_long" : r.reason === "too_fast" ? "too_fast" : "errSend"); cut.hidden = false; }
        return;
      }
      EV.once("typed_fallback_used"); hooks.you(tx); ta.value = ""; call.draft = ""; cut.hidden = true; fit();
      if (call.note) { call.note = ""; renderMain(); }
    };
    ta.addEventListener("input", () => { cut.hidden = true; fit(); });
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === "Enter" && !e.shiftKey && !coarse && !e.isComposing) { e.preventDefault(); send(); }
    });
    ta.addEventListener("paste", (e) => {
      const raw = e.clipboardData && e.clipboardData.getData("text/plain");
      if (!raw) return;
      e.preventDefault();
      const room = TEXT_MAX - (ta.value.length - (ta.selectionEnd - ta.selectionStart));
      const tx = clean(raw);
      ta.setRangeText(tx.slice(0, Math.max(0, room)), ta.selectionStart, ta.selectionEnd, "end");
      fit();
      if (tx.length > room) { count.textContent = `${ta.value.length}/${TEXT_MAX}`; count.className = "count near"; cut.textContent = t("paste_cut"); cut.hidden = false; }
    });
    requestAnimationFrame(fit);
    return h("form", { class: "writer", onsubmit: (e) => { e.preventDefault(); send(); } },
      h("div", { class: "wt" },
        h("label", { class: "w-lbl", for: "t" }, t("w_title")),
        h("button", { class: "round", type: "button", "aria-label": t("close"), onclick: close }, icon("x"))),
      ta, cut,
      h("div", { class: "wr" }, count, sendBtn));
  }

  // ---------- photos and papers (helpers, documented complaints) ----------
  // Photos are re-drawn on a canvas: that drops EXIF (camera GPS, phone model) and shrinks them to <= 1600 px for 2G.
  const MAX_FILES = 6, MAX_BYTES = 10 * 1024 * 1024;
  async function addFiles(list, out) {
    for (const f of [...list]) {
      if (call.files.length >= MAX_FILES) { out.textContent = `Up to ${MAX_FILES} files.`; break; }
      if (f.size > MAX_BYTES) { out.textContent = `${f.name} is over 10 MB; take a smaller photo.`; continue; }
      let blob = f, name = f.name || "photo.jpg";
      if (f.type.startsWith("image/")) {
        try {
          const bmp = await createImageBitmap(f);
          const k = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
          const cv = h("canvas", { width: Math.round(bmp.width * k), height: Math.round(bmp.height * k) });
          cv.getContext("2d").drawImage(bmp, 0, 0, cv.width, cv.height);
          blob = await new Promise((ok) => cv.toBlob(ok, "image/jpeg", 0.82));
          name = name.replace(/\.[^.]+$/, "") + ".jpg";
        } catch (_) { /* keep the original if the phone can't decode it */ }
      }
      call.files.push({ id: Math.random().toString(36).slice(2), name, kind: blob.type.startsWith("image/") ? "image" : "file", blob, url: blob.type.startsWith("image/") ? URL.createObjectURL(blob) : null, size: blob.size });
    }
    renderDock(); renderMain();
  }
  function dropFiles() { (call && call.files || []).forEach((f) => f.url && URL.revokeObjectURL(f.url)); }
  const kb = (n) => (n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);
  function fileChips() {
    return h("div", { class: "files", "aria-label": t("attList") }, call.files.map((f) =>
      h("span", { class: "file" },
        icon(f.kind === "image" ? "image" : "file"),
        h("span", { class: "fname" }, f.name),
        h("button", { type: "button", "aria-label": `${t("remove")} ${f.name}`, onclick: () => { if (f.url) URL.revokeObjectURL(f.url); call.files = call.files.filter((x) => x !== f); renderDock(); renderMain(); } }, icon("x")))));
  }
  function fileTray(big, maxMb) {
    return h("ul", { class: `tray${big ? " big" : ""}`, "aria-label": t("attList") }, call.files.map((f) => {
      const over = maxMb && f.size > maxMb * 1024 * 1024;
      return h("li", {}, f.url ? h("img", { src: f.url, alt: "", width: big ? 56 : 36, height: big ? 56 : 36 }) : h("span", { class: "ficon" }, icon("file")),
        h("span", { class: "fname" }, f.name, big ? h("small", {}, kb(f.size)) : null, over ? h("span", { class: "tag warn" }, t("too_big").replace("{mb}", maxMb)) : null),
        h("button", { class: "x", type: "button", "aria-label": `${t("remove")} ${f.name}`, onclick: () => { if (f.url) URL.revokeObjectURL(f.url); call.files = call.files.filter((x) => x !== f); renderDock(); renderMain(); } }, icon("x")));
    }));
  }
  function openAttach() {
    const out = h("p", { class: "hint", "aria-live": "polite" });
    const pick = (accept, capture, multiple) => { const i = h("input", { type: "file", accept, capture, multiple, class: "sr", tabindex: "-1" }); i.addEventListener("change", async () => { out.textContent = ""; await addFiles(i.files, out); if (!out.textContent) d.close(); }); return i; };
    const cam = pick("image/*", "environment", false), gal = pick("image/*", null, true), doc = pick("application/pdf,image/*", null, true);
    const opt = (ic, k, input) => h("button", { class: "opt", type: "button", onclick: () => input.click() }, h("span", { class: "oi" }, icon(ic)), h("span", {}, t(k)));
    const d = h("dialog", { class: "attach", "aria-labelledby": "at-h" },
      h("div", { class: "grab", "aria-hidden": "true" }),
      h("div", { class: "shead" },
        h("h2", { id: "at-h" }, t("at_h")),
        h("button", { class: "round", type: "button", "aria-label": t("close"), onclick: () => d.close() }, icon("x"))),
      h("div", { class: "opts" }, opt("camera", "at_cam", cam), opt("image", "at_gal", gal), opt("file", "at_file", doc)),
      h("p", { class: "note plain" }, icon("info"), h("span", {}, t("at_note"))),
      out, cam, gal, doc);
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => { d.remove(); const b = document.querySelector(".dock-row button:nth-child(3)"); if (b) b.focus(); });
    document.body.append(d); d.showModal();
  }
  // On the copy card: send the draft text with the files through the phone's share sheet (WhatsApp, Gmail…), when the phone can.
  function attachBlock(text, maxMb) {
    if (!call.files.length) return null;
    const files = call.files.map((f) => new File([f.blob], f.name, { type: f.blob.type }));
    const can = navigator.canShare && navigator.canShare({ files });
    const out = h("p", { class: "hint", "aria-live": "polite" });
    return h("section", { class: "attached", "aria-labelledby": "af-h" },
      h("h3", { id: "af-h" }, `${t("attList")} (${files.length})`),
      fileTray(true, maxMb),
      can ? h("button", { class: "btn primary block", type: "button", onclick: async () => { try { await navigator.share({ text, files }); } catch (_) {} } }, icon("share"), t("send"))
        : null,
      h("p", { class: "hint" }, t("at_note")),
      // D57: hidden until document reading lands
      // h("button", { class: "btn sm quiet", type: "button", onclick: openAttach }, icon("clip"), t("attach")),
      out);
  }
  // mute: only the browser's microphone track; the agent keeps talking and the typing box still works
  function setMuted(m) {
    if (!call) return;
    call.muted = m; EV.send(m ? "mute" : "unmute");
    try {
      if (call.micTrack && typeof call.micTrack.mute === "function") m ? call.micTrack.mute() : call.micTrack.unmute();
      else if (call.micTrack && "enabled" in call.micTrack) call.micTrack.enabled = !m;
      else if (call.lk) call.lk.localParticipant.setMicrophoneEnabled(!m);
    } catch (_) { /* reconnecting: applied on next render */ }
    if (call.room) call.room.control({ action: "mute", on: m }).catch(() => {});
    renderDock(); paintState();
  }
  function paint(id, t) { const el = document.getElementById(id); if (el) el.textContent = t; }
  const isReadback = (c) => !!(call && !call.ended && c.stage !== "sealed" && (c.stage === "confirm" || c.stage === "readback" || c.can_confirm));
  const hazFull = (c) => !!(c && c.hazard && !c.hazard.safe_ack && !call.hazardOff);
  const panelOnScreen = (c) => !!(hazFull(c) || c.stage === "sealed" || call.ended || gpsWanted(c) || isReadback(c) ||
    (c.stage === "consent" && !call.ended));
  function paintState() {
    const el = document.getElementById("now");
    if (!el || !call) return;
    const k = call.muted && !call.ended ? "mute" : ({ listening: "listen", speaking: "speak", thinking: "think" }[call.state] || "wait");
    el.dataset.k = k;
    paint("st-ta", panelOnScreen(call.card || {}) ? "" : (k === "mute" ? t("muted") : t(ST_KEY[call.state] || "conn")));
  }
  function paintBanner() {
    const b = document.getElementById("banner");
    if (!b || !call) return;
    const k = !navigator.onLine ? "offline" : call.net;
    const MSG = { offline: ["bad", "off"], reconnecting: ["warn", "reconn"], poor: ["warn", "weak"] }[k];
    b.replaceChildren(...(MSG ? [h("p", { class: `banner ${MSG[0]}`, role: "status" }, icon("wifi"), h("span", {}, t(MSG[1])))] : []));
  }

  function renderMain() {
    const main = document.getElementById("main");
    if (!main || !call) return;
    const c = call.card || {};
    const sealed = c.stage === "sealed", haz = hazFull(c), rb = isReadback(c) && !haz;
    if (call.mapPos && (haz || sealed || call.ended)) closeMap();
    if (haz || sealed || call.ended) { const gd = document.getElementById("gps-dlg"); if (gd && gd.open) gd.close(); }
    main.replaceChildren(...[
      h("p", { class: "now", id: "now", "data-k": "wait", role: "status", "aria-live": "polite" },
        h("span", { class: "meter", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i"), h("i")),
        h("b", { id: "st-ta" })),
      haz ? hazard(c.hazard) : c.hazard && !sealed && !call.ended ? hazard(c.hazard, true) : null,
      call.micErr && !call.ended && !sealed ? micErrBanner(call.micErr) : null,
      !call.ended && !sealed && /Android/i.test(navigator.userAgent) ? h("p", { class: "hint xs", id: "spk-hint" }, t("spk_hint")) : null,
      rb ? readbackBlock(c) : sealed ? sealedScreen(c) : [
        h("div", { class: "talk", id: "talk", "aria-live": "polite" }, call.talk.map(talkNode)),
        c.stage === "consent" && !call.ended ? consentSheet() : null,
        call.files.length ? fileChips() : null,
        call.ended ? h("section", { class: "sheet" }, h("h2", {}, t(call.serverOutcome === "declined" || !call.consented ? "dec_h" : "ended")),
          call.serverOutcome === "declined" || !call.consented ? h("p", { class: "hint" }, t("dec_p")) : call.serverOutcome === "incomplete" ? h("p", { class: "hint" }, t("ended_p")) : null) : null,
      ],
      call.note ? h("p", { class: "hint", role: "status" }, call.note) : null,
      DEMO ? demoBar() : null].flat().filter(Boolean));
    paintState(); paintBanner();
    const st = document.getElementById("strip"), showSt = !call.ended && c.stage === "collecting" && !haz && !call.mapPos;
    if (st) { st.hidden = !showSt; st.replaceChildren(...(showSt ? [draftStrip(c)] : [])); }
    const awaited = main.querySelector(".sheet");
    if (haz || sealed || rb) main.scrollTop = 0;
    else if (awaited) main.scrollTop = Math.max(0, awaited.offsetTop - main.offsetTop - 58);
    else if (call.talk.length) main.scrollTop = main.scrollHeight;
    if (sealed || call.ended) { renderHeader(); renderDock(); }
    if (gpsWanted(c) && !call.gpsPrompted) { call.gpsPrompted = true; openGpsSheet(); }
  }

  const MIC_ERR = { NotAllowedError: "mic_not_allowed", PermissionDeniedError: "mic_not_allowed", NotFoundError: "mic_not_found", DevicesNotFoundError: "mic_not_found", NotReadableError: "mic_not_readable", TrackStartError: "mic_not_readable" };
  const micHelp = () => (EV.browser && EV.browser() === "samsung" ? "mic_samsung" : /iPhone|iPad|iPod/.test(UA) ? "mic_ios" : /Android/.test(UA) ? "mic_android" : "mic_lock"); // P7-5c
  function micErrBanner(name) {
    const k = MIC_ERR[name] || "mic_err";
    return h("section", { class: "banner warn mic-err", role: "alert" },
      h("div", { class: "row" }, icon("micoff"), h("span", {}, t(k))),
      k === "mic_not_allowed" ? h("p", {}, t(micHelp())) : null,
      k === "mic_not_allowed" && MIC.fast && /Android/.test(UA) ? h("p", {}, t("mic_os").replace("{b}", EV.browser && EV.browser() === "samsung" ? "Samsung Internet" : "Chrome")) : null, // P7-5d
      h("div", { class: "stack" },
        h("button", { class: "btn primary block", type: "button", onclick: (e) => retryMic(e.currentTarget) }, icon("mic"), t("retry_mic")),
        h("button", { class: "btn block", type: "button", onclick: () => { call.typing = true; renderDock(); const ta = document.getElementById("t"); if (ta) ta.focus(); } }, icon("key"), t("typein"))));
  }
  function hazard(hz, mini) {
    const nums = [...new Set(String(hz.emergency_number || "").match(/\b\d{3,4}\b/g) || [])];
    if (mini) { const n = nums[0] || "1912"; return h("a", { class: "hazard bar", href: `tel:${n}`, role: "status", onclick: () => EV.send("call_tapped") }, h("span", {}, icon("alert"), `${n} · ${t("callNum")}`), icon("phone")); }
    return h("section", { class: "hazard", role: "alert" },
      h("h2", {}, icon("alert"), t("hz_h")),
      h("p", { lang: "ta" }, hz.message_ta),
      nums.map((n, i) => h("a", { class: `btn big block ${i ? "" : "danger"}`, href: `tel:${n}`, onclick: () => EV.send("call_tapped") }, icon("phone"), `${n} · ${t("callNum")}`)),
      h("button", { class: "btn quiet block", type: "button", onclick: () => { call.hazardOff = true; renderMain(); } }, t("hz_safe")));
  }
  function consentSheet() {
    return h("section", { class: "sheet", "aria-labelledby": "cn-h" },
      h("p", { class: "hint", id: "cn-h" }, t("or_say")),
      h("button", { class: "btn ok big block", type: "button", onclick: (e) => { e.currentTarget.disabled = true; call.consentTapped = true; control({ action: "consent" }); } }, icon("check"), t("agree")));
  }
  // Pass 3: the agent sets card.gps.ask after consent; nothing about location is requested until the caller taps Share location.
  const gpsWanted = (c) => !call.ended && !call.gpsDone && c.stage !== "consent" && c.gps && c.gps.ask && "geolocation" in navigator;
  let gmapRej = null, gmapDead = false;
  const useGmap = () => !!(call && call.maps && call.maps.provider === "google" && call.maps.key && !call.gmapBad && !gmapDead);
  const gPlace = (c) => { const p = call && call.gmapOk && c && c.gps && c.gps.place; const n = p && tl(p.name_ta, p.name_en); return n ? `📍 ${n} · Google Maps` : null; };
  function gmapFail() {
    if (!call || call.gmapBad) return;
    call.gmapBad = true; call.gmapOk = false; gmapDead = true;
    if (gmapRej) { const r = gmapRej; gmapRej = null; r(new Error("gmap auth")); }
    else if (call.mapPos) { const c = call.mapCoords; closeMap(); if (c) openMap(c); }
  }
  function loadGmap(key) {
    window.gm_authFailure = gmapFail;
    if (window.google && window.google.maps && window.google.maps.Map) return Promise.resolve();
    return new Promise((ok, bad) => {
      const done = (fn, v) => { clearTimeout(tm); gmapRej = null; fn(v); };
      const tm = setTimeout(() => done(bad, new Error("gmap timeout")), 4000);
      gmapRej = (e) => done(bad, e); window.nkGmapReady = () => done(ok);
      const s = h("script", { src: `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(key)}&v=weekly&loading=async&language=${L === "ta" ? "ta" : "en"}&region=IN&callback=nkGmapReady` });
      s.onerror = () => done(bad, new Error("gmap load")); document.head.append(s);
    });
  }
  function loadLeaflet() {
    if (!document.querySelector(`link[href="${LEAFLET_CSS}"]`)) document.head.append(h("link", { rel: "stylesheet", href: LEAFLET_CSS }));
    return loadScript(LEAFLET_JS, () => window.L);
  }
  function mapPin() {
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 30"); svg.setAttribute("aria-hidden", "true");
    const p = document.createElementNS(ns, "path"); p.setAttribute("d", "M12 29s10-9.5 10-17A10 10 0 0 0 2 12c0 7.5 10 17 10 17z"); p.setAttribute("fill", "currentColor");
    const c = document.createElementNS(ns, "circle"); c.setAttribute("cx", "12"); c.setAttribute("cy", "12"); c.setAttribute("r", "4"); c.setAttribute("fill", "var(--surface)");
    svg.append(p, c);
    return h("span", { class: "pinc", "aria-hidden": "true" }, svg);
  }
  function paintMapText() {
    paint("mp-h", t("map_h")); paint("mp-p", t("map_p")); paint("mp-n", t("map_n")); paint("mp-pl", gPlace(call.card) || "");
    const y = document.querySelector("#mp-y span"); if (y) y.textContent = t("map_y");
    const me = document.getElementById("mp-me"); if (me) me.setAttribute("aria-label", t("map_me"));
  }
  function closeMap() {
    if (call && call.lmap) { try { call.lmap.remove(); } catch (_) {} call.lmap = null; }
    if (call) { call.gmap = null; call.mapPos = null; }
    const scr = document.getElementById("map-scr"); if (scr) scr.remove();
    const main = document.getElementById("main"); if (main) main.hidden = false;
    renderDock();
  }
  async function openMap(coords) {
    if (!call || call.ended || call.card.stage === "sealed") return;
    call.mapCoords = coords; let isG = useGmap();
    if (isG) { try { await loadGmap(call.maps.key); } catch (_) { call.gmapBad = true; isG = false; } }
    if (!isG) await loadLeaflet();
    if (!call || call.ended || call.card.stage === "sealed") return;
    const lat = coords.latitude, lon = coords.longitude, acc = Math.max(10, Math.round(coords.accuracy || 50));
    call.mapPos = { lat, lon, acc, moved: false };
    const main = document.getElementById("main"), st = document.getElementById("strip");
    if (main) main.hidden = true; if (st) st.hidden = true;
    renderDock();
    const mapEl = h("div", { class: "map-el", id: "map-el" }), gp = gPlace(call.card);
    const ctr = () => (call.gmap ? { lat: call.gmap.getCenter().lat(), lng: call.gmap.getCenter().lng() } : call.lmap.getCenter());
    const scr = h("section", { class: "map-scr", id: "map-scr", "aria-labelledby": "mp-h" },
      h("div", { class: `mapwrap${isG ? " g" : ""}` },
        mapEl,
        h("span", { class: "pinshadow", "aria-hidden": "true" }),
        mapPin(),
        h("div", { class: "maptop" }, h("span", { class: "chip" }, icon("pin"), h("span", { id: "mp-p" }, t("map_p")))),
        h("button", { class: "fab", id: "mp-me", type: "button", "aria-label": t("map_me"), onclick: () => { if (call && call.gmap) { call.gmap.setCenter({ lat, lng: lon }); call.gmap.setZoom(17); call.mapPos.moved = false; } else if (call && call.lmap) { call.lmap.setView([lat, lon], 17); call.mapPos.moved = false; } } }, icon("locate")),
        isG ? null : h("span", { class: "attr" }, "© OpenStreetMap contributors")),
      h("div", { class: "panel" },
        h("h2", { class: "h2", id: "mp-h" }, t("map_h")),
        gp ? h("span", { class: "chip", id: "mp-pl" }, gp) : null,
        h("button", { class: "btn ok big block", id: "mp-y", type: "button", onclick: async (e) => {
          const b = e.currentTarget; b.disabled = true;
          const c = call && (call.gmap || call.lmap) ? ctr() : { lat, lng: lon }, moved = !!(call && call.mapPos && call.mapPos.moved);
          const lat3 = +c.lat.toFixed(3), lon3 = +c.lng.toFixed(3);
          const pay = { action: "gps", lat3, lon3, lat: +c.lat.toFixed(5), lon: +c.lng.toFixed(5), acc_m: moved ? null : acc, source: moved ? "pin" : "device" };
          await control(pay);
          if (call) { call.gpsDone = true; closeMap(); renderMain(); }
        } }, icon("check"), h("span", {}, t("map_y"))),
        h("button", { class: "btn big block", id: "mp-n", type: "button", onclick: () => { if (call) { call.gpsDone = true; closeMap(); renderMain(); } } }, t("map_n"))));
    if (main && main.parentNode) main.parentNode.insertBefore(scr, main);
    const cs = getComputedStyle(document.body), accent = cs.getPropertyValue("--accent").trim(), surf = cs.getPropertyValue("--surface").trim();
    if (isG) {
      try {
        const center = { lat, lng: lon }, gm = window.google.maps, m = new gm.Map(mapEl, { center, zoom: 17, disableDefaultUI: true, gestureHandling: "greedy", clickableIcons: false, keyboardShortcuts: false });
        new gm.Circle({ center, radius: acc, strokeColor: accent, strokeOpacity: 0.6, strokeWeight: 2, fillColor: accent, fillOpacity: 0.14, clickable: false, map: m });
        m.addListener("dragend", () => { if (call && call.mapPos) call.mapPos.moved = true; });
        m.addListener("idle", () => { if (call && !call.gmapBad) call.gmapOk = true; });
        call.gmap = m; return;
      } catch (_) { return gmapFail(); }
    }
    const Lf = window.L;
    const m = Lf.map(mapEl, { zoomControl: false, attributionControl: false }).setView([lat, lon], 17);
    Lf.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19 }).addTo(m);
    Lf.circle([lat, lon], { radius: acc, color: accent, weight: 2, opacity: 0.6, fillColor: accent, fillOpacity: 0.14, interactive: false }).addTo(m);
    Lf.circleMarker([lat, lon], { radius: 6, color: surf, weight: 2, fillColor: accent, fillOpacity: 1, interactive: false }).addTo(m);
    m.on("dragend", () => { if (call && call.mapPos) call.mapPos.moved = true; });
    call.lmap = m;
  }
  function openGpsSheet() {
    if (!call || document.getElementById("gps-dlg")) return;
    const out = h("p", { class: "hint", "aria-live": "polite", hidden: true }), gp = gPlace(call.card);
    const d = h("dialog", { class: "attach", id: "gps-dlg", "aria-labelledby": "gp-h" },
      h("div", { class: "grab", "aria-hidden": "true" }),
      h("span", { class: "badge n" }, icon("pin")),
      h("h2", { id: "gp-h" }, t("loc_h")),
      gp ? h("span", { class: "chip" }, gp) : null,
      h("p", { class: "hint" }, t("loc_p")),
      h("p", { class: "hint" }, t(useGmap() ? "loc_tiles_g" : "loc_tiles")),
      h("p", { class: "hint" }, t("loc_google")),
      h("div", { class: "stack" },
        h("button", { class: "btn primary big block", type: "button", onclick: (e) => {
          const b = e.currentTarget; b.disabled = true; out.textContent = t("conn"); out.hidden = false;
          navigator.geolocation.getCurrentPosition(
            async (p) => { d.dataset.reopen = "1"; d.close(); try { await openMap(p.coords); } catch (_) { if (call) { call.gpsDone = true; renderMain(); } } },
            () => { b.disabled = false; out.textContent = t("loc_n"); out.hidden = false; },
            { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 });
        } }, icon("locate"), t("loc_y")),
        h("button", { class: "btn big block", type: "button", onclick: () => { call.gpsDone = true; d.close(); } }, t("loc_n"))),
      out);
    d.addEventListener("click", (e) => { if (e.target === d) { call.gpsDone = true; d.close(); } });
    d.addEventListener("close", () => { const r = d.dataset.reopen; d.remove(); if (!r && call && !call.gpsDone) { call.gpsDone = true; renderMain(); } else if (!r && call) renderMain(); });
    document.body.append(d); d.showModal();
  }
  const SLOT_KEY = { Issue: "f_prob", issue: "f_prob", Landmark: "f_place", landmark: "f_place", Duration: "f_since", duration: "f_since" };
  const slotLabel = (x) => (SLOT_KEY[x.key || x.label_en] ? t(SLOT_KEY[x.key || x.label_en]) : tl(x.label_ta, x.label_en));
  const visibleFacts = (c) => (c.facts || []).filter((f) => f.label_en !== "Draft route");
  const draftTitle = () => t("draft");
  const hideWard = (c) => /\b(tnpds|tnpdcl|mtc|tnstc)/i.test([(c.copy && c.copy.portal_id), (c.draft_route && c.draft_route.portal_id), (c.draft_route && c.draft_route.department)].filter(Boolean).join(" "));
  function wardText(c) {
    const p = c.copy && c.copy.place;
    if (p && p.ward_verified === true && p.ward) return [p.ward, p.zone_name].filter(Boolean).join(" · ");
    return L === "ta" && c.ward_unverified_ta ? c.ward_unverified_ta : t("ward_tbc");
  }
  function draftRows(c) {
    const facts = visibleFacts(c), miss = c.missing || [], gp = gPlace(c);
    return h("dl", { class: "rows" },
      facts.map((f) => h("div", {}, h("dt", {}, slotLabel(f)), h("dd", { lang: isTa(f.value) ? "ta" : null }, f.value), gp && SLOT_KEY[f.key || f.label_en] === "f_place" ? h("dd", { class: "hint" }, gp) : null)),
      miss.map((m) => h("div", {}, h("dt", {}, slotLabel(m)), h("dd", { class: "pend" }, t("pend")), gp && SLOT_KEY[m.key || m.label_en] === "f_place" ? h("dd", { class: "hint" }, gp) : null)),
      facts.length && !hideWard(c) ? h("div", {}, h("dt", {}, t("f_ward")), h("dd", { class: "ui" }, wardText(c))) : null);
  }
  function draftStrip(c) {
    const facts = visibleFacts(c), miss = c.missing || [];
    const needPin = call.consented && "geolocation" in navigator && miss.some((m) => m.key === "landmark" || m.key === "location_pin");
    return h("div", { class: "mini" },
      h("button", { class: "mini-btn", type: "button", "aria-haspopup": "dialog", onclick: () => openDraftSheet(c) },
        h("span", { class: "t" }, draftTitle(c)),
        icon("up"),
        h("span", { class: "slots" },
          facts.map((f) => h("span", { class: "slot got" }, icon("check"), slotLabel(f))),
          miss.map((m) => h("span", { class: "slot" }, slotLabel(m))))),
      needPin ? h("button", { class: "slot pin-chip", type: "button", onclick: openGpsSheet }, icon("pin"), t("loc_y")) : null);
  }
  function openDraftSheet(c) {
    const d = h("dialog", { class: "attach", "aria-labelledby": "dr-h" },
      h("div", { class: "grab", "aria-hidden": "true" }),
      h("div", { class: "shead" },
        h("h2", { id: "dr-h" }, draftTitle(c)),
        h("button", { class: "round", type: "button", "aria-label": t("close"), onclick: () => d.close() }, icon("x"))),
      draftRows(c));
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => { d.remove(); const m = document.querySelector(".mini-btn"); if (m) m.focus(); });
    document.body.append(d); d.showModal();
  }
  function confirmWhy(r) {
    if (!r) return t("errSend");
    if (r.stage && r.stage !== "confirming" && r.stage !== "confirm" && r.stage !== "readback") return t("errChanged");
    return t("errConfirm");
  }
  function readbackBlock(c) {
    const need = c.required || 2, got = c.confirmations || 0;
    return h("section", { class: "rb", "aria-labelledby": "cf-h" },
      call.revReset ? h("p", { class: "note warn", role: "status" }, icon("info"), h("span", {}, t("rb_reset"))) : null,
      h("h1", { class: "h1", id: "cf-h" }, t("rb_h")),
      h("div", { class: "twice" },
        h("span", { class: "dots", role: "img", "aria-label": L === "ta" ? `${need}-ல ${got}` : `${got} of ${need}` },
          Array.from({ length: need }, (_, i) => h("span", { class: `dot2${i < got ? " on" : ""}` }, i < got ? icon("check") : String(i + 1)))),
        h("b", { class: "rb-msg" }, t(got === 0 ? "rb_0" : "rb_1"))),
      call.confirmErr ? h("p", { class: "note bad", role: "alert" }, icon("alert"), h("span", {}, call.confirmErr)) : null,
      draftRows(c),
      h("p", { class: "hint" }, t("rb_change")),
      c.can_confirm ? h("div", { class: "rb-act" }, h("button", { class: "btn ok big block", type: "button", onclick: async (e) => {
        const b = e.currentTarget; b.disabled = true;
        const r = await control({ action: "confirm" });
        if (!r || r.ok === false) { if (call) { call.confirmErr = confirmWhy(r); renderMain(); } b.disabled = false; }
        else if (call) call.confirmErr = null;
      } }, icon("check"), t("confirmBtn"))) : null);
  }

  // ---------- sealed screen + Pass 4 copy card ----------
  // card.copy keys confirmed against v2 P4-6 (f4b76ae, primitives/drafts.py): fields[] in portal order with kind/n/of, copy_all, pin, citizen_fields, attach.
  const PORTAL_BODY = { gcc_pgrs: "GCC", cmwssb_gms: "CMWSSB", tnpdcl_minnagam: "TNPDCL", tnpdcl_ccms: "TNPDCL", twad_punal: "PUNAL", cm_helpline_1100: "1100", ccmc_grievance: "Coimbatore", ulb_madurai: "Madurai", ulb_trichy: "Trichy" };
  const portalLabel = (id) => (PORTAL_BODY[id] ? t("portal").replace("{b}", PORTAL_BODY[id]) : t("portal").replace("{b} ", ""));
  function chime() {
    try {
      const ac = new (window.AudioContext || window.webkitAudioContext)();
      [[660, 0], [990, 0.16]].forEach(([f, at]) => {
        const o = ac.createOscillator(), g = ac.createGain();
        o.type = "sine"; o.frequency.value = f; o.connect(g); g.connect(ac.destination);
        g.gain.setValueAtTime(0.0001, ac.currentTime + at);
        g.gain.exponentialRampToValueAtTime(0.18, ac.currentTime + at + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, ac.currentTime + at + 0.38);
        o.start(ac.currentTime + at); o.stop(ac.currentTime + at + 0.4);
      });
    } catch (_) { /* no audio: sealed screen still shows */ }
  }
  const callLabel = (n) => (L === "ta" ? `${n} ${t("callNum")}` : `${t("callNum")} ${n}`);
  const telHref = (n) => `tel:${String(n).replace(/\s+/g, "")}`;
  function copyBtn(value, aria, text) {
    const b = h("button", { class: "copy", type: "button", "aria-label": aria }, icon("copy"), h("span", {}, text));
    const err = h("p", { class: "hint", role: "status", hidden: true });
    b.addEventListener("click", async () => {
      EV.send("copy_tapped");
      try { await navigator.clipboard.writeText(value); b.replaceChildren(icon("check"), h("span", {}, t("copied"))); }
      catch (_) { err.textContent = t("copy_err"); err.hidden = false; }
      setTimeout(() => { b.replaceChildren(icon("copy"), h("span", {}, text)); err.hidden = true; err.textContent = ""; }, 2000);
    });
    return [b, err];
  }
  function copyRow(label, value, o = {}) {
    const { copyable = true, pick = false, mapUrl = null, num = null, sub = null } = o;
    const lang = isTa(value) ? "ta" : null;
    const [b, err] = copyable && !pick ? copyBtn(value, `${t("copy")} ${label}`, t("copy")) : [null, null];
    return h("div", {},
      h("dt", {}, num ? [h("span", { class: "fn mono" }, num), label] : label),
      b ? [h("div", { class: "cp" }, h("dd", { class: lang ? null : "en", lang }, value), b), err]
        : h("dd", { class: "ui", lang }, value),
      pick ? h("dd", { class: "hint pick-hint" }, t("choose")) : null,
      sub ? h("dd", { class: "hint" }, sub) : null,
      mapUrl ? h("a", { class: "btn pin-link", href: mapUrl, target: "_blank", rel: "noopener" }, icon("pin"), t("open_spot")) : null);
  }
  function copyPlace(cp) {
    const p = cp.place;
    if (!p) return null;
    const body = (L === "ta" ? p.local_body_ta || p.local_body_en : p.local_body_en) || "";
    const parts = [body];
    if (p.ward_verified === true && p.ward) parts.push(...[p.zone_name, p.ward].filter(Boolean));
    else parts.push(t("ward_tbc"));
    return { text: parts.filter(Boolean).join(" · "), verified: p.ward_verified === true };
  }
  function copyFieldRows(cp, details, cap) {
    const LBL = { group: "f_group", subtype: "f_subtype", landmark: "f_place", place: "f_ward" };
    const rows = [], ph = call && call.gmapOk && cp.place_hint && cp.place_hint.name_en ? `📍 ${cp.place_hint.name_en} · Google Maps` : null;
    let hasDet = false, hasPin = false;
    for (const f of cp.fields || []) {
      if (!f.value) continue;
      const num = f.n && f.of ? `${f.n} / ${f.of}` : null;
      if (f.kind === "pin") {
        hasPin = true;
        rows.push(copyRow(f.label || t("f_place"), f.value, { copyable: true, mapUrl: cp.pin && cp.pin.map_url, num, sub: ph }));
      } else if (f.kind === "pick") {
        rows.push(copyRow(LBL[f.key] ? t(LBL[f.key]) : f.label, f.value, { copyable: false, pick: true, num }));
      } else if (f.key === "details") {
        hasDet = true;
        const r = copyRow(`${t("f_details")} (${f.value.length}/${cap})`, f.value, { copyable: true, num });
        r.dataset.k = "details"; rows.push(r);
      } else if (f.key === "place") {
        if (hideWard({ copy: cp })) continue;
        const p = copyPlace(cp);
        rows.push(p ? copyRow(t("f_ward"), p.text, { copyable: p.verified, num }) : copyRow(t("f_ward"), f.value, { copyable: false, num }));
      } else rows.push(copyRow(LBL[f.key] ? t(LBL[f.key]) : f.label, f.value, { copyable: true, num }));
    }
    if (!hasDet && details) { const r = copyRow(`${t("f_details")} (${details.length}/${cap})`, details, { copyable: true }); r.dataset.k = "details"; rows.push(r); }
    if (!hasPin && cp.pin) rows.push(copyRow(t("f_place"), `${cp.pin.lat3}, ${cp.pin.lon3}`, { copyable: true, mapUrl: cp.pin.map_url, sub: ph }));
    return rows;
  }
  function sealedScreen(c) {
    const cp = c.copy || null;
    if (!cp) return routeOnlyScreen(c);
    const details = cp.details || "", cap = cp.details_cap || DETAILS_MAX;
    const p0 = (cp.p0_first || []).filter(Boolean);
    const wa = cp.whatsapp && !cp.whatsapp_hidden ? `https://wa.me/${cp.whatsapp}?text=${encodeURIComponent(details)}` : null;
    const waHint = wa && cp.whatsapp_menu_hint ? (L === "ta" && typeof cp.whatsapp_menu_hint === "string" ? cp.whatsapp_menu_hint : t("wa_hint")) : null;
    const osm = cp.landmark_source === "osm" || (c.gcc_draft && c.gcc_draft.landmark_source === "osm");
    const rows = copyFieldRows(cp, details, cap);
    const det = rows.filter((r) => r.dataset.k === "details"), other = rows.filter((r) => r.dataset.k !== "details");
    const [allBtn, allErr] = cp.copy_all ? copyBtn(cp.copy_all, t("copy_all"), t("copy_all")) : [null, null];
    const att = cp.attach, attHave = call.files.length || ((att && att.have && ((att.have.photo || 0) + (att.have.pdf || 0))) || 0);
    const gccLm = cp.portal_id === "gcc_pgrs" && !cp.pin && !(cp.fields || []).some((f) => f.kind === "pin" && f.value) ? ((cp.fields || []).find((f) => (f.key === "landmark" || f.key === "pac-input") && f.value) || (c.facts || []).find((f) => (f.key === "landmark" || f.label_en === "Landmark") && f.value) || {}).value : null;
    return h("section", { class: `sealed${call.justSealed ? " landed" : ""}`, "aria-labelledby": "se-h" },
      p0.length ? h("div", { class: "p0-row", role: "alert" }, p0.map((n) =>
        h("a", { class: "btn p0 big grow", href: telHref(n), onclick: () => EV.send("call_tapped") }, icon("phone"), callLabel(n)))) : null,
      h("div", { class: "stack" },
        h("h1", { class: "h1 se-head", id: "se-h" }, h("span", { class: "badge sm" }, icon("check")), t("ok_h")),
        h("p", { class: "hint" }, t("ok_p"))),
      h("div", { class: "stack" },
        wa ? h("a", { class: "btn ok big block", href: wa, target: "_blank", rel: "noopener", onclick: () => EV.send("whatsapp_tapped") }, icon("chat"), t("wa")) : null,
        waHint ? h("p", { class: "hint" }, waHint) : null,
        cp.portal_url ? h("a", { class: "btn block", href: cp.portal_url, target: "_blank", rel: "noopener", onclick: () => EV.send("portal_tapped") }, icon("globe"), portalLabel(cp.portal_id)) : null,
        (cp.call || []).map((n) => h("a", { class: "btn block", href: telHref(n), onclick: () => EV.send("call_tapped") }, icon("phone"), callLabel(n)))),
      h("div", { class: "ref" }, h("span", { class: "hint" }, t("refn")), h("b", { class: "mono" }, c.case_id || "—")),
      h("div", { class: "row between" }, h("h2", { class: "h2" }, t("for_portal")), allBtn),
      allErr,
      rows.length > 6 && other.length > 4 ? [
        h("dl", { class: "rows" }, other.slice(0, 4)),
        h("details", { class: "fold" },
          h("summary", { class: "btn block" }, icon("chev"), t("more_fields").replace("{n}", other.length - 4)),
          h("dl", { class: "rows" }, other.slice(4))),
        det.length ? h("dl", { class: "rows" }, det) : null,
      ] : h("dl", { class: "rows" }, rows),
      gccLm ? h("p", { class: "note plain", id: "gcc-pin-tip" }, icon("pin"), h("span", {}, t("gcc_pin_hint").replace("{lm}", gccLm))) : null,
      cp.citizen_fields && cp.citizen_fields.length ? h("p", { class: "note plain" }, icon("info"), h("span", {}, t("you_add").replace("{f}", cp.citizen_fields.join(", ")))) : null,
      att && att.max_mb ? h("p", { class: "note plain" }, icon("clip"), h("span", {}, (attHave ? t("att_rem").replace("{n}", attHave) : t("att_opt")).replace("{mb}", att.max_mb))) : null,
      attachBlock(details, att && att.max_mb),
      cp.portal_id === "gcc_pgrs" || cp.no_otp_hint ? h("p", { class: "hint" }, t("otp")) : null,
      cp.keep_ready && L === "ta" ? h("p", { class: "hint", lang: "ta" }, cp.keep_ready) : null,
      osm ? h("p", { class: "hint xs" }, "© OpenStreetMap contributors") : null,
      draftsBtn(),
      h("button", { class: "btn block", type: "button", onclick: newCall }, t("newcall")));
  }
  function routeOnlyScreen(c) {
    const s = c.submission || {}, r = c.draft_route || {};
    const outside = s.helpline === "1100";
    const note = outside ? t("out_p") : (s.helpline ? t("route_p").replace("{n}", s.helpline) : t("ok_p"));
    return h("section", { class: "mid", "aria-labelledby": "out-h" },
      h("span", { class: "badge n" }, icon("pin")),
      h("h1", { class: "h2", id: "out-h" }, t(outside ? "out_h" : "ok_h")),
      h("p", { class: "hint" }, note),
      s.helpline ? h("a", { class: "btn primary big block", href: telHref(s.helpline), onclick: () => EV.send("call_tapped") }, icon("phone"), callLabel(s.helpline)) : null,
      s.portal ? h("a", { class: "btn block", href: s.portal, target: "_blank", rel: "noopener", onclick: () => EV.send("portal_tapped") }, icon("globe"), portalLabel(r.portal_id)) : null,
      attachBlock((c.facts || []).map((f) => f.value).join(" — ")),
      draftsBtn(),
      h("button", { class: "btn block", type: "button", onclick: newCall }, t("newcall")));
  }
  function demoBar() {
    return h("aside", { class: "demo", "aria-label": "Demo controls" }, h("b", {}, `Demo fixture: ${DEMO}`),
      h("button", { class: "btn sm", type: "button", onclick: () => call.room && call.room.net("reconnecting") }, "Drop network 4 s"),
      h("button", { class: "btn sm", type: "button", onclick: () => hooks.net(call.net === "poor" ? "ok" : "poor") }, "Toggle weak signal"));
  }

  window.addEventListener("online", () => { paintBanner(); if (call && !call.ended && call.net === "reconnecting" && call.reconnT) { clearTimeout(call.reconnT); call.reconnT = null; onDrop(); } });
  window.addEventListener("offline", () => paintBanner());
  window.addEventListener("beforeunload", (e) => { if (call && !call.ended && call.card.stage !== "sealed") { EV.send("leave_prompt"); e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("pagehide", () => { if (call && !call.ended && call.lk) { call.userEnd = call.ended = true; clearTimeout(call.reconnT); try { call.lk.disconnect(); } catch (_) {} } });
  const savedDraft = loadSealed();
  if (savedDraft) restoreSealed(savedDraft); else welcome();
  EV.send("page_loaded");
})();
