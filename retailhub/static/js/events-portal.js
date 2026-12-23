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

const bookingDialog = document.querySelector(".booking-dialog");
const selectedWeekId = bookingDialog ? new URL(bookingDialog.dataset.returnUrl, location.href).hash.slice(1) : "";
const visibleWeek = document.getElementById(selectedWeekId) || document.querySelector(".sc-now");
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
  const slots = Array.from(calendar.querySelectorAll("[data-slot-unit]"));
  const combinedAvailable = new Set(calendar.querySelectorAll(
    'tr:has([data-slot-unit="M5.1"]):has([data-slot-unit="M5.2"])'
  ));
  let proposal = null;
  let selectionControl = null;
  let hoveredSlot = null;
  let submitting = false;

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

    for (const slot of slots) {
      const compatible = chip && (!chip.hasAttribute("data-combined") ||
        (slot.dataset.slotUnit !== "M1.2" && combinedAvailable.has(slot.parentElement)));
      slot.classList.toggle("drop-ready", Boolean(compatible));
    }

    const firstTarget = calendar.querySelector(".drop-ready .sc-plus");
    status.textContent = chip ? (firstTarget ?
      `Choose a highlighted slot for ${chip.dataset.brand}.` :
      `No compatible slots are available for ${chip.dataset.brand}.`) : "";
    status.hidden = !chip;
    if (control) firstTarget?.focus();
  }

  function submitMove(slot) {
    if (submitting) return;
    submitting = true;
    moveForm.action = proposal.dataset.resubmitUrl;
    moveForm.elements.week.value = slot.parentElement.id;
    moveForm.elements.unit.value = slot.dataset.slotUnit;
    moveForm.elements.source_slot.value = proposal.dataset.sourceSlot;
    moveForm.elements.source_status.value = proposal.dataset.sourceStatus;
    moveForm.requestSubmit();
  }

  document.querySelectorAll("[data-resubmit-url]").forEach((chip) => {
    if (chip.classList.contains("sc-chip")) {
      chip.addEventListener("keydown", (event) => {
        if (event.key.toLowerCase() !== "m" || event.metaKey || event.ctrlKey || event.altKey) return;
        event.preventDefault();
        selectProposal(chip, chip);
      });
    }
    chip.addEventListener("dragstart", (event) => {
      event.dataTransfer.setData("text/plain", chip.dataset.brand);
      event.dataTransfer.effectAllowed = "move";
      selectProposal(chip);
    });
    chip.addEventListener("dragend", () => selectProposal(null));
  });

  calendar.addEventListener("dragover", (event) => {
    const slot = proposal && event.target.closest(".drop-ready");
    highlightSlot(slot || null);
    if (!slot) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
  });
  calendar.addEventListener("dragleave", (event) => {
    if (hoveredSlot && !hoveredSlot.contains(event.relatedTarget)) highlightSlot(null);
  });
  calendar.addEventListener("drop", (event) => {
    const slot = proposal && event.target.closest(".drop-ready");
    if (!slot) return;
    event.preventDefault();
    submitMove(slot);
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
