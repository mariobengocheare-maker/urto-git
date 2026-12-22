// Hosted-mode-only extras: PWA install support + Web Push notifications for
// the morning follow-up count. Loaded only when templates/index.html renders
// with hosted=true (see hosted_app.py) — the desktop app never loads this.
(function () {
  function isStandalone() {
    return window.navigator.standalone === true ||
      window.matchMedia("(display-mode: standalone)").matches;
  }

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const rawData = atob(base64);
    const arr = new Uint8Array(rawData.length);
    for (let i = 0; i < rawData.length; i++) arr[i] = rawData.charCodeAt(i);
    return arr;
  }

  async function getSubscription() {
    const reg = await navigator.serviceWorker.ready;
    return reg.pushManager.getSubscription();
  }

  async function subscribe() {
    const reg = await navigator.serviceWorker.ready;
    const res = await fetch("/api/push/vapid_public_key");
    const { public_key } = await res.json();
    const sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(public_key),
    });
    await fetch("/api/push/subscribe", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub.toJSON()),
    });
  }

  async function unsubscribe() {
    const sub = await getSubscription();
    if (!sub) return;
    await fetch("/api/push/unsubscribe", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: sub.endpoint }),
    });
    await sub.unsubscribe();
  }

  // Inserted before .app-body (the sidebar+main flex row), NOT before
  // <main> itself -- main now lives INSIDE that flex row alongside the
  // sidebar nav (desktop sidebar layout), so a bar inserted right before
  // main would land as a third flex sibling squeezed between the sidebar
  // and the content instead of spanning the full page width above both.
  function _barAnchor() {
    return document.querySelector(".app-body") || document.querySelector("main");
  }

  async function maybeShowImportPrompt() {
    try {
      const res = await fetch("/api/crm/clients");
      const clients = res.ok ? await res.json() : [];
      if (clients.length > 0) return; // already has real data -- one-time prompt only makes sense on an empty DB
    } catch (e) {
      return;
    }
    const bar = document.createElement("div");
    bar.style.cssText = "display:flex; align-items:center; justify-content:center; gap:10px; flex-wrap:wrap; padding:10px 16px; font-size:.85rem; background:rgba(201,162,39,.12); border-bottom:1px solid rgba(201,162,39,.3)";
    bar.innerHTML = '<span>No clients here yet — bring over your real data from a backup?</span>' +
      '<button class="ghost small" id="urtoImportDataBtn">Import from URTO_Full_Data_Export.json</button>' +
      '<input type="file" id="urtoImportDataInput" accept=".json" style="display:none">' +
      '<span id="urtoImportDataMsg"></span>';
    const anchor = _barAnchor();
    anchor.parentNode.insertBefore(bar, anchor);

    const fileInput = document.getElementById("urtoImportDataInput");
    const msg = document.getElementById("urtoImportDataMsg");
    document.getElementById("urtoImportDataBtn").addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", async () => {
      if (!fileInput.files.length) return;
      msg.textContent = "Importing…";
      const form = new FormData();
      form.append("file", fileInput.files[0]);
      try {
        const res = await fetch("/api/admin/import_backup_json", { method: "POST", body: form });
        const data = await res.json();
        if (!res.ok || data.error) {
          msg.textContent = "⚠ " + (data.error || "Import failed.");
          return;
        }
        const total = Object.values(data.counts || {}).reduce((a, b) => a + b, 0);
        msg.textContent = `✅ Imported ${total} rows. Reloading…`;
        setTimeout(() => window.location.reload(), 1200);
      } catch (err) {
        msg.textContent = "⚠ Couldn't reach the server.";
      }
    });
  }

  // Morning voice briefing (see build order #75). iOS can't autoplay
  // custom audio from a background push notification, so this is the
  // realistic version: the notification arrives as normal text, and the
  // instant Mario taps it and the app opens, it speaks the full briefing
  // out loud -- ?briefing=1 (set by the push's own click-through URL, see
  // hosted_app.py's send_morning_digest) is the signal that this open came
  // from that notification specifically, not just any normal app launch.
  function pickBestVoice(voices) {
    if (!voices.length) return null;
    const enUS = voices.filter((v) => v.lang === "en-US");
    // iOS exposes real "Enhanced"/"Premium" quality voices once Mario
    // downloads one for free in Settings -> Accessibility -> Spoken
    // Content -> Voices -- use one automatically if it's there.
    const enhanced = enUS.find((v) => /enhanced|premium/i.test(v.name));
    if (enhanced) return enhanced;
    const defaultUS = enUS.find((v) => v.default) || enUS[0];
    if (defaultUS) return defaultUS;
    const anyEn = voices.find((v) => v.lang && v.lang.startsWith("en"));
    return anyEn || voices[0];
  }

  function getVoicesAsync() {
    return new Promise((resolve) => {
      const voices = speechSynthesis.getVoices();
      if (voices.length) { resolve(voices); return; }
      speechSynthesis.onvoiceschanged = () => resolve(speechSynthesis.getVoices());
      setTimeout(() => resolve(speechSynthesis.getVoices()), 1000);
    });
  }

  async function maybeSpeakMorningBriefing() {
    const params = new URLSearchParams(window.location.search);
    if (params.get("briefing") !== "1") return;
    const url = new URL(window.location.href);
    url.searchParams.delete("briefing");
    window.history.replaceState({}, "", url);

    if (!("speechSynthesis" in window)) return;
    try {
      const res = await fetch("/api/notifications/briefing_text");
      const data = await res.json();
      if (!data.text) return;
      const voices = await getVoicesAsync();
      const utter = new SpeechSynthesisUtterance(data.text);
      const voice = pickBestVoice(voices);
      if (voice) utter.voice = voice;
      utter.rate = 0.98;
      speechSynthesis.speak(utter);
    } catch (e) {
      // A failed briefing fetch/speak should never block the app loading.
    }
  }

  function isIOS() {
    const ua = navigator.userAgent || "";
    return /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  }

  function pushSupported() {
    return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  }

  // Notification controls live behind a bell in the top bar (build order
  // #260). They used to be a banner across the top of every page, which on a
  // computer only ever said "tap Share → Add to Home Screen" (an iPhone-only
  // step). The panel shows what applies to the device it's opened on.
  const BELL_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.6 2H4.4z"/><path d="M10 20.5a2.2 2.2 0 0 0 4 0"/></svg>';

  function buildBell() {
    const brand = document.querySelector(".topbar .brand");
    if (!brand || document.getElementById("urtoBellBtn")) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.id = "urtoBellBtn";
    btn.className = "urto-bell";
    btn.title = "Notifications";
    btn.setAttribute("aria-label", "Notifications");
    btn.setAttribute("aria-haspopup", "dialog");
    btn.setAttribute("aria-expanded", "false");
    btn.innerHTML = BELL_SVG + '<i class="urto-bell-dot"></i>';
    const theme = document.getElementById("themeToggleBtn");
    if (theme && theme.parentNode === brand) brand.insertBefore(btn, theme);
    else brand.appendChild(btn);

    const panel = document.createElement("div");
    panel.id = "urtoNotifyPanel";
    panel.className = "urto-notify";
    panel.hidden = true;
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Notifications");
    document.body.appendChild(panel);

    const canPush = pushSupported() && (isStandalone() || !isIOS());
    const iosInstallStep = isIOS() && !isStandalone();

    let top = "";
    if (canPush) {
      top =
        '<button type="button" class="un-main" id="unToggle">…</button>' +
        '<p class="un-note" id="unToggleNote"></p>';
    } else if (iosInstallStep) {
      top =
        '<p class="un-note">To get alerts on this iPhone, add URTO to your Home Screen: tap <b>Share</b>, then <b>Add to Home Screen</b>, then open URTO from that icon.</p>';
    } else {
      top = '<p class="un-note">This browser can\'t show notifications.</p>';
    }

    panel.innerHTML =
      '<div class="un-head"><b>Notifications</b><span>Morning follow-ups, meeting reminders and call-goal alerts.</span></div>' +
      top +
      '<div class="un-row"><button type="button" class="ghost small" id="unTest">Send test</button><span class="un-msg" id="unTestMsg"></span></div>' +
      '<div class="un-sep"></div>' +
      '<label class="un-label" for="unTime">Morning alert time (Miami)</label>' +
      '<div class="un-row"><input type="time" id="unTime"><button type="button" class="ghost small" id="unTimeSave">Save</button><span class="un-msg" id="unTimeMsg"></span></div>' +
      '<details class="un-more" id="unAlarm"><summary>⏰ iPhone talking-alarm link</summary>' +
      '<p class="un-note">Paste this into an iPhone Shortcuts "Get Contents of URL" step, then "Speak Text", on a Time of Day automation.</p>' +
      '<input type="text" id="unAlarmUrl" readonly>' +
      '<div class="un-row"><button type="button" class="ghost small" id="unAlarmCopy">Copy</button>' +
      '<button type="button" class="ghost small" id="unAlarmRegen">New link</button><span class="un-msg" id="unAlarmMsg"></span></div>' +
      '</details>';

    const $ = (id) => panel.querySelector("#" + id);

    // Under the bell, kept fully on screen (on a phone the bell sits close
    // to the middle, so right-aligning to it would push the panel off the left).
    function place() {
      const r = btn.getBoundingClientRect();
      const w = panel.offsetWidth || 360;
      const right = Math.min(window.innerWidth - r.right, window.innerWidth - w - 10);
      panel.style.top = Math.round(r.bottom + 10) + "px";
      panel.style.right = Math.max(10, Math.round(right)) + "px";
    }
    function close() {
      panel.hidden = true;
      btn.classList.remove("open");
      btn.setAttribute("aria-expanded", "false");
    }
    async function open() {
      panel.hidden = false;
      place();
      btn.classList.add("open");
      btn.setAttribute("aria-expanded", "true");
      try {
        const res = await fetch("/api/notifications/settings");
        const data = await res.json();
        $("unTime").value = data.time || "07:00";
      } catch (e) {
        if (!$("unTime").value) $("unTime").value = "07:00";
      }
      refreshToggle();
    }
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (panel.hidden) open(); else close();
    });
    document.addEventListener("click", (e) => {
      if (!panel.hidden && !panel.contains(e.target) && e.target !== btn) close();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !panel.hidden) { close(); btn.focus(); }
    });
    window.addEventListener("resize", () => { if (!panel.hidden) place(); });

    async function refreshToggle() {
      let sub = null;
      if (canPush) {
        // navigator.serviceWorker.ready never settles if the worker failed to
        // register, so don't let the panel wait on it forever.
        try {
          sub = await Promise.race([getSubscription(), new Promise((r) => setTimeout(() => r(null), 4000))]);
        } catch (e) { sub = null; }
      }
      btn.classList.toggle("on", !!sub);
      const t = $("unToggle");
      if (!t) return;
      t.textContent = sub ? "🔔 On for this device — turn off" : "🔕 Turn on for this device";
      t.classList.toggle("on", !!sub);
      $("unToggleNote").textContent = sub
        ? "Alerts arrive on this device. Your other devices keep their own setting."
        : (isIOS() ? "Turn this on to get URTO's alerts on this iPhone."
                   : "Your phone already gets the alerts if it's on there. Turn this on only if you also want them on this computer.");
    }

    const toggle = $("unToggle");
    if (toggle) {
      toggle.addEventListener("click", async () => {
        toggle.disabled = true;
        try {
          const sub = await getSubscription();
          if (sub) {
            await unsubscribe();
          } else if (Notification.permission === "denied") {
            alert(isIOS()
              ? "Notifications are blocked for URTO. Turn them on in iPhone Settings → Notifications → URTO."
              : "Notifications are blocked for this site. Click the icon at the left of the address bar, set Notifications to Allow, then try again.");
          } else {
            const perm = await Notification.requestPermission();
            if (perm === "granted") await subscribe();
          }
        } catch (err) {
          alert("Couldn't change notifications: " + err.message);
        }
        toggle.disabled = false;
        refreshToggle();
      });
    }

    // A self-serve check that push delivery works at all, apart from any
    // scheduling (morning digest, 1hr/15min reminders).
    $("unTest").addEventListener("click", async () => {
      const b = $("unTest"), msg = $("unTestMsg");
      b.disabled = true;
      msg.textContent = "Sending…";
      try {
        const res = await fetch("/api/push/test", { method: "POST" });
        const data = await res.json();
        if (data.error) msg.textContent = "⚠ " + data.error;
        else if (data.sent_to > 0) msg.textContent = `✅ Sent to ${data.sent_to} device${data.sent_to === 1 ? "" : "s"}.`;
        else msg.textContent = "⚠ No device has notifications turned on yet.";
      } catch (e) {
        msg.textContent = "⚠ Couldn't reach URTO Cloud.";
      }
      b.disabled = false;
    });

    // Saved on the server, so it applies to every device at once.
    $("unTimeSave").addEventListener("click", async () => {
      const v = $("unTime").value, msg = $("unTimeMsg");
      if (!v) return;
      msg.textContent = "Saving…";
      try {
        const res = await fetch("/api/notifications/settings", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ time: v }),
        });
        const data = await res.json();
        // formatTime12() lives in the page's main script: never show 24-hour time.
        msg.textContent = res.ok ? `✅ Alerts at ${formatTime12(data.time)}` : "⚠ " + (data.error || "Couldn't save.");
      } catch (e) {
        msg.textContent = "⚠ Couldn't reach URTO Cloud.";
      }
    });

    // The spoken alarm (build order #76): an iOS Shortcuts automation fetches
    // this link and speaks the result, no tap needed.
    function alarmUrl(token) {
      return `${window.location.origin}/api/notifications/briefing_public?token=${token}`;
    }
    $("unAlarm").addEventListener("toggle", async () => {
      if (!$("unAlarm").open || $("unAlarmUrl").value) return;
      try {
        const res = await fetch("/api/notifications/briefing_token");
        const data = await res.json();
        $("unAlarmUrl").value = alarmUrl(data.token);
      } catch (e) {
        $("unAlarmMsg").textContent = "⚠ Couldn't reach URTO Cloud.";
      }
    });
    $("unAlarmCopy").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("unAlarmUrl").value);
        $("unAlarmMsg").textContent = "✅ Copied.";
      } catch (e) {
        $("unAlarmUrl").select();
        $("unAlarmMsg").textContent = "Select it and copy.";
      }
    });
    $("unAlarmRegen").addEventListener("click", async () => {
      if (!confirm("This turns off the current alarm link — a Shortcut still using it stops working until you paste in the new one. Continue?")) return;
      $("unAlarmMsg").textContent = "Making a new link…";
      try {
        const res = await fetch("/api/notifications/briefing_token/regenerate", { method: "POST" });
        const data = await res.json();
        $("unAlarmUrl").value = alarmUrl(data.token);
        $("unAlarmMsg").textContent = "✅ New link — update your Shortcut with it.";
      } catch (e) {
        $("unAlarmMsg").textContent = "⚠ Couldn't reach URTO Cloud.";
      }
    });

    refreshToggle();
  }

  async function setup() {
    maybeSpeakMorningBriefing();
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
    maybeShowImportPrompt();
    buildBell();
  }

  window.addEventListener("DOMContentLoaded", setup);
})();
