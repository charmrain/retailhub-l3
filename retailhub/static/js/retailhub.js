// Small enhancements shared by every page. Pages work without them: forms still submit and links still go.
(function () {
  "use strict";

  // Filters apply as soon as a dropdown changes.
  document.querySelectorAll("form[data-autosubmit] select").forEach(function (select) {
    select.addEventListener("change", function () { select.form.submit(); });
  });

  // Text in the page's language (Django's JavaScript catalog, loaded before this script).
  var t = window.gettext || function (text) { return text; };
  var fill = function (text, values) { return window.interpolate ? window.interpolate(text, values, true) : text; };

  // File pickers drawn as a dashed box (.dropzone): the chosen file's name under the box.
  document.querySelectorAll("[data-file-input]").forEach(function (input) {
    var shown = input.form && input.form.querySelector("[data-file-name]");
    if (!shown) return;
    input.addEventListener("change", function () {
      shown.textContent = input.files && input.files[0] ? input.files[0].name : t("No file selected");
    });
  });

  // Multi-selects (includes/multi_select.html, Cassandra's v11 design): "Select all" first, and a tick applies
  // straight away. RM follows Village: ticking villages leaves only their RMs in the RM list, and unticks the
  // others. The same text as scope.selection_text.
  var multis = document.querySelectorAll("details[data-multi]");
  var options = function (multi) {
    return Array.prototype.slice.call(multi.querySelectorAll("input[type=checkbox]:not([data-multi-all])"));
  };
  var ticked = function (multi) {
    return options(multi).filter(function (box) { return box.checked; }).map(function (box) { return box.value; });
  };
  var showTicks = function (multi) {
    var values = ticked(multi), all = multi.querySelector("[data-multi-all]");
    multi.querySelector("[data-multi-text]").textContent =
      !values.length ? t("All") : values.length <= 2 ? values.join(t(", ")) : fill(t("%(count)s selected"), { count: values.length });
    multi.classList.toggle("chosen", values.length > 0);
    if (all) {
      var shown = options(multi).filter(function (box) { return !box.closest("label").hidden; });
      var on = shown.filter(function (box) { return box.checked; }).length;
      all.checked = shown.length > 0 && on === shown.length;
      all.indeterminate = on > 0 && on < shown.length;
    }
  };
  var followVillages = function (form) {
    var villages = form.querySelector('details[data-multi="village"]');
    if (!villages) return;
    var chosen = ticked(villages);
    form.querySelectorAll("label[data-villages]").forEach(function (option) {
      var show = !chosen.length || option.dataset.villages.split(" ").some(function (village) { return chosen.indexOf(village) !== -1; });
      option.hidden = !show;
      if (!show) option.querySelector("input").checked = false;
    });
    form.querySelectorAll("details[data-multi]").forEach(showTicks);
  };
  multis.forEach(function (multi) {
    var form = multi.closest("form");
    var find = multi.querySelector("[data-multi-find]");
    var apply = function () {
      if (form.hasAttribute("data-autosubmit") && !form.dataset.sent) { form.dataset.sent = "1"; form.submit(); }
    };
    form.addEventListener("submit", function () { form.dataset.sent = "1"; });
    multi.addEventListener("toggle", function () {
      if (!multi.open) return;
      multis.forEach(function (other) { if (other !== multi) other.open = false; });
      var panel = multi.querySelector(".multi-panel");  // near the right edge (phones): open to the left
      panel.classList.remove("flip");
      if (panel.getBoundingClientRect().right > document.documentElement.clientWidth - 8) panel.classList.add("flip");
      if (find) find.focus();
    });
    multi.addEventListener("change", function (event) {
      if (event.target.type !== "checkbox") return;
      if (event.target.hasAttribute("data-multi-all")) {
        options(multi).forEach(function (box) { if (!box.closest("label").hidden) box.checked = event.target.checked; });
      }
      if (multi.dataset.multi === "village") followVillages(form); else showTicks(multi);
      apply();
    });
    multi.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { multi.open = false; multi.querySelector("summary").focus(); }
    });
    if (find) {
      var none = multi.querySelector("[data-multi-none]");
      find.addEventListener("keydown", function (event) { if (event.key === "Enter") event.preventDefault(); });
      find.addEventListener("input", function () {
        var term = find.value.trim().toLowerCase(), shown = 0;
        multi.querySelectorAll(".multi-options label:not(.all)").forEach(function (option) {
          var hit = option.textContent.toLowerCase().indexOf(term) !== -1;
          option.classList.toggle("miss", !hit);
          if (hit && !option.hidden) shown += 1;
        });
        none.hidden = shown !== 0;
      });
    }
    showTicks(multi);
  });
  document.addEventListener("click", function (event) {
    multis.forEach(function (multi) { if (multi.open && !multi.contains(event.target)) multi.open = false; });
  });

  // Period picker (includes/week_switch.html): a month at a time, one row per ISO week, grouped into the
  // collection periods (two weeks from the anchor, as apps/stores/weeks.py); a row opens its period with the
  // page's other filters kept (the same as the server's links). The date box stays as well.
  document.querySelectorAll("details[data-week-pick]").forEach(function (pick) {
    var box = pick.querySelector("[data-week-calendar]");
    var day = function (text) { var p = text.split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); };
    var iso = function (d) { return d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2); };
    var addDays = function (d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); };
    var monday = function (d) { return addDays(d, -((d.getDay() + 6) % 7)); };
    var weekNumber = function (d) {  // ISO 8601: the week that holds the Thursday
      var thursday = addDays(monday(d), 3);
      return Math.floor(Math.round((thursday - new Date(thursday.getFullYear(), 0, 1)) / 864e5) / 7) + 1;
    };
    var link = function (d) {
      var url = new URL(window.location.href);
      url.searchParams.set("week", iso(d));
      url.searchParams.delete("job");
      url.hash = "";
      return url.pathname + url.search;
    };
    var selected = box.dataset.week, thisWeek = box.dataset.thisWeek;
    var periodWeeks = +box.dataset.periodWeeks || 1, anchor = day(box.dataset.anchor || selected);
    var periodOf = function (d) {
      var weeksIn = Math.round((monday(d) - anchor) / 864e5 / 7) % periodWeeks;
      return addDays(monday(d), -7 * ((weeksIn + periodWeeks) % periodWeeks));
    };
    var shown = day(selected); shown.setDate(1);
    var MONTHS = [t("January"), t("February"), t("March"), t("April"), t("May"), t("June"), t("July"), t("August"),
                  t("September"), t("October"), t("November"), t("December")];
    var el = function (tag, className, text) {
      var node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    var draw = function () {
      box.textContent = "";
      var head = el("div", "cal-head");
      [["«", -12, t("Previous year")], ["‹", -1, t("Previous month")]].forEach(function (b) { head.appendChild(step(b)); });
      head.appendChild(el("b", "", fill(t("%(month)s %(year)s"), { month: MONTHS[shown.getMonth()], year: shown.getFullYear() })));
      [["›", 1, t("Next month")], ["»", 12, t("Next year")]].forEach(function (b) { head.appendChild(step(b)); });
      box.appendChild(head);
      var names = el("div", "cal-row days");
      [t("Wk"), t("Mo"), t("Tu"), t("We"), t("Th"), t("Fr"), t("Sa"), t("Su")].forEach(function (n) { names.appendChild(el("span", "", n)); });
      box.appendChild(names);
      var last = new Date(shown.getFullYear(), shown.getMonth() + 1, 0);
      for (var start = monday(shown); start <= last; start = addDays(start, 7)) {
        var period = periodOf(start);
        var row = el("a", "cal-row");
        row.href = link(period);
        row.dataset.period = iso(period);
        row.title = iso(period) + " ~ " + iso(addDays(period, periodWeeks * 7 - 1));
        if (iso(start) === iso(period)) row.classList.add("first");
        if (iso(period) === selected) { row.classList.add("selected"); row.setAttribute("aria-current", "true"); }
        if (iso(period) === thisWeek) row.classList.add("now");
        row.appendChild(el("span", "wk", "W" + ("0" + weekNumber(start)).slice(-2)));
        for (var i = 0; i < 7; i += 1) {
          var d = addDays(start, i);
          row.appendChild(el("span", d.getMonth() === shown.getMonth() ? "" : "other", String(d.getDate())));
        }
        box.appendChild(row);
      }
      var foot = el("div", "cal-foot");
      var back = el("a", "", t("This period"));
      back.href = link(day(thisWeek));
      foot.appendChild(back);
      box.appendChild(foot);
    };
    var step = function (b) {
      var button = el("button", "", b[0]);
      button.type = "button";
      button.title = b[2];
      button.setAttribute("aria-label", b[2]);
      button.addEventListener("click", function () { shown = new Date(shown.getFullYear(), shown.getMonth() + b[1], 1); draw(); });
      return button;
    };
    draw();
    // Hovering one week of a period lights up the whole period.
    box.addEventListener("mouseover", function (event) {
      var row = event.target.closest && event.target.closest("a.cal-row");
      box.querySelectorAll("a.cal-row").forEach(function (other) {
        other.classList.toggle("lit", !!row && other.dataset.period === row.dataset.period);
      });
    });
    box.addEventListener("mouseleave", function () {
      box.querySelectorAll("a.cal-row.lit").forEach(function (other) { other.classList.remove("lit"); });
    });
    pick.addEventListener("toggle", function () {
      if (!pick.open) return;
      shown = day(selected); shown.setDate(1); draw();
      var bar = pick.parentNode.getBoundingClientRect();  // the switch sits left on narrow pages: open to the right
      pick.querySelector(".week-panel").classList.toggle("left", bar.left + bar.width / 2 < document.documentElement.clientWidth / 2);
    });
    pick.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { pick.open = false; pick.querySelector("summary").focus(); }
    });
    // composedPath, not contains(): the month buttons redraw the calendar, so the clicked one is gone by now.
    document.addEventListener("click", function (event) { if (pick.open && event.composedPath().indexOf(pick) === -1) pick.open = false; });
  });

  // Messages: dismiss on click; confirmations fade on their own.
  document.querySelectorAll(".toasts li").forEach(function (item) {
    var close = function () { item.classList.add("hide"); setTimeout(function () { item.remove(); }, 300); };
    item.querySelector("button").addEventListener("click", close);
    if (item.classList.contains("success")) setTimeout(close, 5000);
  });

  // Actions that take something away (disabling a template) ask first.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  // Long-running actions (POP generation, admin jobs): one click only, and show that it is working.
  document.querySelectorAll("form[data-busy]").forEach(function (form) {
    var button = null, label = "";
    form.addEventListener("submit", function (event) {
      if (form.dataset.sent) { event.preventDefault(); return; }
      form.dataset.sent = "1";
      button = event.submitter || form.querySelector("button[type=submit]");
      if (button) { label = button.textContent; button.textContent = form.dataset.busy; button.setAttribute("aria-busy", "true"); }
    });
    // Coming back with the browser's Back button shows the page as it was left: make the button usable again.
    window.addEventListener("pageshow", function (event) {
      if (!event.persisted || !form.dataset.sent) return;
      delete form.dataset.sent;
      if (button) { button.textContent = label; button.removeAttribute("aria-busy"); }
    });
  });

  // Brand boxes the server applies (Offer Overview: its counts and batch confirm follow the search): what is typed
  // applies after a short pause, as the other pages' boxes do, and the box keeps the focus.
  document.querySelectorAll("input[data-search-apply]").forEach(function (box) {
    var form = box.form, timer = null;
    var apply = function () {
      if (form.dataset.sent) return;
      form.dataset.sent = "1";
      try { sessionStorage.setItem("search-focus", window.location.pathname); } catch (error) { /* private mode */ }
      form.submit();
    };
    box.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(apply, 600); });
    box.addEventListener("keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); clearTimeout(timer); apply(); }
    });
    try {
      if (sessionStorage.getItem("search-focus") === window.location.pathname) {
        sessionStorage.removeItem("search-focus");
        box.focus();
        box.setSelectionRange(box.value.length, box.value.length);
      }
    } catch (error) { /* private mode */ }
  });

  // Overview: narrow the table while typing a brand; the export link follows, so it exports what is shown.
  var search = document.querySelector("[data-live-filter]");
  if (search) {
    var rows = document.querySelectorAll(search.dataset.liveFilter + " tbody tr[data-brand]");
    var none = document.querySelector(search.dataset.liveFilter + " tbody tr.no-match");
    var exportLink = document.querySelector("a[data-export]");
    search.addEventListener("input", function () {
      var term = search.value.trim().toLowerCase();
      var shown = 0;
      rows.forEach(function (row) {
        var hit = !term || row.dataset.brand.indexOf(term) !== -1;
        row.hidden = !hit;
        if (hit) shown += 1;
      });
      if (none) none.hidden = shown !== 0;
      document.querySelectorAll("[data-shown]").forEach(function (count) { count.textContent = shown; });
      if (exportLink) {
        var url = new URL(exportLink.href);
        if (term) url.searchParams.set("search", search.value.trim()); else url.searchParams.delete("search");
        exportLink.href = url.toString();
      }
    });
  }

  // Tables whose rows open a page (Brand Logo): a click anywhere on the row; the link in it works without the script.
  document.querySelectorAll("tr[data-href]").forEach(function (row) {
    row.addEventListener("click", function (event) {
      if (event.target.closest("a, button, input, label") || String(window.getSelection())) return;
      window.location.href = row.dataset.href;
    });
  });

  // The copy as the POP lays it out, for the preview in the Edit copy dialog. Splits the copy into items the
  // way apps/pop/pairs.py does: keep the two in step.
  var CN_HEADING = /^(.+?)：\s*(.+)$/, EN_HEADING = /^([^:]+):\s*(.+)$/;
  var ITEM_SEPARATOR = /[,，;；]/, THOUSANDS = /^[0-9０-９]{3}(?![0-9０-９])/;
  var trimEnd = function (text, chars) {
    while (text && chars.indexOf(text.slice(-1)) >= 0) text = text.slice(0, -1);
    return text;
  };
  // Same top-level punctuation as pairs.item_separator_positions; keep brackets and 10,500 intact.
  var splitOutside = function (text) {
    var items = [], start = 0, depth = 0;
    for (var i = 0; i < text.length; i += 1) {
      var c = text.charAt(i);
      if ("（(【[".includes(c)) depth += 1;
      else if ("）)】]".includes(c)) depth = Math.max(0, depth - 1);
      else if (!depth && ITEM_SEPARATOR.test(c)) {
        if ((c === "," || c === "，") && /[0-9０-９]/.test(text.charAt(i - 1)) && THOUSANDS.test(text.slice(i + 1))) continue;
        items.push(text.slice(start, i));
        start = i + 1;
      }
    }
    items.push(text.slice(start));
    return items.filter(function (item) { return item.trim(); });
  };
  // A bracketed item, or the bracketed end of an offer, is a note under the offer (pairs._cn_offers);
  // a scope's own brackets stay (精选商品（仅…系列）). Offer kinds as textfit.offer_kind.
  var NOTE = /^[（(【\[].*[）)】\]]$/, TRAILING_NOTE = /^(.*\S)\s*([（(][^（）()]*[）)])$/;
  var SCOPE_LINE = /^(?:精选商品|正价商品|指定商品|部分商品|精选[^，,；;：:（(\s]*?商品)\s*(?:[（(][^）)]*[）)])?$/;
  var OFFER = [/折起|低至|^\D*\d+(?:\.\d+)?折$|\d+(?:\.\d+)?折?\s*[-–~至]\s*\d+(?:\.\d+)?折/, /\d+\s*件[^，,]*?折|满\s*\d+\s*件/,
               /满.*减|立减/, /送|赠/, /满.*折/];
  var isOffer = function (text) { return OFFER.some(function (pattern) { return pattern.test(text.trim()); }); };
  var cnOffers = function (text) {
    var offers = [];
    splitOutside(text).forEach(function (item) {
      item = item.trim();
      var note = item.match(TRAILING_NOTE);
      if (NOTE.test(item) && offers.length) offers[offers.length - 1][1].push(item);
      else if (note && !SCOPE_LINE.test(item) && isOffer(note[1])) offers.push([note[1].trim(), [note[2]]]);
      else offers.push([item, []]);
    });
    return offers;
  };
  var enOffers = function (text) {
    var offers = [];
    splitOutside(text).forEach(function (item) {
      item = item.trim();
      if (NOTE.test(item) && offers.length) offers[offers.length - 1] += " " + item;
      else offers.push(item);
    });
    return offers;
  };
  var popPairs = function (cn, en) {
    cn = trimEnd(cn.trim(), "。."); en = trimEnd(en.trim(), ".");
    var pairs = [], cnHead = cn.match(CN_HEADING), enHead = en.match(EN_HEADING);
    if (cnHead && enHead) { pairs.push([cnHead[1], enHead[1]]); cn = cnHead[2]; en = enHead[2]; }
    var cnItems = cnOffers(cn), enItems = enOffers(en);
    if (cnItems.length === enItems.length) {
      cnItems.forEach(function (item, i) {
        pairs.push([item[0], enItems[i]]);
        item[1].forEach(function (note) { pairs.push([note, ""]); });
      });
    } else pairs.push([cn, en]);
    return { pairs: pairs, cnCount: cnItems.length, enCount: enItems.length };
  };

  // Offer Overview: "Edit" opens one dialog for the row (Cassandra's v11 design): the POP preview on the
  // left follows the copy as it is typed, the copy on the right. Saving puts the copy into the row's form and
  // sends it; closing with changes asks first. Nothing else on the page needs confirming (v0.43).
  var dialog = document.getElementById("copy-dialog");
  if (dialog) {
    var dialogCn = dialog.querySelector("[data-dialog-cn]"), dialogEn = dialog.querySelector("[data-dialog-en]");
    var dialogPromote = dialog.querySelector("[data-dialog-promote]"), dialogSave = dialog.querySelector("[data-dialog-save]");
    var dialogPreview = dialog.querySelector("[data-dialog-preview]"), dialogWarn = dialog.querySelector("[data-dialog-warn]");
    var feedback = dialog.querySelector("[data-dialog-feedback]"), category = dialog.querySelector("[data-dialog-category]");
    var editNote = dialog.querySelector("[data-dialog-note]");
    var dialogUnsaved = dialog.querySelector("[data-dialog-unsaved]");
    var saveError = dialog.querySelector("[data-dialog-save-error]"), saveMessage = dialog.querySelector("[data-dialog-save-message]");
    var latestLink = dialog.querySelector("[data-dialog-latest]"), conflictHint = dialog.querySelector("[data-dialog-conflict-hint]");
    var requestFailed = dialog.querySelector("[data-dialog-request-failed]");
    var editing = null, opened = "", saving = false, stale = false;
    var resetSaveError = function () {
      saveError.hidden = latestLink.hidden = conflictHint.hidden = requestFailed.hidden = true;
      latestLink.removeAttribute("href");
    };
    var updateSaveControls = function () {
      dialogCn.readOnly = dialogEn.readOnly = dialogPromote.disabled = category.disabled = editNote.readOnly = saving;
      dialogSave.disabled = saving || stale;
    };
    var current = function () { return [dialogCn.value, dialogEn.value, dialogPromote.checked, category.value, editNote.value].join("\u0001"); };
    var drawPreview = function () {
      var cn = dialogCn.value, en = dialogEn.value, split = popPairs(cn, en);
      var mismatch = cn.trim() && en.trim() && split.cnCount !== split.enCount;
      dialogPreview.textContent = "";
      dialogPreview.classList.toggle("whole", !!mismatch);
      if (!cn.trim() && !en.trim()) split.pairs = [];
      split.pairs.forEach(function (pair) {
        var line = document.createElement("div"), cnLine = document.createElement("span"), enLine = document.createElement("span");
        line.className = "pair"; cnLine.className = "cn"; enLine.className = "en";
        cnLine.textContent = pair[0]; enLine.textContent = pair[1];
        line.append(cnLine, enLine);
        dialogPreview.append(line);
      });
      if (!split.pairs.length) {
        var none = document.createElement("span");
        none.className = "none"; none.textContent = t("(No copy: saving it empty makes it no offer this period)");
        dialogPreview.append(none);
      }
      dialogWarn.hidden = !mismatch;
      dialogWarn.textContent = mismatch ? fill(t("%(cn)s Chinese items but %(en)s English ones: the POP lays the copy out as one block. Split both with commas into items that match one to one."), { cn: split.cnCount, en: split.enCount }) : "";
      dialogUnsaved.hidden = current() === opened;
    };
    document.querySelectorAll("[data-edit-copy]").forEach(function (button) {
      button.addEventListener("click", function () {
        editing = document.getElementById("review-" + button.dataset.editCopy);
        if (!editing) return;
        stale = false;
        resetSaveError();
        updateSaveControls();
        dialog.querySelector("[data-dialog-brand]").value = button.dataset.brand;
        dialogCn.value = editing.elements.text_cn.value;
        dialogEn.value = editing.elements.text_en.value;
        category.value = editNote.value = "";
        feedback.open = false;
        dialogPromote.checked = editing.elements.promote.checked;
        opened = current();
        drawPreview();
        dialog.showModal();
        dialogCn.focus();
      });
    });
    [dialogCn, dialogEn, dialogPromote, category, editNote].forEach(function (field) {
      field.addEventListener("input", drawPreview);
      field.addEventListener("change", drawPreview);
    });
    var save = async function () {
      if (!editing || saving || stale) return;
      resetSaveError();
      if (!window.fetch || !window.FormData) {
        editing.elements.text_cn.value = dialogCn.value;
        editing.elements.text_en.value = dialogEn.value;
        editing.elements.promote.checked = dialogPromote.checked;
        editing.elements.edit_category.value = category.value;
        editing.elements.edit_note.value = editNote.value;
        editing.requestSubmit();
        return;
      }
      var payload = new FormData(editing);
      payload.set("text_cn", dialogCn.value);
      payload.set("text_en", dialogEn.value);
      payload.set("edit_category", category.value);
      payload.set("edit_note", editNote.value);
      if (dialogPromote.checked) payload.set("promote", "on");
      else payload.delete("promote");
      saving = true;
      updateSaveControls();
      try {
        var response = await window.fetch(editing.action, {
          method: "POST", body: payload, headers: { Accept: "application/json" },
        });
        var result = await response.json();
        if (response.ok && result.redirect) {
          var here = new URL(window.location.href), target = new URL(result.redirect, here);
          dialog.close();
          // A redirect to another row on the same overview can be a fragment-only navigation.
          // Reload so the list and its edit forms reflect the saved Master Offer.
          if (target.origin === here.origin && target.pathname === here.pathname && target.search === here.search) {
            if (target.hash !== here.hash) window.history.replaceState(window.history.state, "", target.href);
            window.location.reload();
          } else window.location.assign(result.redirect);
          return;
        }
        if (response.status === 409 && result.code === "upstream_conflict") {
          stale = true;
          latestLink.href = result.latest_url;
          latestLink.hidden = conflictHint.hidden = false;
        }
        if (result.message) {
          saveMessage.textContent = result.message;
          saveError.hidden = false;
        } else requestFailed.hidden = false;
      } catch (error) {
        // A network failure or expired session must not discard what the user typed.
        requestFailed.hidden = false;
      } finally {
        saving = false;
        updateSaveControls();
      }
    };
    var leave = function () {
      if (saving) return;
      if (current() !== opened && !window.confirm(t("Discard unsaved changes?"))) return;
      dialog.close();
    };
    dialogSave.addEventListener("click", save);
    dialog.querySelector("[data-dialog-cancel]").addEventListener("click", leave);
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); leave(); });  // Esc
    dialog.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); save(); }
    });
  }
})();
