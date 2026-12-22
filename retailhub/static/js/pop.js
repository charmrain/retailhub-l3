// The POP page (templates/pop/index.html), the template upload page (templates/pop/upload.html) and
// a template's trial page (templates/pop/check.html).
// Without this script both still work: forms post, the page refreshes itself while something runs.
(function () {
  "use strict";

  // Text in the page's language (Django's JavaScript catalog, loaded before this script).
  var t = window.gettext || function (text) { return text; };
  var fill = function (text, values) { return window.interpolate ? window.interpolate(text, values, true) : text; };
  var $ = function (selector, root) { return (root || document).querySelector(selector); };
  var $$ = function (selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); };
  var csrf = function (form) { var input = form.querySelector("input[name=csrfmiddlewaretoken]"); return input ? input.value : ""; };

  // Ask the server again and again (every `every` ms) until done(data) says to stop; a failed request
  // is tried again a little later.
  var poll = function (url, every, done) {
    var tries = 0;
    var ask = function () {
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store" })
        .then(function (response) { if (!response.ok) throw new Error(response.status); return response.json(); })
        .then(function (data) { tries = 0; if (!done(data)) setTimeout(ask, every); })
        .catch(function () { tries += 1; if (tries < 20) setTimeout(ask, every * Math.min(tries + 1, 5)); });
    };
    ask();
  };

  var post = function (form) {
    return fetch(form.action, {
      method: "POST", body: new FormData(form), credentials: "same-origin",
      headers: { Accept: "application/json", "X-CSRFToken": csrf(form) },
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) throw new Error(data.error || t("Something went wrong: please reload the page and try again"));
        return data;
      });
    });
  };

  var timeLeft = function (seconds) {
    if (seconds === null || seconds === undefined) return "";
    if (seconds < 10) return t("Almost done");
    if (seconds < 60) return fill(t("About %(seconds)s s left"), { seconds: Math.round(seconds / 5) * 5 });
    var minutes = Math.floor(seconds / 60), rest = Math.round((seconds % 60) / 10) * 10;
    return rest ? fill(t("About %(minutes)s min %(seconds)s s left"), { minutes: minutes, seconds: rest })
                : fill(t("About %(minutes)s min left"), { minutes: minutes });
  };

  // ---------- One viewer for every preview: as big as fits, arrows through its set, click for full size ----------
  // Anything with data-zoom (a picture's address) opens it; the set is everything with the same
  // data-zoom-group that is shown (cards follow the search and the filter). data-zoom-open opens a set.
  var lightbox = document.getElementById("lightbox");
  var zoomSet = function (group) {
    return $$("[data-zoom-group]").filter(function (el) {
      return el.dataset.zoomGroup === group && el.dataset.zoom && !el.closest(".card[hidden]");
    }).map(function (el) {
      var card = el.closest(".card[data-lease]");
      var pending = card && $("[data-size-pending]", card);
      var title = el.dataset.zoomTitle || "";
      var sketch = card && $("[data-card-sketch]", card);
      if (sketch && !sketch.hidden) title += " · " + sketch.textContent;
      if (pending && !pending.hidden) title += " · " + pending.textContent;
      return { src: el.dataset.zoom, title: title, edit: card && $("[data-edit-pop]", card) };
    });
  };
  var openZoom = null;
  if (lightbox && lightbox.showModal) {
    var lbStage = $("[data-lb-stage]", lightbox), lbPicture = $("[data-lb-image]", lightbox), lbStrip = $("[data-lb-strip]", lightbox);
    var lbPrev = $("[data-lb-prev]", lightbox), lbNext = $("[data-lb-next]", lightbox);
    var lbItems = [], lbAt = 0;
    var lbEdit = $("[data-lb-edit]", lightbox);
    lbEdit.addEventListener("click", function () {
      var edit = lbItems[lbAt].edit;
      if (edit) { lightbox.close(); edit.click(); }
    });
    var lbShow = function (index) {
      lbAt = (index + lbItems.length) % lbItems.length;
      lbStage.classList.remove("actual");
      lbPicture.src = lbItems[lbAt].src;
      lbPicture.alt = lbItems[lbAt].title;
      lbEdit.hidden = !lbItems[lbAt].edit;
      $("[data-lb-title]", lightbox).textContent = lbItems[lbAt].title;
      $("[data-lb-count]", lightbox).textContent = lbItems.length > 1 ? (lbAt + 1) + " / " + lbItems.length : "";
      $$("button", lbStrip).forEach(function (button, n) { button.setAttribute("aria-current", String(n === lbAt)); });
      var current = lbStrip.children[lbAt];
      if (current) current.scrollIntoView({ block: "nearest", inline: "center" });
    };
    openZoom = function (list, index) {
      if (!list.length) return;
      lbItems = list;
      lbStrip.textContent = "";
      if (lbItems.length > 1) {
        lbItems.forEach(function (item, n) {
          var button = document.createElement("button");
          button.type = "button";
          button.setAttribute("aria-label", item.title);
          var image = document.createElement("img");
          image.src = item.src;
          image.alt = "";
          image.loading = "lazy";
          button.appendChild(image);
          button.addEventListener("click", function () { lbShow(n); });
          lbStrip.appendChild(button);
        });
      }
      lbPrev.hidden = lbNext.hidden = lbItems.length < 2;
      if (!lightbox.open) lightbox.showModal();
      lbShow(index || 0);
    };
    lbPrev.addEventListener("click", function () { lbShow(lbAt - 1); });
    lbNext.addEventListener("click", function () { lbShow(lbAt + 1); });
    $("[data-lb-close]", lightbox).addEventListener("click", function () { lightbox.close(); });
    // A click on the picture: full size (scroll around in it) and back; on the dark around it: close.
    lbPicture.addEventListener("click", function (event) {
      var rect = lbPicture.getBoundingClientRect();
      var x = (event.clientX - rect.left) / rect.width, y = (event.clientY - rect.top) / rect.height;
      var actual = lbStage.classList.toggle("actual");
      if (actual) {  // keep the clicked spot in view
        lbStage.scrollLeft = x * lbPicture.offsetWidth - lbStage.clientWidth / 2;
        lbStage.scrollTop = y * lbPicture.offsetHeight - lbStage.clientHeight / 2;
      }
    });
    lightbox.addEventListener("click", function (event) { if (event.target === lightbox || event.target === lbStage) lightbox.close(); });
    lightbox.addEventListener("keydown", function (event) {
      if (event.key === "ArrowLeft") { event.preventDefault(); lbShow(lbAt - 1); }
      if (event.key === "ArrowRight") { event.preventDefault(); lbShow(lbAt + 1); }
    });
    var lbTouchX = null;  // phones: swipe to the next or previous page
    lbStage.addEventListener("touchstart", function (event) { lbTouchX = event.touches.length === 1 ? event.touches[0].clientX : null; }, { passive: true });
    lbStage.addEventListener("touchend", function (event) {
      if (lbTouchX === null || lbStage.classList.contains("actual") || lbItems.length < 2) return;
      var dx = event.changedTouches[0].clientX - lbTouchX;
      if (Math.abs(dx) > 50) lbShow(dx < 0 ? lbAt + 1 : lbAt - 1);
      lbTouchX = null;
    });
    lightbox.addEventListener("close", function () { lbPicture.removeAttribute("src"); });

    document.addEventListener("click", function (event) {
      var target = event.target.closest && event.target.closest("[data-zoom], [data-zoom-open], .tile.selected .pick");
      if (!target || lightbox.contains(target)) return;
      if (target.matches(".tile.selected .pick")) {  // picked already: clicking it again zooms
        target = $(".zoom-btn", target.parentNode);
        if (!target || !target.dataset.zoom) return;
      }
      event.preventDefault();
      if (target.hasAttribute("data-zoom-open")) {
        openZoom(zoomSet(target.dataset.zoomOpen), +target.dataset.zoomStart || 0);
        return;
      }
      if (!target.dataset.zoom) return;
      var set = zoomSet(target.dataset.zoomGroup);
      var index = set.map(function (item) { return item.src; }).indexOf(target.dataset.zoom);
      openZoom(set, Math.max(index, 0));
    });
  }

  // ---------- Brands: search while typing, filter buttons ----------
  var cards = $$(".card[data-lease]");
  var byLease = {};
  cards.forEach(function (card) { byLease[card.dataset.lease] = card; });
  var search = $("[data-card-search]");
  var chips = $$(".chips button[data-filter]");
  var none = $("[data-no-cards]");
  var filter = "all";
  var matches = function (card) {
    var kind = card.dataset.kind, flags = card.dataset.flags ? card.dataset.flags.split(" ") : [];
    if (filter === "included") return kind === "included";
    if (filter === "skipped") return kind === "skipped";
    if (filter === "flag") return kind === "included" && flags.length > 0;
    if (filter === "logo") return flags.indexOf("logo") !== -1;
    return true;
  };
  var applyFilter = function () {
    var term = search ? search.value.trim().toLowerCase() : "", shown = 0;
    cards.forEach(function (card) {
      var show = matches(card) && (!term || card.dataset.search.indexOf(term) !== -1);
      card.hidden = !show;
      if (show) shown += 1;
    });
    if (none) none.hidden = shown !== 0 || !cards.length;
  };
  var pick = function (name) {
    filter = name;
    chips.forEach(function (chip) { chip.setAttribute("aria-pressed", String(chip.dataset.filter === name)); });
    applyFilter();
  };
  chips.forEach(function (chip) { chip.addEventListener("click", function () { pick(chip.dataset.filter); }); });
  $$("[data-pick-filter]").forEach(function (link) { link.addEventListener("click", function () { pick(link.dataset.pickFilter); }); });
  if (search) {
    search.addEventListener("input", applyFilter);
    search.addEventListener("keydown", function (event) { if (event.key === "Escape") { search.value = ""; applyFilter(); } });
  }
  var recount = function () {
    var flagged = 0, logo = 0;
    cards.forEach(function (card) {
      if (card.dataset.kind !== "included") return;
      var flags = card.dataset.flags ? card.dataset.flags.split(" ") : [];
      if (flags.length) flagged += 1;
      if (flags.indexOf("logo") !== -1) logo += 1;
    });
    var f = $("[data-flag-count]"), l = $("[data-logo-count]");
    if (f) f.textContent = flagged;
    if (l) l.textContent = logo;
  };

  // A card gets its page's marks, then its picture once that is drawn.
  var updateCard = function (lease, item) {
    var card = byLease[lease];
    if (!card) return;
    var pending = $("[data-size-pending]", card), edit = $("[data-edit-pop]", card);
    if (pending && edit) pending.hidden = Number(edit.dataset.logoPercent) === item.logo_percent;
    card.dataset.flags = item.flags.map(function (flag) { return flag[0]; }).join(" ");
    var badges = $("[data-badges]", card);
    badges.textContent = "";
    item.flags.forEach(function (flag) {
      var badge = document.createElement("span");
      badge.className = "badge " + (flag[0] === "changed" ? "bad" : "warn");
      badge.dataset.flag = flag[0];
      badge.textContent = flag[1];
      badges.appendChild(badge);
    });
    var sheet = $(".sheet", card);
    if (item.picture && sheet.dataset.zoom !== item.picture && sheet.dataset.request !== item.picture) {
      loadCardPicture(card, item.picture, 0);
    }
  };

  // Image requests outlive the final status poll. Retry transient failures here, not in polling,
  // and never let a late response from an older job replace the current job's preview.
  var loadCardPicture = function (card, picture, attempt) {
    var sheet = $(".sheet", card), image = document.createElement("img");
    image.alt = "";
    sheet.dataset.request = picture;
    sheet._popImage = image;
    var current = function () { return sheet._popImage === image && sheet.dataset.request === picture; };
    image.addEventListener("load", function () {
      if (!current()) return;
      sheet.textContent = "";
      sheet.appendChild(image);
      sheet.dataset.zoom = picture;
      sheet.setAttribute("aria-label", fill(t("Enlarge %(brand)s"), { brand: $(".meta b", card).textContent }));
      card.classList.add("arrived");
    });
    image.addEventListener("error", function () {
      if (!current() || attempt >= 3) return;
      setTimeout(function () {
        if (current()) loadCardPicture(card, picture, attempt + 1);
      }, 1500 * (attempt + 1));
    });
    // Handlers must be installed before starting the request (including cached images).
    image.src = picture + (attempt ? (picture.indexOf("?") === -1 ? "?" : "&") + "retry=" + attempt : "");
  };

  // Returning to a finished deck has no status poll. Retry a transient failure of
  // its lazy image too, including errors that happened before this script ran.
  cards.forEach(function (card) {
    var sheet = $(".sheet", card), image = sheet && $("img", sheet);
    if (!image || !sheet.dataset.zoom) return;
    var picture = sheet.dataset.zoom;
    var retryInitial = function () {
      if (sheet.dataset.zoom !== picture || $("img", sheet) !== image) return;
      delete sheet.dataset.zoom;
      sheet.textContent = $(".meta b", card).textContent;
      loadCardPicture(card, picture, 1);
    };
    image.addEventListener("error", retryInitial);
    if (image.complete && !image.naturalWidth) retryInitial();
  });

  // ---------- Generating: the button becomes the progress bar ----------
  var run = $("[data-run]");
  if (run) {
    var form = $("[data-generate]", run);
    var box = $("[data-progress]", run);
    var bar = box && $(".progress", box);
    var retry = box && $("[data-progress-retry]", box);
    var show = function (data) {
      if (run.dataset.job !== String(data.id)) {
        run.dataset.job = String(data.id);
        cards.forEach(function (card) {
          if (card.dataset.kind !== "included") return;
          var sheet = $(".sheet", card);
          var sketch = $("[data-card-sketch]", card);
          if (sketch) sketch.hidden = true;
          sheet.textContent = "";
          var placeholder = document.createElement("span"), brand = document.createElement("b");
          placeholder.className = "ph";
          placeholder.setAttribute("aria-hidden", "true");
          brand.textContent = $(".meta b", card).textContent;
          placeholder.appendChild(brand);
          var waiting = document.createElement("small");
          waiting.textContent = t("Preview on its way");
          placeholder.appendChild(waiting);
          sheet.appendChild(placeholder);
          delete sheet.dataset.zoom;
          sheet.dataset.request = "";
          sheet._popImage = null;
          card.classList.remove("arrived");
          card.dataset.flags = "";
          $("[data-badges]", card).textContent = "";
        });
      }
      var caption = $("[data-preview-job]");
      if (caption) caption.textContent = data.preview_caption || "";
      var running = data.status === "running";
      box.hidden = false;
      form.hidden = running;
      box.classList.toggle("failed", data.status === "failed" || data.status === "interrupted");
      box.classList.toggle("done", data.status === "done");
      box.classList.toggle("needs-review", !!data.needs_review);
      var review = $("[data-review-warning]", box);
      if (review) {
        review.hidden = !data.needs_review;
        $("[data-review-message]", review).textContent = data.review_warning || "";
        var pages = $("[data-review-pages]", review);
        pages.textContent = "";
        (data.review_pages || []).forEach(function (row) {
          var item = document.createElement("li");
          item.textContent = row.label;
          pages.appendChild(item);
        });
      }
      $("[data-progress-text]", box).textContent = data.text;
      $("[data-progress-left]", box).textContent = running ? timeLeft(data.seconds_left) : (data.status === "done" ? "100%" : "");
      bar.setAttribute("aria-valuenow", data.percent);
      $("span", bar).style.width = data.percent + "%";
      var download = $("[data-progress-download]", box);
      download.hidden = !data.file_ready;
      if (data.download_label) download.textContent = data.download_label;
      if (data.download_url) download.href = data.download_url;
      retry.hidden = running || data.status === "done";
      retry.action = data.retry_url;
      Object.keys(data.items || {}).forEach(function (lease) { updateCard(lease, data.items[lease]); });
      recount();
      applyFilter();
    };
    var follow = function (url) {
      poll(url, 1500, function (data) { show(data); return data.status !== "running"; });
    };
    var start = function (which) {
      var button = which.querySelector("button[type=submit]");
      if (button) button.disabled = true;
      post(which).then(function (data) {
        var url = new URL(window.location.href);
        url.searchParams.set("job", data.id);
        if (data.template_slug) url.searchParams.set("template", data.template_slug);
        window.history.replaceState(null, "", url.toString());
        show(data);
        if (data.status === "running") follow(data.status_url);
      }).catch(function (error) {
        window.alert(error.message);
      }).then(function () { if (button) button.disabled = false; });
    };
    if (form) form.addEventListener("submit", function (event) { event.preventDefault(); start(form); });
    if (retry) retry.addEventListener("submit", function (event) { event.preventDefault(); start(retry); });
    if (run.dataset.follow) follow(run.dataset.follow);
  }

  // ---------- Template previews still being drawn ----------
  $$("[data-tile-pending]").forEach(function (tile) {
    poll(tile.dataset.tilePending, 3000, function (data) {
      if (data.status === "pending" || data.status === "") return false;
      var thumb = $(".thumb", tile), zoom = $(".zoom-btn", tile);
      thumb.textContent = "";
      if (data.sample) {
        var image = document.createElement("img");
        image.alt = "";
        image.src = data.sample;
        thumb.appendChild(image);
        zoom.dataset.zoom = data.sample;
        zoom.hidden = false;
      } else {
        var text = document.createElement("span");
        text.className = "ph";
        text.textContent = t("No preview");
        thumb.appendChild(text);
      }
      var pages = tile.classList.contains("selected") && $("[data-template-pictures]");
      var button = $("[data-template-pages]");
      if (pages && button) {
        pages.textContent = "";
        data.pages.forEach(function (src, index) {
          var source = document.createElement("span");
          source.dataset.zoom = src;
          source.dataset.zoomGroup = pages.dataset.templatePictures;
          source.dataset.zoomTitle = fill(t("%(name)s · trial page %(page)s"), { name: zoom.dataset.zoomTitle.split(" · ")[0], page: index + 1 });
          pages.appendChild(source);
        });
        button.disabled = !data.pages.length;
        button.title = data.pages.length ? "" : (data.note || t("No preview"));
      }
      return true;
    });
  });

  // ---------- Uploading a template: upload, read, test, previews ----------
  var drawStages = function (list, stages) {
    list.textContent = "";
    stages.forEach(function (stage) {
      var item = document.createElement("li");
      item.className = stage.state;
      item.textContent = stage.label;
      list.appendChild(item);
    });
  };
  var banner = $("[data-upload]");
  if (banner && $("li.now", banner)) {
    poll(banner.dataset.upload, 1500, function (data) {
      drawStages($("[data-upload-stages]", banner), data.stages);
      if (data.status === "failed" || data.status === "interrupted") {
        var error = $("[data-upload-error]", banner);
        error.hidden = false;
        error.textContent = data.error;
        return true;
      }
      if (data.status === "done") {  // its previews are drawn: show the page with them
        var url = new URL(data.next || window.location.href, window.location.href);
        url.searchParams.delete("upload");
        window.location.replace(url.toString());
        return true;
      }
      return false;
    });
  }

  // ---------- The trial page: reload once the trial pictures and the model's view are there ----------
  var areaForm = $("form[data-area]");
  var checkStatus = $("[data-check-status]");
  if (checkStatus) {
    poll(checkStatus.dataset.checkStatus, 3000, function (data) {
      var waitingForPreview = checkStatus.hasAttribute("data-preview-waiting");
      if (waitingForPreview ? (!data.previews || data.previews === "pending") : data.busy) return false;
      if (areaForm && areaForm.dataset.dirty) return true;  // don't throw away settings not saved yet
      window.location.reload();
      return true;
    });
  }

  // ---------- The trial page: drag the area, pick the text and logo steps, see sketches at once ----------
  // The area is in cm from the page's top left; its width stays centred on the sample's column.
  if (areaForm) {
    var num = function (name) { return parseFloat(areaForm.dataset[name]); };
    var pageW = num("pageW"), pageH = num("pageH"), columnX = num("columnX"), maxWidth = num("maxWidth");
    var box = $("[data-area-box]", areaForm), frameEl = $("[data-area-frame]", areaForm);
    var field = function (name) { return areaForm.querySelector("input[name=" + name + "]"); };
    var area = { top: num("top"), bottom: num("bottom"), width: num("width") };
    var auto = { top: num("autoTop"), bottom: num("autoBottom"), width: num("autoWidth") };
    var MIN_ROOM = 6, MIN_WIDTH = 4;
    var round = function (value) { return Math.round(value * 10) / 10; };
    var place = function () {
      if (!box) return;
      box.style.left = ((columnX - area.width / 2) / pageW * 100) + "%";
      box.style.width = (area.width / pageW * 100) + "%";
      box.style.top = (area.top / pageH * 100) + "%";
      box.style.height = ((area.bottom - area.top) / pageH * 100) + "%";
    };
    var dirtyNote = $("[data-dirty]", areaForm);
    var sketchTimer = null;
    var sketches = function () {
      var query = new URLSearchParams({
        top_cm: field("top_cm").value, bottom_cm: field("bottom_cm").value, copy_width_cm: field("copy_width_cm").value,
        text: field("text").value, logo: field("logo").value, logo_color: field("logo_color").value,
      }).toString();
      $$("[data-sheet]").forEach(function (sheet) {
        var img = $("img", sheet), url = areaForm.dataset.sketchUrl + sheet.dataset.sheet + ".jpg?" + query;
        sheet.classList.add("loading");
        img.onload = function () { sheet.classList.remove("loading"); };
        img.hidden = false;
        img.src = url;
        sheet.dataset.zoom = url;
        $("[data-sheet-tag]", sheet).hidden = false;
      });
    };
    var changed = function () {
      areaForm.dataset.dirty = "1";
      if (dirtyNote) dirtyNote.hidden = false;
      clearTimeout(sketchTimer);
      sketchTimer = setTimeout(sketches, 250);
    };
    var setArea = function (top, bottom, width) {
      area.top = top; area.bottom = bottom; area.width = width;
      field("top_cm").value = round(top);
      field("bottom_cm").value = round(bottom);
      field("copy_width_cm").value = round(width);
      place();
    };
    if (box && !box.hasAttribute("data-locked")) {
      $$("[data-edge]", box).forEach(function (handle) {
        handle.addEventListener("pointerdown", function (event) {
          event.preventDefault();
          handle.setPointerCapture(event.pointerId);
          var edge = handle.dataset.edge;
          var move = function (moveEvent) {
            var rect = frameEl.getBoundingClientRect();
            var y = (moveEvent.clientY - rect.top) / rect.height * pageH, x = (moveEvent.clientX - rect.left) / rect.width * pageW;
            var top = area.top, bottom = area.bottom, width = area.width;
            if (edge === "top") top = Math.max(0, Math.min(y, bottom - MIN_ROOM));
            if (edge === "bottom") bottom = Math.min(pageH, Math.max(y, top + MIN_ROOM));
            if (edge === "left" || edge === "right") {
              width = Math.max(MIN_WIDTH, Math.min(maxWidth, 2 * Math.abs(x - columnX), 2 * Math.min(columnX, pageW - columnX)));
            }
            setArea(top, bottom, width);
          };
          var up = function () {
            handle.removeEventListener("pointermove", move);
            handle.removeEventListener("pointerup", up);
            changed();
          };
          handle.addEventListener("pointermove", move);
          handle.addEventListener("pointerup", up);
        });
      });
    }
    $$("[data-step]", areaForm).forEach(function (group) {
      var buttons = $$("button", group);
      buttons.forEach(function (button) {
        button.addEventListener("click", function () {
          buttons.forEach(function (other) { other.setAttribute("aria-pressed", other === button ? "true" : "false"); });
          field(group.dataset.step).value = button.dataset.value;
          changed();
        });
      });
    });
    var reset = $("[data-area-reset]", areaForm);
    if (reset) {
      reset.addEventListener("click", function () {
        setArea(auto.top, auto.bottom, auto.width);
        ["top_cm", "bottom_cm", "copy_width_cm"].forEach(function (name) { field(name).value = ""; });
        $$("[data-step]", areaForm).forEach(function (group) {
          var defaultValue = group.dataset.step === "logo_color" ? "auto" : "normal";
          field(group.dataset.step).value = defaultValue;
          $$("button", group).forEach(function (button) { button.setAttribute("aria-pressed", button.dataset.value === defaultValue ? "true" : "false"); });
        });
        changed();
      });
    }
    // Pages without a preview picture yet (the server is still drawing them): show the sketch now.
    if ($$("[data-sheet]").some(function (sheet) { return !sheet.dataset.real; })) sketches();
  }

  var uploadForm = $("form[data-upload-form]");
  if (uploadForm && window.FormData && window.XMLHttpRequest) {
    var panel = $("[data-upload-progress]");
    var list = $("[data-upload-stages]", panel);
    var errorBox = $("[data-upload-error]", panel);
    var submit = uploadForm.querySelector("button[type=submit]");
    var stagesAt = function (sent) {
      return [
        { label: sent === null ? t("Upload") : fill(t("Upload %(percent)s%%"), { percent: sent }), state: sent === 100 ? "done" : "now" },
        { label: t("Read the sample page"), state: "todo" }, { label: t("Trial layout"), state: "todo" }, { label: t("Draw previews"), state: "todo" },
      ];
    };
    var fieldErrors = function (errors) {
      $$(".errors[data-for]", uploadForm).forEach(function (box) { box.remove(); });
      Object.keys(errors).forEach(function (name) {
        var input = uploadForm.querySelector("[name=" + name + "]");
        var list = document.createElement("ul");
        list.className = "errors";
        list.dataset.for = name;
        errors[name].forEach(function (text) { var item = document.createElement("li"); item.textContent = text; list.appendChild(item); });
        (input ? input.closest(".field") : uploadForm).appendChild(list);
      });
    };
    var failed = function (text) {
      errorBox.hidden = false;
      errorBox.textContent = text;
      submit.disabled = false;
    };
    uploadForm.addEventListener("submit", function (event) {
      event.preventDefault();
      submit.disabled = true;
      errorBox.hidden = true;
      panel.hidden = false;
      drawStages(list, stagesAt(0));
      var request = new XMLHttpRequest();
      request.open("POST", uploadForm.action || window.location.href);
      request.setRequestHeader("Accept", "application/json");
      request.setRequestHeader("X-CSRFToken", csrf(uploadForm));
      request.upload.addEventListener("progress", function (progress) {
        if (progress.lengthComputable) drawStages(list, stagesAt(Math.round(progress.loaded / progress.total * 100)));
      });
      request.addEventListener("load", function () {
        var data = {};
        try { data = JSON.parse(request.responseText); } catch (error) { /* not JSON: shown below */ }
        if (request.status === 400 && data.errors) { panel.hidden = true; fieldErrors(data.errors); submit.disabled = false; return; }
        if (request.status !== 200 || !data.status_url) { failed(t("Upload failed: please reload the page and try again")); return; }
        var track = function (data) {
          drawStages(list, [{ label: fill(t("Upload %(percent)s%%"), { percent: 100 }), state: "done" }].concat(data.stages.slice(1)));
          if (data.status === "failed" || data.status === "interrupted") { failed(data.error); return true; }
          // Read and tested: the template can be used; its previews come in on the POP page.
          if (data.templates.length && (data.stage === "previews" || data.status === "done")) { window.location.href = data.next; return true; }
          return false;
        };
        if (!track(data)) poll(data.status_url, 1000, track);
      });
      request.addEventListener("error", function () { failed(t("Upload failed: the network dropped. Please try again")); });
      request.send(new FormData(uploadForm));
    });
  }
  // ---------- Edit POP (Cassandra's v11 design 6.5): one store's page for this period's POPs only ----------
  // The sketch on the left follows the copy about half a second after typing stops; Save keeps the edit,
  // Remove goes back to the Master Offer; closing with changes asks first. The page reloads after a save.
  var editDialog = $("#pop-edit");
  if (editDialog) {
    var editBrand = $("[data-edit-brand]", editDialog), editCn = $("[data-edit-cn]", editDialog), editEn = $("[data-edit-en]", editDialog);
    var editPicture = $("[data-edit-picture]", editDialog), editDrawing = $("[data-edit-drawing]", editDialog);
    var editUnsaved = $("[data-edit-unsaved]", editDialog), editError = $("[data-edit-error]", editDialog);
    var editRemove = $("[data-edit-remove]", editDialog), editBrandNote = $("[data-edit-brand-note]", editDialog);
    var controls = $("[data-logo-controls]", editDialog), size = $("#pop-logo-size", editDialog);
    var smaller = $("[data-size-minus]", controls), larger = $("[data-size-plus]", controls), reset = $("[data-size-reset]", controls);
    var previewError = $("[data-edit-preview-error]", editDialog), saveButton = $("[data-edit-save]", editDialog);
    var editLease = "", editOpened = "", openedSize = "100", editTimer = null, saving = false;
    var editState = function () { return [editBrand.value, editCn.value, editEn.value].join("\u0001"); };
    var sizeChanged = function () { return !controls.hidden && size.value !== openedSize; };
    var isDirty = function () { return sizeChanged() || editState() !== editOpened; };
    var showSize = function () {
      $("[data-size-value]", controls).textContent = size.value + "%";
      smaller.disabled = saving || size.value === size.min;
      larger.disabled = saving || size.value === size.max;
      reset.disabled = saving || size.value === "100";
    };
    var drawEdit = function () {
      var query = new URLSearchParams({ period: editDialog.dataset.period || "", week: editDialog.dataset.week, template: editDialog.dataset.template, lease: editLease,
                                        brand: editBrand.value, cn: editCn.value, en: editEn.value });
      if (!controls.hidden) query.set("logo_percent", size.value);
      previewError.hidden = true;
      editPicture.classList.add("drawing");
      editDrawing.hidden = false;
      editPicture.src = editDialog.dataset.sketchUrl + "?" + query.toString();
    };
    editPicture.addEventListener("load", function () {
      editPicture.classList.remove("drawing"); editDrawing.hidden = true; editPicture.hidden = false;
    });
    editPicture.addEventListener("error", function () {
      editDrawing.hidden = true; editPicture.hidden = true; previewError.hidden = false;
    });
    var editChanged = function () {
      editUnsaved.hidden = !isDirty();
      clearTimeout(editTimer);
      editTimer = setTimeout(drawEdit, 350);
    };
    var resize = function () { showSize(); editChanged(); };
    size.addEventListener("input", resize);
    smaller.addEventListener("click", function () { size.stepDown(); resize(); });
    larger.addEventListener("click", function () { size.stepUp(); resize(); });
    reset.addEventListener("click", function () { size.value = "100"; resize(); });
    [editBrand, editCn, editEn].forEach(function (field) { field.addEventListener("input", editChanged); });
    $$("[data-edit-pop]").forEach(function (button) {
      button.addEventListener("click", function () {
        editLease = button.dataset.editPop;
        editBrand.value = button.dataset.brand;
        editCn.value = button.dataset.cn;
        editEn.value = button.dataset.en;
        controls.hidden = button.dataset.hasLogo !== "1";
        editBrandNote.hidden = controls.hidden;
        size.value = openedSize = button.dataset.logoPercent || "100";
        showSize();
        editPicture.hidden = true;
        editRemove.hidden = button.dataset.edited !== "1";
        editError.hidden = true;
        editOpened = editState();
        editUnsaved.hidden = true;
        drawEdit();
        editDialog.showModal();
        (controls.hidden ? editCn : size).focus({ preventScroll: true });
      });
    });
    var setSaving = function (busy) {
      saving = busy;
      saveButton.disabled = editRemove.disabled = size.disabled = busy;
      editBrand.readOnly = editCn.readOnly = editEn.readOnly = busy;
      showSize();
    };
    var sendEdit = function (action) {
      if (saving) return;
      if (action === "save" && !isDirty()) { leaveEdit(); return; }
      var body = new FormData();
      body.append("csrfmiddlewaretoken", $("input[name=csrfmiddlewaretoken]", editDialog).value);
      body.append("week", editDialog.dataset.week);
      if (editDialog.dataset.period) body.append("period", editDialog.dataset.period);
      body.append("lease", editLease);
      if (action === "save" && sizeChanged()) {
        body.append("template", editDialog.dataset.template);
        body.append("logo_percent", size.value);
        if (editState() === editOpened) action = "logo";
      }
      body.append("action", action);
      if (action === "save") {
        body.append("brand", editBrand.value);
        body.append("cn", editCn.value);
        body.append("en", editEn.value);
      }
      setSaving(true);
      fetch(editDialog.dataset.saveUrl, { method: "POST", body: body, credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (response) {
          return response.json().catch(function () { return {}; }).then(function (data) {
            if (!response.ok || !data.ok) throw new Error(data.error || t("Something went wrong: please reload the page and try again"));
            clearTimeout(editTimer);
            editDialog.close();
            window.location.reload();
          });
        })
        .catch(function (error) { setSaving(false); editError.textContent = error.message; editError.hidden = false; });
    };
    saveButton.addEventListener("click", function () { sendEdit("save"); });
    editRemove.addEventListener("click", function () { sendEdit("remove"); });
    var leaveEdit = function () {
      if (saving) return;
      if (isDirty() && !window.confirm(t("Discard unsaved changes?"))) return;
      clearTimeout(editTimer);
      editDialog.close();
    };
    $("[data-edit-cancel]", editDialog).addEventListener("click", leaveEdit);
    editDialog.addEventListener("cancel", function (event) { event.preventDefault(); leaveEdit(); });  // Esc
  }
})();
