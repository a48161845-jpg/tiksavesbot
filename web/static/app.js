/* TikSaves panel — прогрессивное улучшение. Без внешних библиотек, без inline-скриптов (CSP script-src 'self'). */
(function () {
  "use strict";
  var doc = document, root = doc.documentElement;
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var nf = new Intl.NumberFormat("ru-RU");
  function $(s, c) { return (c || doc).querySelector(s); }
  function $$(s, c) { return Array.prototype.slice.call((c || doc).querySelectorAll(s)); }
  function on(el, ev, fn, o) { if (el) el.addEventListener(ev, fn, o || false); }
  function el(tag, cls, text) { var e = doc.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function csrf() { var m = $('meta[name="csrf"]'); return m ? m.content : ""; }

  /* ---------- тема ---------- */
  function setTheme(t) {
    root.dataset.theme = t;
    try { localStorage.setItem("ts-theme", t); } catch (e) {}
  }
  on($("#theme-toggle"), "click", function () { setTheme(root.dataset.theme === "light" ? "dark" : "light"); });

  /* ---------- боковое меню на телефоне ---------- */
  on($("#menu-btn"), "click", function () { doc.body.classList.toggle("nav-open"); });
  on($(".scrim"), "click", function () { doc.body.classList.remove("nav-open"); });

  /* ---------- тосты ---------- */
  var toastBox = $(".toasts");
  function toast(text, kind, ms) {
    if (!toastBox) { toastBox = el("div", "toasts"); toastBox.setAttribute("aria-live", "polite"); doc.body.appendChild(toastBox); }
    var t = el("div", "toast " + (kind || "ok"));
    t.appendChild(el("span", null, kind === "err" ? "⚠️" : kind === "info" ? "ℹ️" : "✅"));
    t.appendChild(el("span", null, text));
    toastBox.appendChild(t);
    var kill = function () { t.classList.add("out"); setTimeout(function () { t.remove(); }, 260); };
    setTimeout(kill, ms || 4200);
    on(t, "click", kill);
  }
  window.tsToast = toast;
  // серверный flash -> тост, адрес очищаем от ?msg=
  var flash = $("[data-flash]");
  if (flash) {
    var kind = flash.getAttribute("data-flash");
    toast(flash.textContent.trim(), kind === "err" ? "err" : kind === "info" ? "info" : "ok", kind === "err" ? 6500 : 4200);
    flash.remove();
    try {
      var u = new URL(location.href);
      if (u.searchParams.has("msg")) { u.searchParams.delete("msg"); u.searchParams.delete("kind"); history.replaceState(null, "", u.pathname + (u.search || "") + u.hash); }
    } catch (e) {}
  }

  /* ---------- подсказки на графиках ---------- */
  var tip = el("div", "tip"); tip.setAttribute("role", "tooltip"); doc.body.appendChild(tip);
  function showTip(t, x, y) {
    var parts = (t.getAttribute("data-tip") || "").split("|");
    tip.textContent = "";
    var head = el("b", null, parts[0] || ""); tip.appendChild(head);
    for (var i = 1; i < parts.length; i++) tip.appendChild(el("span", null, parts[i]));
    tip.classList.add("on");
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var nx = Math.min(x + 14, window.innerWidth - w - 10), ny = y - h - 14;
    if (ny < 8) ny = y + 18;
    tip.style.left = Math.max(8, nx) + "px"; tip.style.top = ny + "px";
  }
  function hideTip() { tip.classList.remove("on"); }
  on(doc, "pointermove", function (e) {
    var t = e.target.closest && e.target.closest("[data-tip]");
    if (t) showTip(t, e.clientX, e.clientY); else hideTip();
  });
  on(doc, "pointerleave", hideTip);
  on(window, "scroll", hideTip, { passive: true });

  /* ---------- счётчики ---------- */
  function animateCounts(scope) {
    $$("[data-count]", scope).forEach(function (n) {
      var target = parseFloat(n.getAttribute("data-count"));
      if (!isFinite(target) || reduce || target < 2) { n.textContent = nf.format(target || 0); return; }
      var t0 = performance.now(), dur = 900;
      (function step(t) {
        var p = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - p, 3);
        n.textContent = nf.format(Math.round(target * e));
        if (p < 1) requestAnimationFrame(step);
      })(t0);
    });
  }

  /* ---------- «5 мин назад» ---------- */
  function rel(ts) {
    var s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (s < 45) return "только что";
    if (s < 3600) return Math.round(s / 60) + " мин назад";
    if (s < 86400) return Math.round(s / 3600) + " ч назад";
    if (s < 86400 * 30) return Math.round(s / 86400) + " дн назад";
    return "";
  }
  function relTimes(scope) {
    $$("time[data-ts]", scope).forEach(function (t) {
      var r = rel(+t.getAttribute("data-ts"));
      if (r) { if (!t.dataset.abs) t.dataset.abs = t.textContent; t.title = t.dataset.abs; t.textContent = r; }
    });
  }
  setInterval(function () { relTimes(); }, 30000);

  /* ---------- сортировка и фильтр таблиц ---------- */
  function cellValue(td) {
    var v = td.getAttribute("data-v");
    if (v == null) v = td.textContent.trim();
    var n = parseFloat(String(v).replace(/\s/g, "").replace(",", "."));
    return isNaN(n) || /[^\d\s.,%\-+]/.test(String(v).trim()) ? String(v).toLowerCase() : n;
  }
  function bindSort(scope) {
    $$("th[data-sort]", scope).forEach(function (th) {
      if (th.dataset.bound) return; th.dataset.bound = "1";
      on(th, "click", function () {
        var table = th.closest("table"), idx = Array.prototype.indexOf.call(th.parentNode.children, th);
        var dir = th.classList.contains("asc") ? "desc" : "asc";
        $$("th", table).forEach(function (x) { x.classList.remove("asc", "desc"); });
        th.classList.add(dir);
        var body = table.tBodies[0], rows = Array.prototype.slice.call(body.rows);
        rows.sort(function (a, b) {
          var x = cellValue(a.cells[idx]), y = cellValue(b.cells[idx]);
          var r = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), "ru");
          return dir === "asc" ? r : -r;
        });
        rows.forEach(function (r) { body.appendChild(r); });
      });
    });
  }
  function bindFilter(scope) {
    $$("input[data-filter]", scope).forEach(function (inp) {
      if (inp.dataset.bound) return; inp.dataset.bound = "1";
      on(inp, "input", function () {
        var q = inp.value.trim().toLowerCase(), target = $(inp.getAttribute("data-filter"));
        if (!target) return;
        var items = $$("[data-search]", target), shown = 0;
        items.forEach(function (it) {
          var hit = !q || it.getAttribute("data-search").toLowerCase().indexOf(q) !== -1;
          it.classList.toggle("hidden", !hit); if (hit) shown++;
        });
        var cnt = $(inp.getAttribute("data-filter-count")); if (cnt) cnt.textContent = shown;
      });
    });
    $$("[data-chip-filter]", scope).forEach(function (chip) {
      if (chip.dataset.bound) return; chip.dataset.bound = "1";
      on(chip, "click", function (e) {
        var sel = chip.getAttribute("data-chip-filter"), val = chip.getAttribute("data-value");
        var target = $(sel); if (!target) return;
        e.preventDefault();
        $$("[data-chip-filter='" + sel + "']").forEach(function (c) { c.classList.toggle("active", c === chip); });
        $$("[data-kind]", target).forEach(function (it) {
          it.classList.toggle("hidden", !!val && it.getAttribute("data-kind") !== val);
        });
      });
    });
  }

  /* ---------- копирование ---------- */
  function bindCopy(scope) {
    $$("[data-copy]", scope).forEach(function (b) {
      if (b.dataset.bound) return; b.dataset.bound = "1";
      on(b, "click", function (e) {
        e.preventDefault(); e.stopPropagation();
        var text = b.getAttribute("data-copy");
        var done = function () { toast("Скопировано", "ok", 1600); };
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, function () { fallback(text); done(); });
        else { fallback(text); done(); }
      });
    });
  }
  function fallback(text) {
    var ta = el("textarea"); ta.value = text; ta.setAttribute("readonly", ""); ta.className = "vh"; doc.body.appendChild(ta);
    ta.select(); try { doc.execCommand("copy"); } catch (e) {} ta.remove();
  }

  /* ---------- подтверждение опасных действий ---------- */
  var confirmDlg = null;
  function confirmDialog(text, okLabel) {
    return new Promise(function (resolve) {
      if (!confirmDlg || !confirmDlg.showModal) { resolve(window.confirm(text)); return; }
      confirmDlg.querySelector("[data-text]").textContent = text;
      confirmDlg.querySelector("[data-ok]").textContent = okLabel || "Подтвердить";
      confirmDlg.returnValue = "";
      confirmDlg.showModal();
      confirmDlg.addEventListener("close", function h() { confirmDlg.removeEventListener("close", h); resolve(confirmDlg.returnValue === "ok"); });
    });
  }
  confirmDlg = $("#confirm-dialog");
  on(doc, "submit", function (e) {
    var f = e.target;
    if (!(f instanceof HTMLFormElement)) return;
    var msg = f.getAttribute("data-confirm");
    if (msg && !f.dataset.confirmed && !(e.submitter && e.submitter.hasAttribute("data-no-confirm"))) {
      e.preventDefault();
      var submitter = e.submitter || null;   // кнопка с name/value (action=ban и т.п.) — без неё сервер не знает, что делать
      confirmDialog(msg, f.getAttribute("data-confirm-ok")).then(function (ok) {
        if (!ok) return;
        f.dataset.confirmed = "1";
        if (f.requestSubmit) { try { f.requestSubmit(submitter || undefined); } catch (err) { f.requestSubmit(); } }
        else {
          if (submitter && submitter.name) { var h = doc.createElement("input"); h.type = "hidden"; h.name = submitter.name; h.value = submitter.value; f.appendChild(h); }
          f.submit();
        }
      });
      return;
    }
    // защита от двойной отправки
    if ((f.method || "").toLowerCase() === "post") {
      $$("button[type=submit],input[type=submit]", f).forEach(function (b) { b.classList.add("busy"); });
      setTimeout(function () { $$(".busy", f).forEach(function (b) { b.classList.remove("busy"); }); }, 6000);
    }
  }, true);

  /* ---------- показать / скрыть пароль, caps lock ---------- */
  $$("[data-toggle-password]").forEach(function (b) {
    on(b, "click", function () {
      var inp = $(b.getAttribute("data-toggle-password")); if (!inp) return;
      inp.type = inp.type === "password" ? "text" : "password";
      b.setAttribute("aria-pressed", inp.type === "text");
    });
  });
  $$("input[type=password]").forEach(function (inp) {
    var warn = $(".caps");
    on(inp, "keyup", function (e) { if (warn && e.getModifierState) warn.classList.toggle("on", e.getModifierState("CapsLock")); });
  });

  /* ---------- счётчик символов ---------- */
  $$("[data-counter-for]").forEach(function (c) {
    var inp = $(c.getAttribute("data-counter-for")); if (!inp) return;
    var max = +inp.getAttribute("maxlength") || 0;
    var upd = function () { c.textContent = nf.format(inp.value.length) + (max ? " / " + nf.format(max) : ""); c.classList.toggle("warn", max && inp.value.length > max * 0.9); };
    on(inp, "input", upd); upd();
  });

  /* ---------- плавная смена вкладок (подмена фрагмента без перезагрузки) ---------- */
  function swapInto(target, url, push) {
    target.classList.add("loading");
    var u = new URL(url, location.href); u.searchParams.set("fragment", "1");
    return fetch(u.toString(), { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { if (r.redirected && r.url.indexOf("/admin/login") !== -1) { location.href = "/admin/login"; throw 0; } return r.text(); })
      .then(function (html) {
        target.innerHTML = html;
        target.classList.remove("loading");
        if (push) { var clean = new URL(url, location.href); clean.searchParams.delete("fragment"); history.pushState({ swap: target.id }, "", clean.pathname + clean.search); }
        hydrate(target);
      })
      .catch(function (e) { target.classList.remove("loading"); if (e !== 0) location.href = url; });
  }
  on(doc, "click", function (e) {
    var a = e.target.closest && e.target.closest("a[data-swap]");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
    var target = $(a.getAttribute("data-swap")); if (!target) return;
    e.preventDefault();
    swapInto(target, a.href, true);
  });
  on(window, "popstate", function () { if (history.state && history.state.swap) location.reload(); });

  /* ---------- живое обновление ---------- */
  var liveTimers = [];
  function initLive() {
    liveTimers.forEach(clearInterval); liveTimers = [];
    var pill = $("#live-pill"), pulse = pill && $(".pulse", pill);
    var boxes = $$("[data-live]");
    if (!boxes.length) { if (pill) pill.classList.add("hidden"); return; }
    var paused = sessionStorage.getItem("ts-live-off") === "1";
    var apply = function () { if (pulse) pulse.classList.toggle("off", paused); if (pill) { pill.setAttribute("aria-pressed", String(!paused)); var tx = $(".txt", pill); if (tx) tx.textContent = paused ? "Пауза" : "Онлайн"; } };
    apply();
    on(pill, "click", function () { paused = !paused; sessionStorage.setItem("ts-live-off", paused ? "1" : "0"); apply(); if (!paused) boxes.forEach(refresh); });
    function refresh(box) {
      if (paused || doc.hidden || box.dataset.busy) return;
      box.dataset.busy = "1";
      var con = $("[data-autoscroll]", box), keep = con ? { top: con.scrollTop, bottom: con.scrollHeight - con.scrollTop - con.clientHeight < 40 } : null;
      var u = new URL(box.getAttribute("data-live") || location.href, location.href);
      u.searchParams.set("fragment", "1");
      fetch(u.toString(), { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
        .then(function (r) { if (r.url.indexOf("/admin/login") !== -1) { location.href = "/admin/login"; throw 0; } return r.text(); })
        .then(function (html) { if (html !== box.dataset.last) { box.dataset.last = html; box.classList.add("refreshed"); box.innerHTML = html; hydrate(box, true);
          var c2 = $("[data-autoscroll]", box); if (c2 && keep) c2.scrollTop = keep.bottom ? c2.scrollHeight : keep.top; } })
        .catch(function () {})
        .then(function () { delete box.dataset.busy; });
    }
    boxes.forEach(function (box) {
      var sec = Math.max(5, +box.getAttribute("data-interval") || 15);
      liveTimers.push(setInterval(function () { refresh(box); }, sec * 1000));
    });
  }

  /* ---------- палитра команд (Ctrl/⌘+K) ---------- */
  var pal = $("#palette"), palList = pal && $("ul", pal), palInput = pal && $("input", pal), palItems = [], palSel = 0;
  function buildPalette() {
    palItems = $$(".sidebar .nav a").map(function (a) { return { label: a.textContent.trim().replace(/\s+/g, " "), href: a.getAttribute("href"), hint: "Перейти" }; });
    palItems.push({ label: "Сменить тему", act: function () { setTheme(root.dataset.theme === "light" ? "dark" : "light"); }, hint: "Действие" });
    $$("[data-palette]").forEach(function (a) { palItems.push({ label: a.getAttribute("data-palette"), href: a.getAttribute("href"), hint: "Быстрая ссылка" }); });
  }
  function renderPalette() {
    var q = palInput.value.trim().toLowerCase(), list = palItems.filter(function (i) { return !q || i.label.toLowerCase().indexOf(q) !== -1; });
    var asId = /^\d{4,}$/.test(q);
    if (asId) list.unshift({ label: "Открыть пользователя " + q, href: "/admin/users/" + q, hint: "ID" });
    if (q && !asId) list.push({ label: "Искать «" + palInput.value.trim() + "» в логах", href: "/admin/logs?q=" + encodeURIComponent(palInput.value.trim()), hint: "Поиск" });
    palList.textContent = ""; palSel = 0;
    list.forEach(function (it, i) {
      var li = el("li", i === 0 ? "sel" : ""), node;
      if (it.href) { node = el("a"); node.href = it.href; } else { node = el("button"); node.type = "button"; on(node, "click", function () { pal.close(); it.act(); }); }
      node.appendChild(el("span", null, it.label)); var h = el("span", "dim small", it.hint); h.style.marginLeft = "auto"; node.appendChild(h);
      li.appendChild(node); palList.appendChild(li);
    });
  }
  function openPalette() { if (!pal || !pal.showModal) return; buildPalette(); palInput.value = ""; renderPalette(); pal.showModal(); palInput.focus(); }
  on($("#palette-open"), "click", openPalette);
  if (pal) {
    on(palInput, "input", renderPalette);
    on(pal, "click", function (e) { if (e.target === pal) pal.close(); });
    on(palInput, "keydown", function (e) {
      var lis = $$("li", palList); if (!lis.length) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault(); lis[palSel].classList.remove("sel");
        palSel = (palSel + (e.key === "ArrowDown" ? 1 : -1) + lis.length) % lis.length;
        lis[palSel].classList.add("sel"); lis[palSel].scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter") { e.preventDefault(); var n = $("a,button", lis[palSel]); if (n) n.click(); }
    });
  }
  var gPending = 0;
  on(doc, "keydown", function (e) {
    var tag = (e.target.tagName || "").toLowerCase(), typing = tag === "input" || tag === "textarea" || tag === "select" || e.target.isContentEditable;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); return; }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "/") { var s = $("input[data-hotkey-search]"); if (s) { e.preventDefault(); s.focus(); } else { e.preventDefault(); openPalette(); } return; }
    if (e.key === "g") { gPending = Date.now(); return; }
    if (Date.now() - gPending < 900) {
      var map = { d: "/admin", u: "/admin/users", e: "/admin/errors", l: "/admin/logs", s: "/admin/stats", b: "/admin/bans", p: "/admin/premium" };
      if (map[e.key]) { location.href = map[e.key]; }
      gPending = 0;
    }
  });

  /* ---------- появление при прокрутке ---------- */
  var io = ("IntersectionObserver" in window) ? new IntersectionObserver(function (es) {
    es.forEach(function (x) { if (x.isIntersecting) { x.target.classList.add("in"); io.unobserve(x.target); } });
  }, { threshold: .12 }) : null;
  function reveal(scope) { $$(".reveal", scope).forEach(function (n) { if (io) io.observe(n); else n.classList.add("in"); }); }

  /* ---------- зоны загрузки фото: перетаскивание на страницу, клик, Ctrl+V ---------- */
  var dzOverlay = null;
  function firstZone() { return $("[data-dropzone]"); }
  function setZoneFile(zone, file) {
    var inp = $("input[type=file]", zone);
    if (!inp || !/^image\/(jpeg|png|webp)$/.test(file.type)) { toast("Нужна картинка JPG, PNG или WEBP", "err"); return; }
    try { var dt = new DataTransfer(); dt.items.add(file); inp.files = dt.files; } catch (e) { toast("Браузер не дал прикрепить файл — выбери его кнопкой", "err"); return; }
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function bindDropzones(scope) {
    $$("[data-dropzone]", scope).forEach(function (z) {
      if (z.dataset.bound) return; z.dataset.bound = "1";
      var inp = $("input[type=file]", z), empty = $(".dz-empty", z), prev = $(".dz-preview", z), img = $("img", prev);
      var show = function () {
        var f = inp.files && inp.files[0];
        if (f && f.size > 10 * 1024 * 1024) { toast("Картинка больше 10 МБ", "err"); inp.value = ""; f = null; }
        if (!f) { prev.classList.add("hidden"); empty.classList.remove("hidden"); return; }
        var rd = new FileReader();
        rd.onload = function () {
          img.src = String(rd.result); $(".dz-name", prev).textContent = f.name;
          $(".dz-size", prev).textContent = (f.size / 1048576).toFixed(2) + " МБ";
          prev.classList.remove("hidden"); empty.classList.add("hidden");
        };
        rd.readAsDataURL(f);
      };
      on(inp, "change", show);
      on($("[data-dz-clear]", z), "click", function (e) { e.preventDefault(); inp.value = ""; inp.dispatchEvent(new Event("change", { bubbles: true })); });
      on(z, "dragenter", function () { z.classList.add("over"); }); on(z, "dragleave", function () { z.classList.remove("over"); });
      on(z, "drop", function () { z.classList.remove("over"); });
    });
  }
  var dragDepth = 0;
  function hasFiles(e) { return e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], "Files") !== -1; }
  on(doc, "dragenter", function (e) {
    if (!firstZone() || !hasFiles(e)) return;
    dragDepth++;
    if (!dzOverlay) { dzOverlay = el("div", "dz-overlay"); dzOverlay.appendChild(el("div", null, "🖼 Отпусти фото — оно прикрепится к сообщению")); doc.body.appendChild(dzOverlay); }
    dzOverlay.classList.add("on");
  });
  on(doc, "dragleave", function () { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth && dzOverlay) dzOverlay.classList.remove("on"); });
  on(doc, "dragover", function (e) { if (firstZone() && hasFiles(e)) e.preventDefault(); });
  on(doc, "drop", function (e) {
    dragDepth = 0; if (dzOverlay) dzOverlay.classList.remove("on");
    var z = firstZone(); if (!z || !hasFiles(e)) return;
    e.preventDefault();
    var f = e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) setZoneFile(e.target.closest ? (e.target.closest("[data-dropzone]") || z) : z, f);
  });
  on(doc, "paste", function (e) {
    var z = firstZone(); if (!z || !e.clipboardData) return;
    var items = e.clipboardData.files;
    if (items && items.length && /^image\//.test(items[0].type)) { e.preventDefault(); setZoneFile(z, items[0]); toast("Фото вставлено из буфера", "ok", 1800); }
  });

  /* ---------- консоль: автопрокрутка вниз, если не листали вверх ---------- */
  function stickConsole(scope) { $$("[data-autoscroll]", scope).forEach(function (c) { c.scrollTop = c.scrollHeight; }); }

  /* ---------- клик по столбцу графика -> подробности ---------- */
  on(doc, "click", function (e) {
    var hit = e.target.closest && e.target.closest(".hit[data-href]");
    if (hit) { hideTip(); location.href = hit.getAttribute("data-href"); }
  });

  /* ---------- клик по карточке события -> подробности ---------- */
  on(doc, "click", function (e) {
    var card = e.target.closest && e.target.closest("[data-href]");
    if (!card || e.target.closest("a,button,summary,details,pre,input,select,textarea")) return;
    if (window.getSelection && String(window.getSelection())) return;
    location.href = card.getAttribute("data-href");
  });

  /* ---------- рассылка: форматирование, шаблоны, предпросмотр ---------- */
  function mdToHtml(src) {
    var t = src.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    t = t.replace(/__([^_]+)__/g, "<u>$1</u>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
         .replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<i>$2</i>").replace(/`([^`]+)`/g, "<code>$1</code>")
         .replace(/~~([^~]+)~~/g, "<s>$1</s>");
    t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, function (_m, a, u) { return '<a href="' + u + '" target="_blank" rel="noopener noreferrer">' + a + "</a>"; });
    return t;
  }
  var bcTxt = $("#txt[name=text]");
  if (bcTxt && $("#bc-preview")) {
    var prev = $("#bc-preview"), btns = $("#bc-preview-btns");
    var kbMap = { donate: ["⭐ Донат звёздами", "🏦 Любой банк (СБП)", "💳 Donation Alerts", "💎 Premium"], premium: ["💎 Premium", "💛 Донат"], support: ["🆘 Поддержка", "💛 Донат"] };
    var imgData = "";
    var imgIn = $("#img");
    on(imgIn, "change", function () {
      var f = imgIn.files && imgIn.files[0];
      if (!f) { imgData = ""; render(); return; }
      if (f.size > 10 * 1024 * 1024) { toast("Картинка больше 10 МБ", "err"); imgIn.value = ""; imgData = ""; render(); return; }
      var rd = new FileReader(); rd.onload = function () { imgData = String(rd.result); render(); }; rd.readAsDataURL(f);
    });
    var render = function () {
      prev.innerHTML = "";
      if (imgData) { var im = el("img"); im.src = imgData; im.alt = ""; prev.appendChild(im); }
      var body = el("div"); body.innerHTML = mdToHtml(bcTxt.value); prev.appendChild(body);
      btns.textContent = "";
      var kb = $("#kb"), bl = $("#btns");
      ((kb && kbMap[kb.value]) || []).forEach(function (t) { btns.appendChild(el("span", null, t)); });
      var defaults = {}; try { defaults = JSON.parse((bl && bl.getAttribute("data-defaults")) || "{}"); } catch (e2) {}
      if (bl) bl.value.split("\n").forEach(function (line) {
        line = line.trim(); if (!line) return;
        var row = el("div", "bubble-btn-row");
        line.split("&&").forEach(function (part) {
          part = part.trim();
          if (part.charAt(0) === "@") {
            var kv = part.slice(1).split("|"), key = kv[0].trim().toLowerCase(), lab = (kv[1] || "").trim();
            if (defaults[key]) row.appendChild(el("span", null, lab || defaults[key]));
            return;
          }
          var t = part.split("|")[0].trim(); if (t) row.appendChild(el("span", null, "🔗 " + t));
        });
        if (row.children.length) btns.appendChild(row);
      });
    };
    ["input", "change"].forEach(function (ev) { on(bcTxt, ev, render); on($("#kb"), ev, render); on($("#btns"), ev, render); });
    $$("[data-wrap]").forEach(function (b) {
      on(b, "click", function () {
        var m = b.getAttribute("data-wrap"), s = bcTxt.selectionStart, e2 = bcTxt.selectionEnd, v = bcTxt.value;
        bcTxt.value = v.slice(0, s) + m + (v.slice(s, e2) || "текст") + m + v.slice(e2);
        bcTxt.focus(); render(); bcTxt.dispatchEvent(new Event("input"));
      });
    });
    on($("[data-link]"), "click", function () {
      var s = bcTxt.selectionStart, e2 = bcTxt.selectionEnd, v = bcTxt.value;
      bcTxt.value = v.slice(0, s) + "[" + (v.slice(s, e2) || "текст") + "](https://)" + v.slice(e2);
      bcTxt.focus(); render(); bcTxt.dispatchEvent(new Event("input"));
    });
    on($("[data-bc-preset]"), "change", function (e) {
      var o = e.target.selectedOptions[0]; if (!o || !o.getAttribute("data-text")) return;
      bcTxt.value = o.getAttribute("data-text");
      var bl2 = $("#btns"); if (bl2 && o.hasAttribute("data-buttons")) bl2.value = o.getAttribute("data-buttons");
      bcTxt.dispatchEvent(new Event("input")); render();
    });
    $$("[data-insert]").forEach(function (b) {
      on(b, "click", function () {
        var bl3 = $("#btns"); if (!bl3) return;
        bl3.value = (bl3.value.trim() ? bl3.value.replace(/\s+$/, "") + "\n" : "") + b.getAttribute("data-insert");
        bl3.focus(); render();
      });
    });
    render();
    var sum = $("#bc-summary");
    if (sum) {
      var delay = parseFloat(sum.getAttribute("data-delay")) || 0.05;
      var updSum = function () {
        var r = $("input[name=audience]:checked"), n = r ? parseInt(r.getAttribute("data-count"), 10) || 0 : 0;
        $("[data-sum-count]", sum).textContent = nf.format(n);
        var sec = Math.round(n * (delay + 0.04));
        $("[data-sum-time]", sum).textContent = sec < 60 ? "меньше минуты" : "≈ " + Math.ceil(sec / 60) + " мин";
        $("[data-sum-img]", sum).textContent = (imgIn && imgIn.files && imgIn.files.length) ? "есть" : "нет";
      };
      $$("input[name=audience]").forEach(function (r) { on(r, "change", updSum); });
      on(imgIn, "change", updSum); updSum();
    }
  }

  /* ---------- массовый выбор пользователей ---------- */
  function bindBulk(scope) {
    var boxes = $$("input[data-bulk]", scope), all = $("[data-bulk-all]", scope), cnt = $("[data-bulk-count]", scope);
    if (!boxes.length || !all || all.dataset.bound) return;
    all.dataset.bound = "1";
    var form = $("#bulk-form");
    var upd = function () {
      var n = boxes.filter(function (b) { return b.checked; }).length;
      if (cnt) cnt.textContent = n;
      boxes.forEach(function (b) { var tr = b.closest("tr"); if (tr) tr.classList.toggle("picked", b.checked); });
      all.checked = n === boxes.length;
    };
    boxes.forEach(function (b) { b.setAttribute("form", "bulk-form"); on(b, "change", upd); });
    on(all, "change", function () { boxes.forEach(function (b) { b.checked = all.checked; }); upd(); });
    upd();
  }

  /* ---------- сборка всего на (под)дереве ---------- */
  function hydrate(scope, quiet) {
    scope = scope || doc;
    if (!quiet) animateCounts(scope);
    relTimes(scope); bindSort(scope); bindFilter(scope); bindCopy(scope); bindBulk(scope); bindDropzones(scope); reveal(scope);
    if (!quiet) stickConsole(scope);
    $$("details[data-persist]", scope).forEach(function (d) { /* зарезервировано */ });
  }
  hydrate();
  initLive();
})();
