"use strict";
const toast = (message) => {
  const el = document.querySelector("#toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => {
    el.hidden = true;
  }, 4500);
};
const menu = document.querySelector(".mobile-menu");
menu?.addEventListener("click", () => {
  const open = document.querySelector("#sidebar").classList.toggle("open");
  menu.setAttribute("aria-expanded", String(open));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    document.querySelector("#sidebar").classList.remove("open");
    menu?.setAttribute("aria-expanded", "false");
  }
});
document.querySelector("main")?.addEventListener("click", () => {
  document.querySelector("#sidebar").classList.remove("open");
  menu?.setAttribute("aria-expanded", "false");
});
const rows = [...document.querySelectorAll("#queue-rows tr")];
let selectedStage = "all";
function filterQueue() {
  const query = document
    .querySelector("#queue-search")
    .value.trim()
    .toLowerCase();
  const queue = document.querySelector("#queue-filter").value;
  let visible = 0;
  rows.forEach((row) => {
    row.hidden = !(
      (selectedStage === "all" || row.dataset.stage === selectedStage) &&
      (queue === "all" || row.dataset.queue === queue) &&
      row.textContent.toLowerCase().includes(query)
    );
    if (!row.hidden) visible++;
  });
  document.querySelector("#visible-count").textContent =
    `${visible} of ${rows.length} items`;
  document.querySelector("#no-matches").hidden =
    visible > 0 || rows.length === 0;
}
document.querySelectorAll(".filter-tab").forEach((button) =>
  button.addEventListener("click", () => {
    selectedStage = button.dataset.stage;
    document.querySelectorAll(".filter-tab").forEach((tab) => {
      const active = tab === button;
      tab.classList.toggle("selected", active);
      tab.setAttribute("aria-pressed", String(active));
    });
    filterQueue();
  }),
);
document.querySelector("#queue-search")?.addEventListener("input", filterQueue);
document
  .querySelector("#queue-filter")
  ?.addEventListener("change", filterQueue);
document.querySelector("#export-queue")?.addEventListener("click", () => {
  const table = document.querySelector(".queue-table");
  const lines = [...table.rows]
    .filter((row) => !row.hidden)
    .map((row) =>
      [...row.cells]
        .slice(0, -1)
        .map((cell) => {
          let value = cell.textContent.replace(/\s+/g, " ").trim();
          if (/^[=+\-@]/.test(value)) value = `'${value}`;
          return `"${value.replaceAll('"', '""')}"`;
        })
        .join(","),
    );
  const url = URL.createObjectURL(
    new Blob(["\ufeff" + lines.join("\r\n")], {
      type: "text/csv;charset=utf-8;",
    }),
  );
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "auditr-review-queue.csv";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast("Visible review items exported.");
});
async function responseBody(response) {
  let body;
  try {
    body = await response.json();
  } catch {
    throw new Error(
      "The server returned an unexpected response. Refresh and try again.",
    );
  }
  if (!response.ok)
    throw new Error(
      typeof body.detail === "string"
        ? body.detail
        : Array.isArray(body.detail)
          ? body.detail.slice(0, 3).map((error) => {
            const field = (error.loc || []).slice(1).join(" ").replaceAll("_", " ");
            return `${field ? `${field}: ` : ""}${error.msg}`;
          }).join(". ")
        : "The request could not be completed. Check your inputs and try again.",
    );
  return body;
}
const form = document.querySelector("#decision-form");
form?.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!form.reportValidity()) return;
  const button = form.querySelector('button[type="submit"]');
  const error = document.querySelector("#decision-error");
  error.hidden = true;
  button.disabled = true;
  button.textContent = "Recording decision…";
  try {
    await responseBody(
      await fetch(`/api/v1/queue/${form.dataset.item}/decision`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(form))),
      }),
    );
    location.assign(`/review/${form.dataset.item}`);
  } catch (err) {
    error.textContent = `${err.message} Your decision has not been recorded by this request.`;
    error.hidden = false;
    error.setAttribute("tabindex", "-1");
    error.focus();
    button.disabled = false;
    button.textContent = "Record human decision";
  }
});
document.querySelectorAll(".score-button").forEach((button) =>
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "Requesting appraisal…";
    const result = document.querySelector("#appraisal-result");
    result.hidden = true;
    try {
      const body = await responseBody(
        await fetch(
          `/api/v1/files/${encodeURIComponent(button.dataset.file)}/score?stage=appraisal`,
          { method: "POST" },
        ),
      );
      const message = document.createElement("p");
      message.textContent = `${body.file_id}: ${body.outcome.replaceAll("_", " ").toLowerCase()}. Advisory only; this is not a loan approval.`;
      const link = document.createElement("a");
      link.href = "/review";
      link.className = "text-link";
      link.textContent = "Open review queue";
      result.replaceChildren(message, link);
      result.hidden = false;
      result.scrollIntoView({ block: "nearest" });
      button.textContent = "Appraisal requested";
    } catch (error) {
      result.textContent = `${error.message} You can retry the appraisal.`;
      result.hidden = false;
      button.disabled = false;
      button.textContent = "Retry appraisal";
      result.scrollIntoView({ block: "nearest" });
    }
  }),
);

const applicationForm = document.querySelector("#application-form");
if (applicationForm) {
  const segment = applicationForm.querySelector("#segment");
  const employment = applicationForm.querySelector("#employment_type");
  const includeGst = applicationForm.querySelector("#include-gst");
  const submissionKey = crypto.randomUUID();
  function updateApplicationFields() {
    const home = segment.value === "secured_home";
    const msme = segment.value === "msme_business";
    const selfEmployed = segment.value === "self_employed";
    employment.disabled = !home;
    if (!home) employment.value = {
      salaried_personal: "salaried", self_employed: "self_employed", msme_business: "business_owner",
    }[segment.value];
    applicationForm.querySelector("#gst-toggle").hidden = !selfEmployed;
    for (const [id, enabled] of [["property-fields", home], ["gst-fields", msme || (selfEmployed && includeGst.checked)]]) {
      const fieldset = applicationForm.querySelector(`#${id}`);
      fieldset.hidden = !enabled;
      fieldset.disabled = !enabled;
    }
  }
  segment.addEventListener("change", updateApplicationFields);
  includeGst.addEventListener("change", updateApplicationFields);
  updateApplicationFields();
  applicationForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!applicationForm.reportValidity()) return;
    const button = applicationForm.querySelector('button[type="submit"]');
    if (button.disabled) return;
    const error = document.querySelector("#application-error");
    error.hidden = true;
    const payload = { employment_type: employment.value };
    for (const element of applicationForm.elements) {
      if (!element.name || element.matches(":disabled")) continue;
      const value = element.type === "number"
        ? (element.value === "" ? null : Number(element.value))
        : element.hasAttribute("data-boolean") ? element.value === "true" : element.value;
      const [group, child] = element.name.split(".");
      if (child) (payload[group] ??= {})[child] = value;
      else payload[group] = value;
    }
    button.disabled = true;
    button.textContent = "Saving application…";
    try {
      const response = await fetch("/api/v1/applications", {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": submissionKey },
        body: JSON.stringify(payload),
      });
      const body = await responseBody(response);
      location.assign(body.url);
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
      error.tabIndex = -1;
      error.focus();
      button.disabled = false;
      button.textContent = "Create application";
    }
  });
}

document.querySelectorAll(".application-score").forEach((button) => {
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    const originalLabel = button.textContent;
    button.disabled = true;
    button.textContent = "Requesting appraisal…";
    const error = document.querySelector("#score-error");
    error.hidden = true;
    try {
      await responseBody(await fetch(
        `/api/v1/files/${encodeURIComponent(button.dataset.file)}/score?retry=${button.dataset.retry}`, { method: "POST" },
      ));
      location.reload();
    } catch (err) {
      error.replaceChildren(document.createTextNode(`${err.message} `));
      const link = document.createElement("a");
      link.href = location.pathname;
      link.className = "text-link";
      link.textContent = "Reload the saved application to check its status.";
      error.append(link);
      error.hidden = false;
      error.tabIndex = -1;
      error.focus();
      // Leave this attempt disabled: a lost response must not trigger a second paid request.
      button.textContent = originalLabel;
    }
  });
});
