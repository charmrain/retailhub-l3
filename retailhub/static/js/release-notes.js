// Only the read marker lives in the browser. The release text comes from the deployed application.
(function () {
  "use strict";
  var trigger = document.getElementById("release-trigger");
  var drawer = document.getElementById("release-drawer");
  if (!trigger || !drawer) return;

  var body = drawer.querySelector(".release-body");
  var articles = body.querySelectorAll("article");
  var entries = body.querySelectorAll(".release-entry");
  var dot = trigger.querySelector(".release-dot");
  var key = "retailhub:releases:" + trigger.dataset.user;
  var latest = trigger.dataset.version;
  var seenHere = false;

  function refreshDot() {
    var seen = seenHere;
    try { seen = seen || window.localStorage.getItem(key) === latest; } catch (_) { /* Storage is optional. */ }
    dot.hidden = seen;
    trigger.setAttribute("aria-label", seen ? trigger.title : trigger.title + ": " + trigger.dataset.unread);
  }

  function select(article) {
    articles.forEach(function (item) { item.hidden = item !== article; });
    entries.forEach(function (button) { button.hidden = button.getAttribute("aria-controls") === article.id; });
    body.scrollTop = 0;
  }

  entries.forEach(function (button) {
    button.addEventListener("click", function () {
      var article = document.getElementById(button.getAttribute("aria-controls"));
      select(article);
      article.querySelector("h3").focus({ preventScroll: true });
    });
  });
  trigger.addEventListener("click", function () {
    select(articles[0]);
    drawer.showModal();
    trigger.setAttribute("aria-expanded", "true");
    seenHere = true;
    try { window.localStorage.setItem(key, latest); } catch (_) { /* Still show the notes in private mode. */ }
    refreshDot();
  });
  // The heading and scrollable body fill the dialog. Only a backdrop click targets the dialog itself.
  drawer.addEventListener("click", function (event) {
    if (event.target === drawer) drawer.close();
  });
  drawer.addEventListener("close", function () {
    trigger.setAttribute("aria-expanded", "false");
  });
  window.addEventListener("pageshow", refreshDot);
  window.addEventListener("storage", function (event) { if (event.key === key) refreshDot(); });
  refreshDot();
  trigger.hidden = false;
})();
