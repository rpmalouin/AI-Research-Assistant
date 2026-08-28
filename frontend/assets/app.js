/* AI Research Assistant frontend logic.
   All API calls go through /api/* — nginx proxies those to the backend and
   strips the /api prefix, so no backend hostname is hardcoded here. */

"use strict";

(function () {
  const form = document.getElementById("research-form");
  const input = document.getElementById("query-input");
  const button = document.getElementById("run-button");
  const status = document.getElementById("status");
  const list = document.getElementById("report-list");
  const emptyNote = document.getElementById("report-empty");

  function setStatus(message, kind) {
    status.textContent = message;
    status.className = "status-area" + (kind ? " " + kind : "");
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  /** Render the report list from the API's /reports payload. */
  function renderReports(reports) {
    list.textContent = "";
    emptyNote.hidden = reports.length > 0;
    for (const report of reports) {
      const li = document.createElement("li");

      const badge = document.createElement("span");
      badge.className = "date-badge";
      badge.textContent = report.date;

      const link = document.createElement("a");
      link.href = report.path;
      link.textContent = report.title;
      link.title = report.filename;

      li.append(badge, link);
      list.appendChild(li);
    }
  }

  async function loadReports() {
    try {
      const res = await fetch("/api/reports");
      if (!res.ok) throw new Error("listing reports failed (" + res.status + ")");
      renderReports(await res.json());
    } catch (err) {
      setStatus("Could not load reports: " + err.message, "error");
    }
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const query = input.value.trim();
    if (!query) {
      setStatus("Enter a research query first.", "error");
      return;
    }

    button.disabled = true;
    setStatus("Running research… this can take several minutes.", "");

    try {
      const res = await fetch("/api/run-research", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: query })
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.message || ("request failed (" + res.status + ")"));
      }
      const deletedCount = Array.isArray(data.deleted_reports) ? data.deleted_reports.length : 0;
      const deletedNote = deletedCount > 0
        ? " Deleted " + deletedCount + " old report" + (deletedCount === 1 ? "." : "s.")
        : "";
      setStatus(
        "Done — new report: " + data.report_path + "." + deletedNote,
        "success"
      );
      await loadReports();
    } catch (err) {
      setStatus("Research failed: " + err.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  input.addEventListener("keydown", function () {
    // Typing again after a run clears the previous status message.
    if (status.textContent) setStatus("", "");
  });

  loadReports();
})();