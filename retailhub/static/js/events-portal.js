const navigation = document.querySelector("#mainnav");
const mobileMenu = document.querySelector(".mobile-menu");
const toastBox = document.querySelector(".toastbox");
let toastTimer;

function clearToastLater() {
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toastBox.replaceChildren(), 4000);
}

mobileMenu.addEventListener("click", () => {
  const open = navigation.classList.toggle("open");
  mobileMenu.setAttribute("aria-expanded", String(open));
});

document.querySelectorAll("[data-unavailable]").forEach((control) => {
  control.addEventListener("click", () => {
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = control.dataset.unavailable;
    toastBox.replaceChildren(toast);
    clearToastLater();
  });
  if (control.getAttribute("role") === "button") {
    control.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        control.click();
      }
    });
  }
});

if (toastBox.children.length) clearToastLater();

const calendar = document.querySelector(".sc-wrap");
document.querySelector("#calendar-year")?.addEventListener("change", (event) => {
  event.target.form.requestSubmit();
});
function bindCombinedHighlights() {
  const combinedBookings = new Map();
  calendar?.querySelectorAll("[data-combined-booking]").forEach((chip) => {
    const id = chip.dataset.combinedBooking;
    if (!combinedBookings.has(id)) combinedBookings.set(id, []);
    combinedBookings.get(id).push(chip);
  });

  for (const chips of combinedBookings.values()) {
    let hovered = false;
    let focused = false;

    function updateHighlight() {
      for (const chip of chips) chip.classList.toggle("is-combined-highlighted", hovered || focused);
    }

    for (const chip of chips) {
      chip.addEventListener("pointerenter", () => { hovered = true; updateHighlight(); });
      chip.addEventListener("pointerleave", () => { hovered = false; updateHighlight(); });
      chip.addEventListener("focus", () => { focused = true; updateHighlight(); });
      chip.addEventListener("blur", () => { focused = false; updateHighlight(); });
    }
  }
}
bindCombinedHighlights();

const bookingDialog = document.querySelector(".booking-dialog");
const selectedWeekId = bookingDialog ? new URL(bookingDialog.dataset.returnUrl, location.href).hash.slice(1) : "";
const visibleWeek = document.getElementById(selectedWeekId) || document.querySelector("[data-history-start]") ||
  document.querySelector(".sc-now");
if (calendar && visibleWeek && !location.hash) {
  const header = calendar.querySelector("thead");
  const offset = visibleWeek.getBoundingClientRect().top - calendar.getBoundingClientRect().top;
  calendar.scrollTop = offset - header.getBoundingClientRect().height - 12;
}

if (bookingDialog && typeof bookingDialog.showModal === "function") {
  bookingDialog.removeAttribute("open");
  bookingDialog.showModal();
  bookingDialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    location.assign(bookingDialog.dataset.returnUrl);
  });
}

bookingDialog?.querySelector(".booking-request-form")?.addEventListener("keydown", (event) => {
  if (event.target.matches('input[type="number"]') && ["ArrowUp", "ArrowDown"].includes(event.key)) {
    event.preventDefault();
  }
});

const breakdownEditor = bookingDialog?.querySelector("[data-breakdown-editor]");
if (breakdownEditor) {
  const data = breakdownEditor.querySelector('input[name="merchandise_breakdown"]');
  const list = breakdownEditor.querySelector("[data-breakdown-list]");
  const cardTemplate = breakdownEditor.querySelector("[data-breakdown-template]");
  const rowTemplate = breakdownEditor.querySelector("[data-breakdown-row-template]");
  const addButton = breakdownEditor.querySelector("[data-add-breakdown]");

  function addRow(card, values = {}) {
    const row = rowTemplate.content.firstElementChild.cloneNode(true);
    for (const input of row.querySelectorAll("[data-row-field]")) {
      input.value = values?.[input.dataset.rowField] ?? "";
    }
    card.querySelector("[data-breakdown-rows]").append(row);
    return row;
  }

  function addBreakdown(breakdown = {}) {
    const card = cardTemplate.content.firstElementChild.cloneNode(true);
    const split = card.querySelector("[data-breakdown-split]");
    if (Array.from(split.options).some((option) => option.value === breakdown?.split)) {
      split.value = breakdown.split;
    }
    const rows = Array.isArray(breakdown?.rows) && breakdown.rows.length ? breakdown.rows : [{}];
    for (const row of rows) addRow(card, row);
    list.append(card);
    return card;
  }

  let saved = [];
  try {
    const parsed = JSON.parse(data.value || "[]");
    if (Array.isArray(parsed)) saved = parsed;
  } catch {
    // The server reports invalid submitted data alongside the editor.
  }
  for (const breakdown of saved) addBreakdown(breakdown);

  function syncBreakdowns() {
    data.value = JSON.stringify(Array.from(list.children, (card) => ({
      split: card.querySelector("[data-breakdown-split]").value,
      rows: Array.from(card.querySelector("[data-breakdown-rows]").rows, (row) =>
        Object.fromEntries(Array.from(row.querySelectorAll("[data-row-field]"), (input) =>
          [input.dataset.rowField, input.value])),
      ),
    })));
  }

  addButton.hidden = false;
  addButton.addEventListener("click", () => {
    addBreakdown().querySelector("[data-breakdown-split]").focus();
    syncBreakdowns();
  });
  list.addEventListener("input", syncBreakdowns);
  list.addEventListener("change", syncBreakdowns);
  list.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const card = button.closest("[data-breakdown-card]");
    if (button.matches("[data-add-breakdown-row]")) {
      addRow(card).querySelector("input").focus();
    } else if (button.matches("[data-remove-breakdown-row]")) {
      const row = button.closest("tr");
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (next?.querySelector("input") || card.querySelector("[data-add-breakdown-row]")).focus();
    } else if (button.matches("[data-remove-breakdown]")) {
      card.remove();
      addButton.focus();
    }
    syncBreakdowns();
  });
  data.form.addEventListener("submit", syncBreakdowns);
}

const downloadForm = document.querySelector("#calendar-download");
if (downloadForm && downloadForm.elements.from_week.options.length) {
  const count = document.querySelector("#calendar-download-count");
  const submit = downloadForm.querySelector('button[type="submit"]');
  let countRequest;

  async function refreshDownloadCount() {
    countRequest?.abort();
    countRequest = new AbortController();
    const { signal } = countRequest;
    const url = new URL(downloadForm.action);
    const filters = new URLSearchParams(new FormData(downloadForm));
    filters.delete("csrfmiddlewaretoken");
    filters.set("preview", "1");
    url.search = filters.toString();
    count.textContent = "Checking matching bookings…";
    submit.disabled = false;
    try {
      const response = await fetch(url, { signal });
      const result = await response.json();
      if (signal.aborted) return;
      if (!response.ok) {
        submit.disabled = true;
        count.textContent = result.error;
        return;
      }
      const { bookings, waitlist } = result;
      submit.disabled = bookings + (waitlist ?? 0) === 0;
      const main = `${bookings} ${bookings === 1 ? "booking" : "bookings"}`;
      count.textContent = waitlist === null
        ? `${main} will be downloaded.`
        : `${main} and ${waitlist} ${waitlist === 1 ? "waitlisted request" : "waitlisted requests"} will be downloaded.`;
    } catch {
      if (!signal.aborted) count.textContent = "The preview count is unavailable. You can still download Excel.";
    }
  }

  downloadForm.addEventListener("change", refreshDownloadCount);
  refreshDownloadCount();
}

const merchandiseInput = document.querySelector('.merchandise-upload input[type="file"]');
merchandiseInput?.addEventListener("change", () => {
  const file = merchandiseInput.files[0];
  const tooLarge = file && file.size >= Number(merchandiseInput.dataset.maxBytes);
  merchandiseInput.setCustomValidity(tooLarge ? "The Excel file must be smaller than 50 MB." : "");
  if (tooLarge) merchandiseInput.reportValidity();
});

const moveForm = document.querySelector("#booking-move");
if (moveForm) {
  const status = document.querySelector("#booking-move-status");
  let proposal = null;
  let selectionControl = null;
  let hoveredSlot = null;
  let submitting = false;
  let dragging = false;
  let dragPoint = null;
  let scrollFrame = 0;

  function highlightSlot(slot) {
    if (slot === hoveredSlot) return;
    hoveredSlot?.classList.remove("drop-hover");
    hoveredSlot = slot;
    hoveredSlot?.classList.add("drop-hover");
  }

  function selectProposal(chip, control = null) {
    proposal = chip;
    selectionControl = control;
    highlightSlot(null);

    const combinedAvailable = new Set(calendar.querySelectorAll(
      'tr:has([data-slot-unit="M5.1"]):has([data-slot-unit="M5.2"])'
    ));
    for (const slot of calendar.querySelectorAll("[data-slot-unit]")) {
      const compatible = chip && (!chip.hasAttribute("data-combined") ||
        (slot.dataset.slotUnit !== "M1.2" && combinedAvailable.has(slot.parentElement)));
      slot.classList.toggle("drop-ready", Boolean(compatible));
    }

    const waitlist = document.querySelector("[data-waitlist-target]");
    waitlist?.classList.toggle("drop-ready", Boolean(chip?.dataset.waitlistUrl && !control));
    const firstTarget = calendar.querySelector(".drop-ready .sc-plus");
    status.textContent = chip ? (firstTarget ?
      `Choose a highlighted slot for ${chip.dataset.brand}.` :
      `No compatible slots are available for ${chip.dataset.brand}.`) : "";
    if (control) firstTarget?.focus();
  }

  function dropTarget(element) {
    return element?.closest("[data-slot-unit].drop-ready, [data-waitlist-target].drop-ready") || null;
  }

  function stopDragScroll() {
    dragPoint = null;
    window.cancelAnimationFrame(scrollFrame);
    scrollFrame = 0;
  }

  function scrollCalendarAtEdge() {
    scrollFrame = 0;
    if (!dragPoint) return;
    const { x, y } = dragPoint;
    const bounds = calendar.getBoundingClientRect();
    const top = Math.max(bounds.top, document.querySelector(".topbar").getBoundingClientRect().bottom);
    const bottom = Math.min(bounds.bottom, window.innerHeight);
    if (x < bounds.left || x >= bounds.right || y < top || y >= bottom) return;

    const edge = Math.min(70, (bottom - top) / 3);
    const speed = 18;
    const delta = y < top + edge ? -speed * (1 - (y - top) / edge) :
      y > bottom - edge ? speed * (1 - (bottom - y) / edge) : 0;
    const before = calendar.scrollTop;
    calendar.scrollTop += delta;
    highlightSlot(dropTarget(document.elementFromPoint(x, y)));
    if (calendar.scrollTop !== before) scrollFrame = window.requestAnimationFrame(scrollCalendarAtEdge);
  }

  function updateCalendar(page) {
    const nextBody = page.querySelector(".sc-wrap tbody");
    const nextPool = page.querySelector(".sc-pool");
    if (!nextBody || !nextPool) throw new Error("Calendar missing from move response");
    const body = calendar.querySelector("tbody");
    const headerBottom = calendar.querySelector("thead th").getBoundingClientRect().bottom;
    const firstVisibleRow = Array.from(body.rows).find((row) => row.id && row.getBoundingClientRect().bottom > headerBottom);
    const offset = firstVisibleRow?.getBoundingClientRect().top;
    const scrollTop = calendar.scrollTop;
    const scrollLeft = calendar.scrollLeft;
    body.replaceWith(nextBody);
    document.querySelector(".sc-pool").replaceWith(nextPool);
    const sameRow = firstVisibleRow && document.getElementById(firstVisibleRow.id);
    calendar.scrollTop = sameRow ? calendar.scrollTop + sameRow.getBoundingClientRect().top - offset : scrollTop;
    calendar.scrollLeft = scrollLeft;
    bindCombinedHighlights();
    bindMoveControls();
  }

  async function submitMove(slot) {
    if (submitting) return;
    submitting = true;
    dragging = false;
    const toWaitlist = slot.hasAttribute("data-waitlist-target");
    const action = toWaitlist ? proposal.dataset.waitlistUrl : proposal.dataset.resubmitUrl;
    const restoreFocus = Boolean(selectionControl);
    moveForm.elements.week.value = toWaitlist ? "" : slot.parentElement.id;
    moveForm.elements.unit.value = toWaitlist ? "" : slot.dataset.slotUnit;
    moveForm.elements.source_slot.value = proposal.dataset.sourceSlot;
    moveForm.elements.source_status.value = proposal.dataset.sourceStatus;
    stopDragScroll();
    selectProposal(null);
    status.textContent = "Updating booking.";
    try {
      const response = await fetch(action, { method: "POST", body: new FormData(moveForm) });
      if (!response.ok) throw new Error("Booking move request failed");
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      updateCalendar(page);
      const messages = page.querySelectorAll(".toastbox .toast");
      if (messages.length) {
        toastBox.replaceChildren(...messages);
        clearToastLater();
      }
      status.textContent = "Booking calendar updated.";
    } catch {
      const toast = document.createElement("div");
      toast.className = "toast";
      toast.textContent = "Could not refresh the calendar. Reload the page to check the booking.";
      toastBox.replaceChildren(toast);
      clearToastLater();
      status.textContent = toast.textContent;
    } finally {
      submitting = false;
      if (restoreFocus) calendar.focus({ preventScroll: true });
    }
  }

  function bindMoveControls() {
    document.querySelectorAll("[data-resubmit-url]").forEach((chip) => {
      if (chip.classList.contains("sc-chip")) {
        chip.addEventListener("keydown", (event) => {
          if (submitting || event.key.toLowerCase() !== "m" || event.metaKey || event.ctrlKey || event.altKey) return;
          event.preventDefault();
          selectProposal(chip, chip);
        });
      }
      chip.addEventListener("dragstart", (event) => {
        if (submitting) {
          event.preventDefault();
          return;
        }
        event.dataTransfer.setData("text/plain", chip.dataset.brand);
        event.dataTransfer.effectAllowed = "move";
        dragging = true;
        selectProposal(chip);
      });
      chip.addEventListener("dragend", () => {
        dragging = false;
        stopDragScroll();
        if (!submitting) selectProposal(null);
      });
    });
  }
  bindMoveControls();

  document.addEventListener("dragover", (event) => {
    if (!dragging || submitting) return;
    const target = dropTarget(event.target);
    highlightSlot(target);
    if (target || calendar.contains(event.target)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = target ? "move" : "none";
    }
    dragPoint = { x: event.clientX, y: event.clientY };
    if (!scrollFrame) scrollFrame = window.requestAnimationFrame(scrollCalendarAtEdge);
  });
  document.addEventListener("dragleave", (event) => {
    if (!event.relatedTarget && (event.target === document.documentElement ||
        event.clientX <= 0 || event.clientY <= 0 ||
        event.clientX >= window.innerWidth || event.clientY >= window.innerHeight)) stopDragScroll();
  });

  document.addEventListener("drop", (event) => {
    if (!dragging || submitting) return;
    const target = dropTarget(document.elementFromPoint(event.clientX, event.clientY));
    stopDragScroll();
    if (!target) return;
    event.preventDefault();
    submitMove(target);
  });
  calendar.addEventListener("click", (event) => {
    const plus = selectionControl && event.target.closest(".sc-plus");
    if (!plus) return;
    event.preventDefault();
    const slot = plus.closest(".drop-ready");
    if (slot) submitMove(slot);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !selectionControl) return;
    const control = selectionControl;
    selectProposal(null);
    control.focus();
  });
}
