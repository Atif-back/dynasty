/* Мобильный интерфейс: вахтовик (расписание, мои записи, моя койка) и инструктор (мои занятия, отметка «Пришёл»).
   Без сборки и внешних библиотек. Пользователь — GET /api/me; при 401 — на страницу входа «/». */
(function () {
  "use strict";

  var view = document.getElementById("view");
  var tabsEl = document.getElementById("tabs");
  var toastEl = document.getElementById("toast");
  var user = null;
  var state = { date: null, today: null };
  var WD = ["Вс", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб"];
  var ICON_PREV = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M12.5 4.5 7 10l5.5 5.5"/></svg>';
  var ICON_NEXT = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M7.5 4.5 13 10l-5.5 5.5"/></svg>';

  // ---------------------------------------------------------------- утилиты
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function parseISO(s) { var p = s.split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); }
  function iso(d) {
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  function ru(s) { if (!s) return ""; var p = s.slice(0, 10).split("-"); return p[2] + "." + p[1] + "." + p[0]; }
  function ruDT(s) { return s ? ru(s) + " " + s.slice(11, 16) : ""; }
  function wd(s) { return WD[parseISO(s).getDay()]; }
  function addDays(s, n) { var d = parseISO(s); d.setDate(d.getDate() + n); return iso(d); }
  function seatsWord(n) {
    var a = Math.abs(n) % 100, b = a % 10;
    if (a > 10 && a < 20) return "мест";
    if (b === 1) return "место";
    if (b >= 2 && b <= 4) return "места";
    return "мест";
  }

  // Токен вкладки (sessionStorage) важнее общей cookie: вахтовик и инструктор в двух окнах одного браузера
  // остаются каждый под своим входом. Без токена — cookie «session».
  function tabToken() { try { return sessionStorage.getItem("jeruy.token"); } catch (e) { return null; } }
  function dropTabToken() { try { sessionStorage.removeItem("jeruy.token"); } catch (e) { /* нет */ } }

  function api(method, url, body) {
    var opt = { method: method, headers: {}, credentials: "same-origin" };
    var tok = tabToken();
    if (tok) opt.headers.Authorization = "Bearer " + tok;
    if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    return fetch(url, opt).then(function (r) {
      return r.text().then(function (t) {
        var data = null;
        try { data = t ? JSON.parse(t) : null; } catch (e) { data = null; }
        if (r.status === 401) { dropTabToken(); location.href = "/"; throw { status: 401, detail: "Войдите в систему" }; }
        if (!r.ok) {
          var d = data && data.detail;
          if (Array.isArray(d)) d = "Проверьте введённые данные";
          throw { status: r.status, detail: d || "Ошибка сервера (" + r.status + ")" };
        }
        return data;
      });
    }, function () {
      throw { status: 0, detail: "Нет связи с сервером лагеря" };
    });
  }

  var toastTimer = null;
  function toast(msg, kind) {
    toastEl.textContent = msg;
    toastEl.className = "m-toast" + (kind ? " is-" + kind : "");
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 3500);
  }

  function setTabs(items, current) {
    tabsEl.hidden = false;
    tabsEl.innerHTML = items.map(function (t) {
      return '<a class="m-tab" href="#' + t[0] + '"' + (t[0] === current ? ' aria-current="page"' : "") + ">" + esc(t[1]) + "</a>";
    }).join("");
  }

  function loading() { view.innerHTML = '<p class="m-muted">Загрузка…</p>'; }
  function showError(e) {
    view.innerHTML = '<div class="m-empty"><p class="m-error">' + esc(e && e.detail || "Ошибка") + "</p></div>";
  }

  // ---------------------------------------------------------------- вахтовик
  var WORKER_TABS = [["schedule", "Расписание"], ["my", "Мои записи"], ["bed", "Моя койка"]];

  function dateControl(value) {
    return '<div class="m-date">' +
      '<button class="m-icon-btn" type="button" data-shift="-1" aria-label="Предыдущий день">' + ICON_PREV + "</button>" +
      '<input type="date" id="dateInput" value="' + esc(value) + '" aria-label="Дата">' +
      '<button class="m-icon-btn" type="button" data-shift="1" aria-label="Следующий день">' + ICON_NEXT + "</button>" +
      "</div>";
  }
  function bindDate(onChange) {
    var input = document.getElementById("dateInput");
    input.addEventListener("change", function () { if (input.value) onChange(input.value); });
    Array.prototype.forEach.call(view.querySelectorAll("[data-shift]"), function (b) {
      b.addEventListener("click", function () { onChange(addDays(input.value || state.today, +b.getAttribute("data-shift"))); });
    });
  }

  function presenceNote(p) {
    if (!p) return "";
    if (p.kind === "present") {
      return '<p class="m-note is-ok">В лагере с ' + esc(ruDT(p.from)) + " до " + esc(ruDT(p.to)) +
        (p.by_schedule ? ' <span class="m-tag is-schedule">по графику</span>' : "") + "</p>";
    }
    return '<p class="m-note is-closed">' + esc(p.message) + "</p>";
  }

  function sessionCard(it, ctx) {
    var mine = !!it.my_booking_id;
    var zero = it.remaining <= 0;
    var tags = [];
    if (mine) tags.push('<span class="m-tag is-norma">Вы записаны</span>');
    // V03: пометка «по графику» видна у любого решения, рассчитанного по графику 15/15
    // (в тексте причины V05/V06 она уже есть — второй раз не дублируем).
    if (it.by_schedule && String(it.reason || "").indexOf("по графику") < 0) tags.push('<span class="m-tag is-schedule">по графику</span>');
    if (ctx === "my" && it.attended) tags.push('<span class="m-tag is-norma">Пришёл</span>');
    var html = '<article class="m-card' + (mine || ctx === "my" ? " is-mine" : "") + '">' +
      '<div class="m-card-top"><div style="min-width:0">' +
      '<span class="m-label">' + esc(it.kind || "Занятие") + "</span>" +
      '<h3 class="m-card-title">' + esc(it.facility) + "</h3></div>";
    if (ctx !== "my") {
      html += '<div class="m-seats"><span class="m-seats-num' + (zero ? " is-zero" : "") + '">' + it.remaining + "</span>" +
        '<span class="m-seats-of">' + seatsWord(it.remaining) + " из " + it.capacity + "</span></div>";
    }
    html += "</div>" +
      '<p class="m-when">' + esc(wd(it.date)) + ", " + esc(ru(it.date)) + " · <b>" + esc(it.start) + "–" + esc(it.end) + "</b></p>" +
      '<p class="m-meta">Инструктор: ' + esc(it.instructor) + "</p>" +
      (tags.length ? '<div class="m-tags">' + tags.join("") + "</div>" : "");
    var bid = ctx === "my" ? it.booking_id : it.my_booking_id;
    if (mine || ctx === "my") {
      html += it.can_cancel
        ? '<div class="m-actions"><button class="m-btn m-btn-outline" type="button" data-cancel="' + bid + '">Отменить запись</button></div>'
        : '<p class="m-meta">' + (it.past ? "Занятие прошло" : "Занятие уже началось") + "</p>";
    } else if (it.can_book) {
      html += '<div class="m-actions"><button class="m-btn m-btn-primary" type="button" data-book="' + it.slot_id + '" data-date="' + esc(it.date) + '">Записаться</button></div>';
    } else {
      html += '<p class="m-reason">' + esc(it.reason) + "</p>";
    }
    return html + '<p class="m-error" hidden></p></article>';
  }

  function bindCardActions(reload) {
    Array.prototype.forEach.call(view.querySelectorAll("[data-book]"), function (b) {
      b.addEventListener("click", function () {
        b.disabled = true;
        api("POST", "/api/sport/bookings", { slot_id: +b.getAttribute("data-book"), date: b.getAttribute("data-date") })
          .then(function (r) { toast("Вы записаны: " + r.facility + ", " + ru(r.date) + " " + r.start, "ok"); reload(); })
          .catch(function (e) { toast(e.detail, "error"); reload(); });
      });
    });
    Array.prototype.forEach.call(view.querySelectorAll("[data-cancel]"), function (b) {
      b.addEventListener("click", function () {
        b.disabled = true;
        api("DELETE", "/api/sport/bookings/" + b.getAttribute("data-cancel"))
          .then(function () { toast("Запись отменена", "ok"); reload(); })
          .catch(function (e) { toast(e.detail, "error"); reload(); });
      });
    });
  }

  function renderSchedule() {
    setTabs(WORKER_TABS, "schedule");
    var day = state.date || state.today;
    loading();
    api("GET", "/api/sport/schedule?date=" + encodeURIComponent(day || "")).then(function (s) {
      state.date = s.date;
      if (!state.today) state.today = s.now.slice(0, 10);
      var html = '<section class="m-section"><span class="m-label">' + esc(s.camp ? s.camp.name : "") + "</span>" +
        '<h1 class="m-title">Расписание</h1>' + dateControl(s.date) +
        '<p class="m-date-caption">' + esc(s.weekday) + ", " + esc(ru(s.date)) +
        (s.date === state.today ? " · сегодня" : "") + "</p>" + presenceNote(s.presence) + "</section>";
      if (!s.items.length) {
        html += '<div class="m-empty"><p class="m-muted">На этот день занятий нет</p></div>';
      } else {
        html += '<div class="m-list">' + s.items.map(function (it) { return sessionCard(it, "schedule"); }).join("") + "</div>";
      }
      view.innerHTML = html;
      bindDate(function (v) { state.date = v; renderSchedule(); });
      bindCardActions(renderSchedule);
    }).catch(showError);
  }

  function renderMy() {
    setTabs(WORKER_TABS, "my");
    loading();
    api("GET", "/api/sport/bookings/my").then(function (list) {
      var html = '<section class="m-section"><span class="m-label">Спорт</span><h1 class="m-title">Мои записи</h1></section>';
      if (!list.length) {
        html += '<div class="m-empty"><p class="m-muted">Активных записей нет. Выберите занятие в разделе «Расписание».</p></div>';
      } else {
        html += '<div class="m-list">' + list.map(function (it) { return sessionCard(it, "my"); }).join("") + "</div>";
      }
      view.innerHTML = html;
      bindCardActions(renderMy);
    }).catch(showError);
  }

  function renderBed() {
    setTabs(WORKER_TABS, "bed");
    if (!state.today) {
      loading();
      api("GET", "/api/sport/now").then(function (r) { state.today = r.today; renderBed(); }).catch(showError);
      return;
    }
    var day = state.bedDate || state.today;
    loading();
    var head = '<section class="m-section"><span class="m-label">Проживание</span><h1 class="m-title">Моя койка</h1>' +
      dateControl(day) + "</section>";
    function done(html) {
      view.innerHTML = head + html;
      bindDate(function (v) { state.bedDate = v; renderBed(); });
    }
    api("GET", "/api/housing/my-bed?date=" + encodeURIComponent(day)).then(function (b) {
      if (!b || !b.bed_code) { done('<div class="m-empty"><p class="m-muted">На эту дату койка не назначена</p></div>'); return; }
      done('<div class="m-bed"><span class="m-label" style="color:var(--corp-black)">Койка</span>' +
        '<div class="m-bed-code">' + esc(b.bed_code) + "</div><dl>" +
        "<dt>Лагерь</dt><dd>" + esc(b.camp) + "</dd>" +
        "<dt>Корпус</dt><dd>" + esc(b.building) + "</dd>" +
        "<dt>Комната</dt><dd>" + esc(b.room_code) + "</dd>" +
        "<dt>Период</dt><dd>" + esc(ru(b.date_from)) + " – " + esc(ru(b.date_to)) + "</dd></dl></div>");
    }).catch(function (e) {
      if (e.status === 404 && e.detail === "Not Found") {
        done('<div class="m-empty"><p class="m-muted">Сведения о проживании пока недоступны</p></div>');
      } else if (e.status === 404) {
        done('<div class="m-empty"><p class="m-muted">На эту дату койка не назначена</p></div>');
      } else {
        done('<div class="m-empty"><p class="m-error">' + esc(e.detail) + "</p></div>");
      }
    });
  }

  // ---------------------------------------------------------------- инструктор
  var INSTR_TABS = [["slots", "Мои занятия"], ["stats", "Статистика"]];

  // F11: статистика по лагерю и часу — лимит, записано, пришло.
  function renderStats() {
    setTabs(INSTR_TABS, "stats");
    loading();
    var q = "/api/sport/instructor/stats?date=" + encodeURIComponent(state.statDate || "") +
      (state.statCamp ? "&camp_id=" + state.statCamp : "") +
      (state.statHour !== undefined && state.statHour !== "" ? "&hour=" + state.statHour : "");
    api("GET", q).then(function (s) {
      state.statDate = s.date;
      state.statCamp = s.camp.id;
      if (!state.today) state.today = s.date;
      var hourOpts = '<option value="">Все часы</option>' + s.hours.map(function (h) {
        var l = String(h).padStart(2, "0");
        return '<option value="' + h + '"' + (s.hour === h ? " selected" : "") + ">" + l + ":00–" + String(h + 1).padStart(2, "0") + ":00</option>";
      }).join("");
      var html = '<section class="m-section"><span class="m-label">Инструктор</span><h1 class="m-title">Статистика</h1>' +
        '<div class="m-filters">' +
        '<label class="m-field"><span class="m-field-label">Лагерь</span><select id="statCamp">' + s.camps.map(function (c) {
          return '<option value="' + c.id + '"' + (c.id === s.camp.id ? " selected" : "") + ">" + esc(c.name) + "</option>";
        }).join("") + "</select></label>" +
        '<label class="m-field"><span class="m-field-label">Час</span><select id="statHour">' + hourOpts + "</select></label></div>" +
        dateControl(s.date) +
        '<p class="m-date-caption">' + esc(s.weekday) + ", " + esc(ru(s.date)) + "</p>" +
        '<div class="m-stats">' +
        '<div class="m-stat"><span class="m-stat-num">' + s.totals.booked + '</span><span class="m-stat-label">записано из ' + s.totals.capacity + "</span></div>" +
        '<div class="m-stat"><span class="m-stat-num">' + s.totals.attended + '</span><span class="m-stat-label">пришли</span></div>' +
        '<div class="m-stat"><span class="m-stat-num">' + s.totals.empty + " / " + s.totals.full + '</span><span class="m-stat-label">пустых / полных</span></div>' +
        "</div></section>";
      if (!s.items.length) {
        html += '<div class="m-empty"><p class="m-muted">В выбранное время занятий нет</p></div>';
      } else {
        html += '<ul class="m-people">' + s.items.map(function (it) {
          var tag = it.status === "full" ? '<span class="m-tag is-norma">Мест нет</span>'
            : (it.status === "empty" ? '<span class="m-tag is-gray">Никто не записан</span>' : "");
          return '<li class="m-person"><div style="min-width:0"><div class="m-person-name">' + esc(it.facility) +
            " · " + esc(it.start) + "–" + esc(it.end) + '</div><div class="m-person-meta">' + esc(it.kind) + " · " + esc(it.instructor) +
            "</div>" + (tag ? '<div class="m-tags">' + tag + "</div>" : "") + "</div>" +
            '<div class="m-stat-mini"><b>' + it.booked + "</b> из " + it.capacity + "<br>пришли <b>" + it.attended + "</b></div></li>";
        }).join("") + "</ul>";
      }
      view.innerHTML = html;
      bindDate(function (v) { state.statDate = v; renderStats(); });
      document.getElementById("statCamp").addEventListener("change", function (e) { state.statCamp = e.target.value; state.statHour = ""; renderStats(); });
      document.getElementById("statHour").addEventListener("change", function (e) { state.statHour = e.target.value; renderStats(); });
    }).catch(showError);
  }

  function renderSlots() {
    setTabs(INSTR_TABS, "slots");
    loading();
    api("GET", "/api/sport/instructor/slots").then(function (r) {
      state.today = r.today;
      var html = '<section class="m-section"><span class="m-label">Инструктор</span><h1 class="m-title">Мои занятия</h1>' +
        '<p class="m-muted">Выберите занятие и дату, чтобы открыть список записанных</p></section>';
      if (!r.facilities.length) html += '<div class="m-empty"><p class="m-muted">Занятий за вами не закреплено</p></div>';
      html += '<div class="m-list">' + r.facilities.map(function (f) {
        return '<article class="m-card"><span class="m-label">' + esc(f.camp) + "</span>" +
          '<h3 class="m-card-title">' + esc(f.name) + '</h3><p class="m-meta">Мест на занятие: ' + f.capacity + "</p>" +
          f.slots.map(function (s) {
            return '<div class="m-slot-row"><div><b>' + esc(s.weekday_label) + "</b> " + esc(s.start) + "–" + esc(s.end) +
              ' <span class="m-muted">· ' + esc(s.kind) + '</span></div><div class="m-chips">' +
              s.next_dates.map(function (d) {
                var cls = d === r.today ? " is-today" : (d < r.today ? " is-past" : "");
                return '<a class="m-chip' + cls + '" href="#session/' + s.slot_id + "/" + d + '">' + esc(ru(d).slice(0, 5)) + "</a>";
              }).join("") + "</div></div>";
          }).join("") + "</article>";
      }).join("") + "</div>";
      view.innerHTML = html;
    }).catch(showError);
  }

  function renderSession(slotId, day) {
    setTabs(INSTR_TABS, "slots");
    loading();
    api("GET", "/api/sport/instructor/session?slot_id=" + encodeURIComponent(slotId) + "&date=" + encodeURIComponent(day)).then(function (s) {
      var html = '<a class="m-chip m-back" href="#slots">' + ICON_PREV.replace("<svg", '<svg width="16" height="16"') + "Мои занятия</a>" +
        '<section class="m-section"><span class="m-label">' + esc(s.kind) + "</span>" +
        '<h1 class="m-title">' + esc(s.facility) + "</h1>" +
        '<p class="m-when">' + esc(wd(s.date)) + ", " + esc(ru(s.date)) + " · <b>" + esc(s.start) + "–" + esc(s.end) + "</b></p>" +
        '<div class="m-stats">' +
        '<div class="m-stat"><span class="m-stat-num">' + s.booked + '</span><span class="m-stat-label">записано из ' + s.capacity + "</span></div>" +
        '<div class="m-stat"><span class="m-stat-num">' + s.attended_count + '</span><span class="m-stat-label">пришли</span></div>' +
        '<div class="m-stat"><span class="m-stat-num">' + s.remaining + '</span><span class="m-stat-label">свободно</span></div>' +
        "</div></section>";
      if (!s.participants.length) {
        html += '<div class="m-empty"><p class="m-muted">На это занятие никто не записан</p></div>';
      } else {
        html += '<ul class="m-people">' + s.participants.map(function (p) {
          return '<li class="m-person' + (p.attended ? " is-here" : "") + '"><div style="min-width:0">' +
            '<div class="m-person-name">' + esc(p.full_name) + "</div>" +
            '<div class="m-person-meta">Таб. № ' + esc(p.ext_id) + (p.attended ? ' · <span class="m-here">Пришёл</span>' : "") + "</div></div>" +
            (p.attended
              ? '<button class="m-btn m-btn-outline m-btn-sm" type="button" data-mark="' + p.booking_id + '" data-val="0">Снять отметку</button>'
              : '<button class="m-btn m-btn-primary m-btn-sm" type="button" data-mark="' + p.booking_id + '" data-val="1">Пришёл</button>') +
            "</li>";
        }).join("") + "</ul>";
      }
      view.innerHTML = html;
      Array.prototype.forEach.call(view.querySelectorAll("[data-mark]"), function (b) {
        b.addEventListener("click", function () {
          b.disabled = true;
          api("POST", "/api/sport/instructor/bookings/" + b.getAttribute("data-mark") + "/attended", { attended: b.getAttribute("data-val") === "1" })
            .then(function () { renderSession(slotId, day); })
            .catch(function (e) { toast(e.detail, "error"); renderSession(slotId, day); });
        });
      });
    }).catch(showError);
  }

  // ---------------------------------------------------------------- маршрутизация
  function route() {
    var h = (location.hash || "").replace(/^#/, "");
    if (user.role === "worker") {
      if (h === "my") return renderMy();
      if (h === "bed") return renderBed();
      return renderSchedule();
    }
    if (user.role === "instructor") {
      var m = /^session\/(\d+)\/(\d{4}-\d{2}-\d{2})$/.exec(h);
      if (m) return renderSession(m[1], m[2]);
      if (h === "stats") return renderStats();
      return renderSlots();
    }
  }

  document.getElementById("logoutBtn").addEventListener("click", function () {
    api("POST", "/api/logout").then(function () { dropTabToken(); location.href = "/"; },
      function () { dropTabToken(); location.href = "/"; });
  });

  // Время показа — мелко в шапке, если «сейчас» задано не часами сервера.
  function showClock() {
    var node = document.getElementById("clockNote");
    if (!node) return;
    fetch("/api/clock", { credentials: "omit" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (c) {
      if (!c || c.source === "real") { node.hidden = true; return; }
      node.textContent = "Время показа: " + ruDT(c.now);
      node.hidden = false;
    }, function () { /* офлайн — без времени показа */ });
  }
  showClock();
  window.addEventListener("hashchange", showClock);

  api("GET", "/api/me").then(function (u) {
    user = u;
    if (u.role === "commandant") { location.href = "/commandant/"; return; }
    document.getElementById("userName").textContent = u.name + (u.ext_id ? " · " + u.ext_id : "");
    window.addEventListener("hashchange", route);
    route();
  }).catch(function (e) { if (e.status !== 401) showError(e); });
})();
