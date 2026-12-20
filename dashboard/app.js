/* Frame Ambient dashboard.
   Written for the Chromium 76 engine in 2021 Frames: no optional chaining,
   no nullish coalescing, plain XHR-free fetch and ES2017 only. */
(function () {
  "use strict";

  var T = {
    en: { feels: "Feels like", high: "High", low: "Low", today: "Today", tomorrow: "Tomorrow",
          coming: "Coming up", messages: "Messages", updated: "updated", none: "Nothing scheduled",
          now: "now", inMin: "in {m} min", inHr: "in {h} h {m} min", overdue: "overdue",
          gusts: "gusts", message: "Message", rain: "Chance of rain", inDays: "in {d} days", next: "Next", todo: "To do", daylight: "Daylight", offline: "No data yet",
          offlineHint: "The dashboard could not reach its backend. It will keep trying.",
          setup: "Not set up yet", setupHint: "Add the backend address and TV token to config.js, then reinstall." },
    de: { feels: "Gefühlt", high: "Max", low: "Min", today: "Heute", tomorrow: "Morgen",
          coming: "Demnächst", messages: "Nachrichten", updated: "aktualisiert", none: "Keine Termine",
          now: "jetzt", inMin: "in {m} Min.", inHr: "in {h} Std. {m} Min.", overdue: "überfällig",
          gusts: "Böen", message: "Nachricht", rain: "Regenrisiko", inDays: "in {d} Tagen", next: "Als Nächstes", todo: "Zu erledigen", daylight: "Tageslicht", offline: "Noch keine Daten",
          offlineHint: "Das Dashboard erreicht das Backend nicht. Es versucht es weiter.",
          setup: "Noch nicht eingerichtet", setupHint: "Backend-Adresse und TV-Token in config.js eintragen und neu installieren." }
  };

  // --- configuration: config.js on the TV, the URL hash in the browser ---
  var cfg = window.FRAME_CONFIG || {};
  var hash = {};
  location.hash.replace(/^#/, "").split("&").forEach(function (pair) {
    var i = pair.indexOf("=");
    if (i > 0) { hash[pair.slice(0, i)] = decodeURIComponent(pair.slice(i + 1)); }
  });
  var backend = (hash.backend || cfg.backend || location.origin).replace(/\/+$/, "");
  var token = hash.token || cfg.token || "";
  var preview = hash.preview === "1";
  var CACHE_KEY = "frame-ambient-feed";

  var feed = null;        // last good feed
  var fetchedAt = 0;      // local ms when it arrived
  var skew = 0;           // server clock minus TV clock, in ms
  var lang = "en";

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function tr(key) { return (T[lang] || T.en)[key]; }
  function pad(n) { return (n < 10 ? "0" : "") + n; }

  // --- layout: fixed 1920 x 1080 stage, scaled to whatever shows it ------
  function fit() {
    var k = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
    var stage = $("stage");
    stage.style.transform = "scale(" + k + ")";
    stage.style.left = Math.max(0, (window.innerWidth - 1920 * k) / 2) + "px";
    stage.style.top = Math.max(0, (window.innerHeight - 1080 * k) / 2) + "px";
  }
  window.addEventListener("resize", fit);
  fit();

  // Swap a panel's content with a short cross-fade, only when it changed.
  function setPanel(el, html) {
    if (el._html === html) { return; }
    var first = el._html === undefined;
    el._html = html;
    if (first) { el.innerHTML = html; return; }
    el.classList.add("fading");
    setTimeout(function () { el.innerHTML = html; el.classList.remove("fading"); }, 500);
  }

  // --- time, taken from the server so a wrong TV clock does not matter ---
  function serverNow() { return new Date(Date.now() + skew); }
  function wallClock() {
    if (!feed) { return ""; }
    var d = new Date(serverNow().getTime() + feed.utc_offset_minutes * 60000);
    var h = d.getUTCHours(), m = d.getUTCMinutes();
    if (feed.clock === "12h") { return ((h + 11) % 12 + 1) + ":" + pad(m); }
    return pad(h) + ":" + pad(m);
  }
  function countdown(iso) {
    var mins = Math.round((new Date(iso).getTime() - serverNow().getTime()) / 60000);
    if (mins <= 0) { return tr("now"); }
    if (mins < 60) { return tr("inMin").replace("{m}", mins); }
    return tr("inHr").replace("{h}", Math.floor(mins / 60)).replace("{m}", mins % 60);
  }

  // --- the clock face: today on a 24-hour dial ------------------------------
  // Read it like a clock: hour numbers run round the inside (00 at the top,
  // 12 at the bottom). Each event is an arc at its time, coloured by its
  // calendar, with its time and title written beside it. The shaded band is
  // the chance of rain for each hour; the thin gold arc is daylight; the
  // orange hand is now.
  var W = 1400, H = 820, CX = 700, CY = 410;     // drawing units; shown at 1060 x 621
  var R_IN = 250, R_OUT = 325, R_EV = 346, R_ELBOW = 386, LABEL_X = 425;

  function minutesOf(hhmm) { return parseInt(hhmm.slice(0, 2), 10) * 60 + parseInt(hhmm.slice(3, 5), 10); }
  function localDate(iso) { return new Date(new Date(iso).getTime() + feed.utc_offset_minutes * 60000); }
  function localMinutes(iso) { var d = localDate(iso); return d.getUTCHours() * 60 + d.getUTCMinutes(); }
  function xy(r, min) {
    var a = (min / 1440) * 2 * Math.PI - Math.PI / 2;
    return [CX + r * Math.cos(a), CY + r * Math.sin(a)];
  }
  function p(r, min) { var q = xy(r, min); return q[0].toFixed(1) + " " + q[1].toFixed(1); }
  function arc(r, m1, m2) {
    if (m2 - m1 >= 1439) { m2 = m1 + 1439; }
    return "M" + p(r, m1) + " A" + r + " " + r + " 0 " + (m2 - m1 > 720 ? 1 : 0) + " 1 " + p(r, m2);
  }
  function sector(r1, r2, m1, m2) {
    var big = m2 - m1 > 720 ? 1 : 0;
    return "M" + p(r2, m1) + " A" + r2 + " " + r2 + " 0 " + big + " 1 " + p(r2, m2) +
      " L" + p(r1, m2) + " A" + r1 + " " + r1 + " 0 " + big + " 0 " + p(r1, m1) + " Z";
  }
  function localToday() {
    var d = new Date(serverNow().getTime() + feed.utc_offset_minutes * 60000);
    return d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate());
  }
  // Calendar colours are pale, for dark themes. On the light themes they are
  // deepened so arcs and tiles keep their contrast against the paper.
  var LIGHT_THEMES = { linen: 1, stone: 1 };
  function tone(c) {
    if (!c) { return "var(--muted)"; }
    if (!feed || !LIGHT_THEMES[feed.theme] || !/^#[0-9a-f]{6}$/i.test(c)) { return c; }
    var out = "#";
    for (var i = 1; i < 7; i += 2) { out += ("0" + Math.round(parseInt(c.slice(i, i + 2), 16) * 0.62).toString(16)).slice(-2); }
    return out;
  }
  function short(s, n) { return s.length > n ? s.slice(0, n - 1) + "…" : s; }
  function text(cls, x, y, anchor, body) {
    return '<text class="' + cls + '" x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" text-anchor="' + anchor + '">' + body + "</text>";
  }

  // Text is fitted by measuring it, not by counting characters, so nothing on
  // the clock face can run into its neighbour. Sizes, letter-spacing and case
  // must match the #dial rules in style.css: [size, family, spacing em, caps, style].
  var FONTS = {
    title: [40, "sans", 0, false, ""], time: [26, "sans", 0.08, false, ""],
    day: [22, "sans", 0.34, true, ""], date: [31, "serif", 0, false, "italic "],
    allday: [20, "sans", 0.2, true, ""]
  };
  var measureCtx = null, measured = {}, measuredCount = 0;
  function measure(kind, str) {
    var key = kind + "|" + str;
    if (measured[key] !== undefined) { return measured[key]; }
    if (!measureCtx) { measureCtx = document.createElement("canvas").getContext("2d"); }
    if (measuredCount > 800) { measured = {}; measuredCount = 0; }
    var f = FONTS[kind];
    var family = getComputedStyle(document.documentElement).getPropertyValue("--" + f[1]) || f[1];
    var s = f[3] ? str.toUpperCase() : str;
    measureCtx.font = f[4] + f[0] + "px " + family;
    measuredCount++;
    return (measured[key] = measureCtx.measureText(s).width + s.length * f[2] * f[0]);
  }
  // The longest start of str that fits in max, with an ellipsis if cut.
  function fitText(kind, str, max) {
    str = String(str || "");
    if (measure(kind, str) <= max) { return str; }
    var n = str.length - 1;
    while (n > 1 && measure(kind, str.slice(0, n).replace(/[\s,.;:–-]+$/, "") + "…") > max) { n--; }
    return str.slice(0, n).replace(/[\s,.;:–-]+$/, "") + "…";
  }
  // As many whole words as fit, with an ellipsis if any were left out. A word is
  // only cut part-way when even the first one is too long for the line.
  // Small words that read badly just before an ellipsis ("Pick up kids from the…").
  var FILLER = /^(a|an|the|to|from|with|of|and|for|at|in|on|by|or|der|die|das|den|dem|des|ein|eine|einen|mit|und|zum|zur|von|vom|im|am|an|auf|bei|für|oder)$/i;
  function fitWords(kind, str, max, allowEmpty) {
    str = String(str || "");
    if (measure(kind, str) <= max) { return str; }
    var words = str.split(" ");
    while (words.length > 1) {
      words.pop();
      while (words.length && FILLER.test(words[words.length - 1])) { words.pop(); }
      if (!words.length) { return allowEmpty ? "" : fitText(kind, str, max); }
      var cut = words.join(" ").replace(/[\s,.;:–-]+$/, "") + "…";
      if (measure(kind, cut) <= max) { return cut; }
    }
    return fitText(kind, str, max);
  }
  // One line if it fits, otherwise two, broken between words; the second is cut if needed.
  function wrapText(kind, str, max) {
    str = String(str || "");
    if (measure(kind, str) <= max) { return [str]; }
    var words = str.split(" "), first = "";
    while (words.length && measure(kind, (first ? first + " " : "") + words[0]) <= max) {
      first = (first ? first + " " : "") + words.shift();
    }
    if (!first) { return [fitWords(kind, str, max)]; }
    var second = fitWords(kind, words.join(" "), max, true);
    if (second) { return [first, second]; }
    // only filler words would fit on line two: end line one with the ellipsis
    while (first.indexOf(" ") > 0 && FILLER.test(first.slice(first.lastIndexOf(" ") + 1))) { first = first.slice(0, first.lastIndexOf(" ")); }
    return [measure(kind, first + "…") <= max ? first + "…" : first];
  }
  // The first of several wordings that fits.
  function firstFit(kind, options, max) {
    for (var i = 0; i < options.length; i++) { if (measure(kind, options[i]) <= max) { return options[i]; } }
    return fitText(kind, options[options.length - 1], max);
  }
  // Width free for a centred line whose glyphs reach from yTop to yBottom below
  // the centre, staying inside the hour numbers.
  var R_SAFE = 186;
  function centreWidth(yTop, yBottom) {
    var d = Math.max(Math.abs(yTop), Math.abs(yBottom));
    return d >= R_SAFE ? 0 : 2 * Math.sqrt(R_SAFE * R_SAFE - d * d) - 8;
  }

  function dialSvg(f) {
    var s = [];
    var w = f.weather;
    var showNow = f.day.date === localToday();
    var nowMin = showNow ? localMinutes(serverNow().toISOString()) : -1;

    // the band: one cell per hour, filled blue by the chance of rain
    s.push('<path d="' + sector(R_IN, R_OUT, 0, 1439.9) + '" fill="var(--band)" />');
    var peak = null;
    if (w && w.hourly) {
      var last = -1;
      w.hourly.forEach(function (hr) {
        var m = minutesOf(hr.time);
        if (m < last) { last = 9999; }          // past midnight: belongs to the next day
        if (last === 9999) { return; }
        last = m;
        var pct = hr.rain || 0;
        if (pct >= 10) {
          s.push('<path d="' + sector(R_IN, R_OUT, m, m + 60) + '" fill="var(--rain)" opacity="' + (0.14 + 0.76 * pct / 100).toFixed(2) + '" />');
        }
        if (pct >= 30 && (!peak || pct > peak.pct)) { peak = { pct: pct, m: m, pale: 0.14 + 0.76 * pct / 100 < 0.5 }; }
      });
    }
    // the part of today already gone sinks back, so the rest of the day stands out
    if (showNow && nowMin > 0) {
      s.push('<path d="' + sector(R_IN, R_OUT, 0, nowMin) + '" fill="var(--bg)" opacity="0.38" />');
    }
    // hairlines between the hour cells, so the band reads as a clock
    for (var h = 0; h < 24; h++) {
      s.push('<path d="M' + p(R_IN, h * 60) + " L" + p(R_OUT, h * 60) + '" stroke="var(--bg)" stroke-width="' + (h % 3 === 0 ? 3.5 : 1.5) + '" />');
    }
    if (peak) {
      var pp = xy((R_IN + R_OUT) / 2, peak.m + 30);
      s.push(text(peak.pale ? "pct on-band" : "pct", pp[0], pp[1] + 7, "middle", peak.pct + "%"));
    }
    // daylight: a thin gold arc just inside the band
    if (w && w.sunrise && w.sunset) {
      s.push('<path d="' + arc(R_IN - 10, minutesOf(w.sunrise), minutesOf(w.sunset)) +
        '" fill="none" stroke="var(--day)" stroke-width="3.5" stroke-linecap="round" opacity="0.85" />');
    }
    // hour numbers every three hours
    for (var k = 0; k < 24; k += 3) {
      var hp = xy(R_IN - 40, k * 60);
      s.push(text("hour", hp[0], hp[1] + 8, "middle", pad(k)));
    }

    // events: an arc at their time, and a label with a leader line
    var lanes = [], labels = [];
    // When nothing is left today, tomorrow's first event is drawn ahead of the
    // hand, dashed, with "Tomorrow" in its label.
    var onRing = f.today.slice();
    if (showNow && f.next_up && f.next_up.starts_at) {
      var n = f.next_up;
      onRing.push({ start: n.start, end: "", starts_at: n.starts_at, ends_at: n.ends_at, title: n.title,
        color: n.color, next: true, tomorrow: n.relative });
    }
    onRing.forEach(function (e) {
      if (e.all_day || !e.starts_at) { return; }
      var m1 = localMinutes(e.starts_at), m2 = e.ends_at ? localMinutes(e.ends_at) : m1 + 30;
      if (m2 <= m1) { m2 = 1440; }               // runs past midnight
      if (m2 - m1 < 15) { m2 = m1 + 15; }
      var lane = 0;
      while (lanes[lane] !== undefined && lanes[lane] > m1) { lane++; }
      lanes[lane] = m2;
      var r = R_EV + lane * 24;
      var past = showNow && !e.tomorrow && m2 <= nowMin;
      s.push('<path d="' + arc(r, m1 + 1, m2 - 1) + '" fill="none" stroke="' + esc(tone(e.color)) +
        '" stroke-width="20" opacity="' + (past ? 0.3 : 1) + '" />');
      if (e.tomorrow) {   // tomorrow's event is drawn hollow: not part of today
        s.push('<path d="' + arc(r, m1 + 2, m2 - 2) + '" fill="none" stroke="var(--bg)" stroke-width="14" />');
      }
      var mid = (m1 + m2) / 2, a = xy(r + 11, mid), b = xy(R_ELBOW + lane * 24, mid);
      labels.push({ e: e, past: past, a: a, b: b, right: b[0] >= CX, y: b[1] });
    });
    // Each label is a time line and one or two title lines, written outside
    // the ring and kept inside the drawing. LABEL_W is the room either side.
    var LABEL_W = CX - LABEL_X - 14 - 6, LINE = 44, TOP = 40, BOTTOM = H - 44;
    labels.forEach(function (l) {
      var e = l.e;
      var full = e.end ? e.start + " – " + e.end : e.start;
      l.when = firstFit("time", e.tomorrow ? [e.tomorrow + "  " + e.start, e.start] :
        e.next && e.starts_at ? [e.start + "  ·  " + countdown(e.starts_at), e.start] : [full, e.start], LABEL_W);
      l.lines = wrapText("title", e.title, LABEL_W);
    });
    // Labels sit at their event's height where they can; on each side they are
    // pushed apart so none overlap, then pulled back inside the top and bottom.
    function height(l) { return 96 + (l.lines.length - 1) * LINE; }
    function spread(list) {
      var i;
      for (i = 0; i < list.length; i++) {
        var min = i ? list[i - 1].y + height(list[i - 1]) : TOP;
        if (list[i].y < min) { list[i].y = min; }
      }
      for (i = list.length - 1; i >= 0; i--) {
        var max = i === list.length - 1 ? BOTTOM - (height(list[i]) - 96) : list[i + 1].y - height(list[i]);
        if (list[i].y > max) { list[i].y = max; }
      }
      return !list.length || list[0].y >= TOP;
    }
    [true, false].forEach(function (side) {
      var list = labels.filter(function (l) { return l.right === side; }).sort(function (x, y) { return x.y - y.y; });
      if (!spread(list)) {
        // too many for one side: give every title a single line and try again
        list.forEach(function (l) { l.lines = [fitWords("title", l.e.title, LABEL_W)]; });
        spread(list);
        if (list.length && list[0].y < TOP) { list[0].y = TOP; spread(list); }
      }
    });
    labels.forEach(function (l) {
      var x = l.right ? CX + LABEL_X : CX - LABEL_X;
      var tx = l.right ? x + 14 : x - 14, anchor = l.right ? "start" : "end";
      s.push('<path d="M' + l.a[0].toFixed(1) + " " + l.a[1].toFixed(1) + " L" + l.b[0].toFixed(1) + " " + l.b[1].toFixed(1) +
        " L" + x + " " + l.y.toFixed(1) + '" fill="none" stroke="var(--faint)" stroke-width="1.5" opacity="' + (l.past ? 0.5 : 1) + '" />');
      var e = l.e;
      s.push(text("ev-time" + (e.next ? " next" : "") + (l.past ? " past" : ""), tx, l.y - 16, anchor, esc(l.when)));
      l.lines.forEach(function (line, i) {
        s.push(text("ev-title" + (l.past ? " past" : ""), tx, l.y + 30 + i * LINE, anchor, esc(line)));
      });
    });

    // now: a hand from the hour numbers out across the band
    if (showNow) {
      s.push('<path d="M' + p(R_IN - 20, nowMin) + " L" + p(R_OUT + 34, nowMin) + '" stroke="var(--accent)" stroke-width="4" stroke-linecap="round" />');
      var d = xy(R_IN - 20, nowMin);
      s.push('<circle cx="' + d[0].toFixed(1) + '" cy="' + d[1].toFixed(1) + '" r="7" fill="var(--accent)" />');
    }

    // centre: which day, the time, the date and any all-day events
    if (measure("day", f.day.relative) <= centreWidth(-118, -100)) { s.push(text("day", CX, CY - 100, "middle", esc(f.day.relative))); }
    s.push(text("clock", CX, CY + 24, "middle", esc(wallClock())));
    var dateLine = f.day.label, dateRoom = centreWidth(50, 82);
    if (measure("date", dateLine) > dateRoom) { dateLine = dateLine.replace(/^[^,]*,\s*/, ""); }   // drop the weekday
    if (measure("date", dateLine) <= dateRoom) { s.push(text("date", CX, CY + 74, "middle", esc(dateLine))); }
    // The centre holds only the day, the time and the date (and a short note
    // when the day is empty). Titles never go in here: timed events are
    // labelled outside the ring, all-day ones open the Coming up row.
    if (!f.today.length && !f.next_up && f.window.panels.indexOf("today") >= 0) {
      var none = tr("none");
      if (measure("allday", none) <= centreWidth(100, 116)) { s.push(text("allday", CX, CY + 116, "middle", esc(none))); }
    }
    return '<svg viewBox="0 0 ' + W + " " + H + '" xmlns="http://www.w3.org/2000/svg">' + s.join("") + "</svg>";
  }

  function legendHtml(f) {
    var items = (f.calendars || []).map(function (c) {
      return '<span><i style="background:' + esc(tone(c.color)) + '"></i>' + esc(c.name) + "</span>";
    });
    if (f.weather) {
      items.push('<span><i class="rain"></i>' + tr("rain") + "</span>");
      items.push('<span><i class="day"></i>' + tr("daylight") + "</span>");
    }
    return items.join("");
  }

  // Coming up: one tile per day, right under the clock face.
  function upcomingHtml(f) {
    var tiles = f.coming_up.slice();
    var allDay = f.today.filter(function (e) { return e.all_day; });
    if (allDay.length) {
      // today's all-day events open the row, so the clock face stays clear
      tiles.unshift({ date: f.day.date, label: f.day.relative + " " + parseInt(f.day.date.slice(8), 10), today: true,
        title: allDay.map(function (e) { return e.title; }).join(", "), color: allDay[0].color });
    }
    if (!tiles.length) { return ""; }
    return '<div class="label">' + tr("coming") + '</div><div class="tiles">' + tiles.slice(0, 4).map(function (c) {
      var parts = String(c.label).split(" ");
      // count from today, not from the day shown: an evening window shows tomorrow
      var shownAhead = (f.window && f.window.day_offset) || 0;
      var days = Math.round((Date.parse(c.date) - Date.parse(f.day.date)) / 86400000) + shownAhead;
      var rel = c.today ? "" : days === 1 ? tr("tomorrow") : (days > 1 ? tr("inDays").replace("{d}", days) : "");
      return '<div class="tile" style="border-top-color:' + esc(tone(c.color)) + '">' +
        '<div class="wd">' + esc(parts[0]) + (rel ? '<span class="rel">' + esc(rel) + "</span>" : "") + '</div><div class="dn">' + esc(parts[1] || "") + "</div>" +
        '<div class="tt">' + esc(c.title) + "</div></div>";
    }).join("") + "</div>";
  }

  // --- the household column ----------------------------------------------------
  function messagesHtml(f) {
    if (!f.messages.length) { return ""; }
    return '<div class="label">' + tr("messages") + "</div>" + f.messages.slice(0, 2).map(function (m) {
      var meta = [];
      if (m.source) { meta.push(esc(m.source)); }
      if (m.created_at) { var d = localDate(m.created_at); meta.push(pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes())); }
      return '<div class="msg ' + esc(m.priority) + '">' +
        (meta.length ? '<div class="meta">' + meta.join("  ·  ") + "</div>" : "") +
        '<div class="txt">' + esc(m.text) + "</div></div>";
    }).join("");
  }

  function todoHtml(f) {
    if (!f.reminders.length) { return ""; }
    return '<div class="label">' + tr("todo") + "</div>" + f.reminders.slice(0, 3).map(function (r) {
      return '<div class="row' + (r.overdue ? " overdue" : "") + '"><span class="box"></span>' + esc(r.title) + "</div>";
    }).join("");
  }

  function weatherHtml(w) {
    if (!w) { return ""; }
    var wind = w.wind != null ? w.wind + " " + w.wind_unit
      : (w.gust != null ? tr("gusts") + " " + w.gust + " " + w.wind_unit : "");
    return '<div class="wx">' +
        '<div class="wx-icon">' + frameIcon(w.icon) + "</div>" +
        '<div class="wx-temp">' + w.now + "<sup>°</sup></div>" +
        '<div class="wx-side"><div class="wx-summary">' + esc(w.summary) + "</div></div>" +
      "</div>" +
      '<div class="wx-facts">' + tr("high") + "<b>" + w.high + "°</b>" + tr("low") + "<b>" + w.low + "°</b>" +
        tr("feels") + "<b>" + w.feels_like + "°</b>" + (wind ? esc(wind) : "") + "</div>";
  }

  function wearHtml(w) {
    if (!w) { return ""; }
    return '<div class="wear-icons">' + w.icons.map(frameIcon).join("") + "</div>" +
      '<div class="wear-text">' + esc(w.text) + "</div>";
  }

  function drawDial() {
    var html = dialSvg(feed);
    var el = $("dial");
    if (el._html !== html) { el._html = html; el.innerHTML = html; }
  }

  function render() {
    var f = feed;
    if (!f) { return; }
    lang = T[f.language] ? f.language : "en";
    document.documentElement.lang = lang;
    document.body.className = "theme-" + f.theme + (window.tizen ? " tv" : "");
    $("notice").className = "";
    showArt(f);

    drawDial();
    setPanel($("legend"), legendHtml(f));
    setPanel($("upcoming"), upcomingHtml(f));
    var msgs = messagesHtml(f), todo = todoHtml(f);
    setPanel($("messages"), msgs);
    setPanel($("todo"), todo);
    $("sidecol").className = msgs || todo ? "" : "quiet";
    setPanel($("weather"), weatherHtml(f.weather));
    setPanel($("wear"), wearHtml(f.wear));

    var a = $("alert");
    if (f.alert) {
      a.innerHTML = '<div class="label">' + tr("message") + '</div><div class="big">' + esc(f.alert.text) + "</div>" +
        (f.alert.source ? '<div class="src">' + esc(f.alert.source) + "</div>" : "");
      a.className = "on";
    } else {
      a.className = "";
    }
    tick();
  }

  // Runs often: the clock face (time, hand, countdown) and the "updated" label.
  function tick() {
    if (!feed) { return; }
    drawDial();
    var made = new Date(feed.generated_at);
    var local = new Date(made.getTime() + feed.utc_offset_minutes * 60000);
    var ageMin = (serverNow().getTime() - made.getTime()) / 60000;
    var label = $("updated");
    label.textContent = tr("updated") + " " + pad(local.getUTCHours()) + ":" + pad(local.getUTCMinutes());
    label.className = ageMin > (feed.stale_minutes || 30) ? "stale" : "";
  }

  // --- art between briefings, when this app shows it -------------------------
  // The picture comes with the TV token, so it is fetched and shown from memory (an <img src>
  // cannot send the token). Two layers cross-fade when the picture changes.
  var artId = null, artUrl = null, artFront = "art-a", artLoading = null;
  function artWanted(f) {
    return !preview && f && f.art_display === "app" && f.art && !f.alert && (f.mode === "ambient" || f.mode === "off");
  }
  var MATS = { white: 1, warm: 1, very_warm: 1, grey: 1, black: 1 };
  function artClass(f) {
    return MATS[f.art_mat] ? "on mat mat-" + f.art_mat : "on";
  }
  // Sizes a picture to the screen: on a mat, the mat is MAT_EDGE of the screen's height on the
  // tighter side, so a wide and a tall picture both get an even border and small pictures grow.
  // On a mat the window cut into it has a standard size, like a real frame's: one for landscape,
  // one for square and one for portrait pictures. Measured from Samsung's own Art Mode on the
  // Frame: the mat is about the same width on all four sides (MAT_EDGE of the screen height), a
  // little deeper at the bottom (MAT_LIFT), so the landscape window is slightly wider than 16:9
  // and a 16:9 picture loses a sliver at top and bottom. The picture fills its window, so the
  // frame does not change size from one picture to the next. Without a mat the whole picture
  // fills the screen.
  var MAT_EDGE = 0.06, MAT_LIFT = 0.004;
  function artLayout(box) {
    var img = box.getElementsByTagName("img")[0];
    var w = img.naturalWidth, h = img.naturalHeight;
    if (!w || !h) { return; }
    var W = window.innerWidth, H = window.innerHeight, bw = W, bh = H, top = 0;
    if (/(^| )mat( |$)/.test($("art").className)) {
      var m = H * MAT_EDGE, a = w / h;
      bh = Math.round(H - 2 * m);
      bw = a >= 1.2 ? Math.round(W - 2 * m) : Math.round(bh * (a > 0.85 ? 1 : 0.75));   // landscape, square or 3:4
      top = Math.round((H - bh) / 2 - H * MAT_LIFT);
    }
    box.style.width = bw + "px"; box.style.height = bh + "px";
    box.style.left = Math.round((W - bw) / 2) + "px"; box.style.top = top + "px";
  }
  function layoutAll() { artLayout($("art-a")); artLayout($("art-b")); }
  window.addEventListener("resize", layoutAll);
  function setArtClass(c) {
    if ($("art").className !== c) { $("art").className = c; layoutAll(); }
  }
  function showArt(f) {
    var on = artWanted(f);
    if (on && f.art.id !== artId && f.art.id !== artLoading) {
      var id = artLoading = f.art.id;
      fetch(backend + "/v1/art/" + encodeURIComponent(id) + "/file", { headers: { "Authorization": "Bearer " + token } })
        .then(function (r) { if (!r.ok) { throw new Error("HTTP " + r.status); } return r.blob(); })
        .then(function (blob) {
          if (artLoading !== id) { return; }
          var back = artFront === "art-a" ? "art-b" : "art-a";
          var url = URL.createObjectURL(blob), box = $(back), img = box.getElementsByTagName("img")[0], old = artUrl;
          img.onload = function () {
            if (artLoading !== id) { URL.revokeObjectURL(url); return; }   // a newer picture was asked for
            setArtClass(artWanted(feed) ? artClass(feed) : "");
            artLayout(box);
            box.className = "pic shown";
            $(artFront).className = "pic";
            artFront = back; artId = id; artUrl = url; artLoading = null;
            if (old) { setTimeout(function () { URL.revokeObjectURL(old); }, 1500); }
          };
          img.src = url;
        })
        .catch(function () { if (artLoading === id) { artLoading = null; } });   // tried again with the next feed
    }
    // Until the first picture has arrived the briefing stays, so the screen is never empty.
    setArtClass(on && artId ? artClass(f) : "");
  }

  function notice(title, hint) {
    $("notice").innerHTML = esc(title) + "<small>" + esc(hint) + "</small>";
    $("notice").className = "on";
  }

  // --- data ---------------------------------------------------------------
  function api(method, path) {
    return fetch(backend + path, {
      method: method, cache: "no-store",
      headers: { "Authorization": "Bearer " + token }
    }).then(function (r) {
      if (!r.ok) { throw new Error("HTTP " + r.status); }
      return r.json();
    });
  }

  function load() {
    if (!token) { notice(T.en.setup, T.en.setupHint); return; }
    var path = preview ? "/v1/preview" : "/v1/feed";
    if (hash.window) { path += "?window=" + encodeURIComponent(hash.window); }
    api("GET", path).then(function (f) {
      feed = f;
      fetchedAt = Date.now();
      skew = new Date(f.generated_at).getTime() - fetchedAt;
      if (!preview) { try { localStorage.setItem(CACHE_KEY, JSON.stringify(f)); } catch (e) { /* storage full or blocked */ } }
      render();
    }).catch(function () {
      // Keep showing the last good data; the label turns amber as it ages.
      if (feed) { tick(); } else { notice(tr("offline"), tr("offlineHint")); }
    });
  }

  if (!preview) {
    try {
      var saved = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (saved && Date.now() - new Date(saved.generated_at).getTime() < 6 * 3600000) { feed = saved; render(); }
    } catch (e) { /* no cache */ }
  }
  load();
  setInterval(load, preview ? 15000 : 60000);
  setInterval(tick, 10000);

  // --- remote control ------------------------------------------------------
  // Back: art for the rest of this window. OK: dismiss the top message.
  // Long press OK: hide briefings until tomorrow.
  function leave() {
    try { window.tizen.application.getCurrentApplication().exit(); } catch (e) { /* not on a TV */ }
  }
  function send(action) {
    return fetch(backend + "/v1/override", {
      method: "POST",
      headers: { "Authorization": "Bearer " + token, "Content-Type": "application/json" },
      body: JSON.stringify({ action: action })
    }).catch(function () { /* the controller still returns to art at the window's end */ });
  }
  var okDown = 0, okTimer = null;
  if (!preview) {
    document.addEventListener("keydown", function (e) {
      if (e.keyCode === 10009 || e.keyCode === 27) {          // Back (Esc in a browser)
        e.preventDefault();
        if (feed && feed.art_display === "app") {
          if (!artWanted(feed)) { send("art").then(load); }   // the app shows the art itself
        } else {
          send("art").then(leave);
        }
      } else if (e.keyCode === 13 && !okDown) {               // OK
        okDown = Date.now();
        okTimer = setTimeout(function () {
          okDown = -1;
          send("hide_today").then(feed && feed.art_display === "app" ? load : leave);
        }, 900);
      }
    });
    document.addEventListener("keyup", function (e) {
      if (e.keyCode !== 13) { return; }
      clearTimeout(okTimer);
      var short = okDown > 0;
      okDown = 0;
      var top = feed && (feed.alert || feed.messages[0]);
      if (short && top) {
        api("POST", "/v1/messages/" + encodeURIComponent(top.id) + "/dismiss").then(load, load);
      }
    });
  }
})();
