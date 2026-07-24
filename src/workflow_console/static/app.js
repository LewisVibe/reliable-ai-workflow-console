const TENANT = "northstar-field-services";

const state = { snapshot: null, selectedId: null, filter: "all" };

const escapeHtml = (value = "") =>
  String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");

const titleCase = (value) =>
  value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());

const relativeTime = (dateString) => {
  const seconds = Math.max(1, Math.floor((Date.now() - new Date(dateString)) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
};

const toast = (message) => {
  const element = document.querySelector("#toast");
  element.textContent = message;
  element.classList.add("show");
  window.setTimeout(() => element.classList.remove("show"), 2600);
};

const api = async (path, options = {}) => {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `Request failed (${response.status})`);
  }
  return response.json();
};

const filteredItems = () => {
  const items = state.snapshot?.items || [];
  if (state.filter === "needs_review") {
    return items.filter((item) => ["needs_review", "ready"].includes(item.status));
  }
  if (state.filter === "high") {
    return items.filter((item) => ["urgent", "high"].includes(item.priority));
  }
  return items;
};

const renderMetrics = () => {
  const metrics = state.snapshot.metrics;
  document.querySelector("#metric-total").textContent = metrics.total_items;
  document.querySelector("#metric-review").textContent = metrics.needs_review;
  document.querySelector("#metric-high").textContent = metrics.high_priority;
  document.querySelector("#metric-completed").textContent = metrics.completed;
  document.querySelector("#review-nav-count").textContent = metrics.needs_review;
  document.querySelector("#duplicate-count").textContent =
    `${metrics.duplicate_events} replay${metrics.duplicate_events === 1 ? "" : "s"} ignored`;
};

const renderQueue = () => {
  const body = document.querySelector("#queue-body");
  const items = filteredItems();
  if (!items.length) {
    body.innerHTML =
      '<tr><td colspan="5" class="loading-row">No items match this view.</td></tr>';
    return;
  }
  body.innerHTML = items
    .map(
      (item) => `
        <tr data-item-id="${item.id}" class="${item.id === state.selectedId ? "selected" : ""}">
          <td class="request-cell">
            <strong>${escapeHtml(item.subject)}</strong>
            <small>${titleCase(item.source)} · ${relativeTime(item.created_at)}</small>
          </td>
          <td><span class="tag">${titleCase(item.category)}</span></td>
          <td><span class="tag priority-${item.priority}">${titleCase(item.priority)}</span></td>
          <td>
            <div class="confidence">
              <span>${Math.round(item.confidence * 100)}%</span>
              <span class="confidence-track">
                <span style="width:${item.confidence * 100}%"></span>
              </span>
            </div>
          </td>
          <td><span class="status status-${item.status}">${titleCase(item.status)}</span></td>
        </tr>
      `,
    )
    .join("");

  body.querySelectorAll("tr[data-item-id]").forEach((row) => {
    row.addEventListener("click", () => {
      state.selectedId = row.dataset.itemId;
      renderQueue();
      renderDetail();
    });
  });
};

const renderDetail = () => {
  const panel = document.querySelector("#detail-panel");
  const item = state.snapshot.items.find((candidate) => candidate.id === state.selectedId);
  if (!item) {
    panel.innerHTML = `
      <div class="empty-state">
        <span>↗</span>
        <h3>Select a work item</h3>
        <p>Review the classification, draft and audit context before acting.</p>
      </div>`;
    return;
  }
  const canAct = ["needs_review", "ready"].includes(item.status);
  const riskMarkup = item.risk_flags.length
    ? item.risk_flags
        .map((risk) => `<span class="risk-flag">${titleCase(risk)}</span>`)
        .join("")
    : '<span class="tag">No elevated risk flags</span>';
  panel.innerHTML = `
    <div class="detail-head">
      <div class="detail-meta">
        <span class="status status-${item.status}">${titleCase(item.status)}</span>
        <span class="tag">v${item.version}</span>
      </div>
      <h3>${escapeHtml(item.subject)}</h3>
      <p>${escapeHtml(item.customer_email || "No verified customer email")}</p>
    </div>
    <div class="detail-body">
      <div class="detail-section">
        <label>Incoming request</label>
        <p>${escapeHtml(item.body)}</p>
      </div>
      <div class="detail-section">
        <label>Routing decision</label>
        <div class="reason-box"><p>${escapeHtml(item.route_reason)}</p></div>
      </div>
      <div class="detail-section">
        <label>Guardrail checks</label>
        <div class="risk-list">${riskMarkup}</div>
      </div>
      <div class="detail-section">
        <label>Proposed draft · never auto-sent</label>
        <div class="draft-box"><p>${escapeHtml(item.draft_reply)}</p></div>
      </div>
      ${
        canAct
          ? `<div class="detail-actions">
              <button class="button danger" id="reject-item">Reject</button>
              <button class="button primary" id="approve-item">Approve draft</button>
            </div>`
          : `<div class="reason-box">
              <p>This decision is locked and recorded in the audit trail.</p>
            </div>`
      }
    </div>`;

  if (canAct) {
    document
      .querySelector("#approve-item")
      .addEventListener("click", () => actOnItem("approve"));
    document
      .querySelector("#reject-item")
      .addEventListener("click", () => actOnItem("reject"));
  }
};

const renderSources = () => {
  const list = document.querySelector("#source-list");
  list.innerHTML = state.snapshot.source_health
    .map(
      (source) => `
        <div class="source-row">
          <span class="source-icon">${escapeHtml(source.source_id.slice(0, 2))}</span>
          <span>
            <strong>${titleCase(source.source_id)}</strong>
            <small>${
              source.last_error
                ? escapeHtml(source.last_error)
                : `${source.item_count} item${source.item_count === 1 ? "" : "s"} processed`
            }</small>
          </span>
          <span class="health ${source.status}">${titleCase(source.status)}</span>
        </div>`,
    )
    .join("");
};

const renderAudit = () => {
  const list = document.querySelector("#audit-list");
  list.innerHTML = state.snapshot.audit_events
    .slice(0, 8)
    .map(
      (event) => `
        <li class="audit-item">
          <span class="audit-dot">${event.event_type === "draft_approved" ? "✓" : "•"}</span>
          <span>
            <strong>${titleCase(event.event_type)}</strong>
            <small>${escapeHtml(event.actor)}${
              event.details.source ? ` · ${titleCase(event.details.source)}` : ""
            }</small>
          </span>
          <time datetime="${event.occurred_at}">${relativeTime(event.occurred_at)}</time>
        </li>`,
    )
    .join("");
};

const render = () => {
  renderMetrics();
  renderQueue();
  renderDetail();
  renderSources();
  renderAudit();
};

const loadDashboard = async ({ preserveSelection = true } = {}) => {
  state.snapshot = await api(`/api/dashboard?tenant_id=${TENANT}`);
  const selectedStillExists = state.snapshot.items.some(
    (item) => item.id === state.selectedId,
  );
  if (!preserveSelection || !selectedStillExists) {
    state.selectedId = state.snapshot.items[0]?.id || null;
  }
  render();
};

const actOnItem = async (action) => {
  const item = state.snapshot.items.find((candidate) => candidate.id === state.selectedId);
  if (!item) return;
  try {
    await api(`/api/items/${item.id}/${action}`, {
      method: "POST",
      body: JSON.stringify({
        actor: "demo.operator@relayops.local",
        expected_version: item.version,
        note: `Reviewed through the portfolio demo (${action}).`,
      }),
    });
    toast(action === "approve" ? "Draft approved; action receipt recorded." : "Draft rejected.");
    await loadDashboard();
  } catch (error) {
    toast(error.message);
  }
};

document.querySelectorAll(".filter").forEach((button) => {
  button.addEventListener("click", () => {
    document
      .querySelectorAll(".filter")
      .forEach((candidate) => candidate.classList.remove("active"));
    button.classList.add("active");
    state.filter = button.dataset.filter;
    renderQueue();
  });
});

document.querySelector("#inject-request").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("/api/demo/intake", { method: "POST" });
    toast("Sample request classified and added to the queue.");
    await loadDashboard({ preserveSelection: false });
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#reset-demo").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("/api/demo/reset", { method: "POST" });
    toast("Demo state restored.");
    await loadDashboard({ preserveSelection: false });
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

loadDashboard({ preserveSelection: false }).catch((error) => {
  document.querySelector("#queue-body").innerHTML =
    `<tr><td colspan="5" class="loading-row">${escapeHtml(error.message)}</td></tr>`;
});
