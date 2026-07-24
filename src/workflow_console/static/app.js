const TENANT = "northstar-field-services";

const state = { snapshot: null, selectedId: null, filter: "all" };

const titleCase = (value) =>
  String(value).replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());

const relativeTime = (dateString) => {
  const seconds = Math.max(1, Math.floor((Date.now() - new Date(dateString)) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
};

const element = (tag, { className, text, attributes } = {}, children = []) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  Object.entries(attributes || {}).forEach(([name, value]) => {
    node.setAttribute(name, String(value));
  });
  node.append(...children);
  return node;
};

const replace = (target, ...children) => target.replaceChildren(...children);

const badge = (value, prefix = "tag") =>
  element("span", {
    className: prefix === "status" ? `status status-${value}` : prefix,
    text: titleCase(value),
  });

const toast = (message) => {
  const target = document.querySelector("#toast");
  target.textContent = message;
  target.classList.add("show");
  window.setTimeout(() => target.classList.remove("show"), 2600);
};

const api = async (path, options = {}) => {
  const url = new URL(path, window.location.origin);
  const allowedPath = url.pathname === "/health" || url.pathname.startsWith("/api/");
  if (url.origin !== window.location.origin || !allowedPath) {
    throw new Error("Blocked a request outside the RelayOps API boundary.");
  }
  const response = await fetch(url, {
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
    replace(
      body,
      element("tr", {}, [
        element("td", {
          className: "loading-row",
          text: "No items match this view.",
          attributes: { colspan: "5" },
        }),
      ]),
    );
    return;
  }

  const rows = items.map((item) => {
    const confidenceBar = element("span");
    confidenceBar.style.width = `${Math.max(0, Math.min(100, item.confidence * 100))}%`;
    const row = element(
      "tr",
      { className: item.id === state.selectedId ? "selected" : "" },
      [
        element("td", { className: "request-cell" }, [
          element("strong", { text: item.subject }),
          element("small", {
            text: `${titleCase(item.source)} · ${relativeTime(item.created_at)}`,
          }),
        ]),
        element("td", {}, [badge(item.category)]),
        element("td", {}, [
          badge(item.priority, `tag priority-${item.priority}`),
        ]),
        element("td", {}, [
          element("div", { className: "confidence" }, [
            element("span", { text: `${Math.round(item.confidence * 100)}%` }),
            element("span", { className: "confidence-track" }, [confidenceBar]),
          ]),
        ]),
        element("td", {}, [badge(item.status, "status")]),
      ],
    );
    row.addEventListener("click", () => {
      state.selectedId = item.id;
      renderQueue();
      renderDetail();
    });
    return row;
  });
  replace(body, ...rows);
};

const detailSection = (label, content, className) =>
  element("div", { className: "detail-section" }, [
    element("label", { text: label }),
    className ? element("div", { className }, [content]) : content,
  ]);

const renderEmptyDetail = (panel) => {
  replace(
    panel,
    element("div", { className: "empty-state" }, [
      element("span", { text: "↗" }),
      element("h3", { text: "Select a work item" }),
      element("p", {
        text: "Review the classification, draft and audit context before acting.",
      }),
    ]),
  );
};

const renderDetail = () => {
  const panel = document.querySelector("#detail-panel");
  const item = state.snapshot.items.find((candidate) => candidate.id === state.selectedId);
  if (!item) {
    renderEmptyDetail(panel);
    return;
  }

  const receipt = state.snapshot.action_receipts.find(
    (candidate) => candidate.item_id === item.id,
  );
  const canAct = ["needs_review", "ready"].includes(item.status);
  const canRetry = item.status === "action_failed" && receipt?.status === "failed";
  const riskChildren = item.risk_flags.length
    ? item.risk_flags.map((risk) =>
        element("span", { className: "risk-flag", text: titleCase(risk) }),
      )
    : [badge("No elevated risk flags")];

  const actions = element("div", { className: "detail-actions" });
  if (canAct) {
    const reject = element("button", {
      className: "button danger",
      text: "Reject",
      attributes: { type: "button" },
    });
    const approve = element("button", {
      className: "button primary",
      text: "Approve draft",
      attributes: { type: "button" },
    });
    reject.addEventListener("click", () => actOnItem("reject"));
    approve.addEventListener("click", () => actOnItem("approve"));
    actions.append(reject, approve);
  } else if (canRetry) {
    const retry = element("button", {
      className: "button primary",
      text: "Retry failed action",
      attributes: { type: "button" },
    });
    retry.addEventListener("click", () => retryAction(receipt.id));
    actions.append(retry);
  } else {
    actions.append(
      element("div", { className: "reason-box" }, [
        element("p", {
          text:
            item.status === "action_pending"
              ? "The approved action is waiting for dispatch."
              : "This decision is locked and recorded in the audit trail.",
        }),
      ]),
    );
  }

  const receiptSection = receipt
    ? detailSection(
        "Action receipt",
        element("p", {
          text: `${titleCase(receipt.status)} · ${receipt.attempt_count} attempt${
            receipt.attempt_count === 1 ? "" : "s"
          }${receipt.external_ref ? ` · ${receipt.external_ref}` : ""}${
            receipt.last_error ? ` · ${receipt.last_error}` : ""
          }`,
        }),
        "reason-box",
      )
    : null;

  replace(
    panel,
    element("div", { className: "detail-head" }, [
      element("div", { className: "detail-meta" }, [
        badge(item.status, "status"),
        badge(`v${item.version}`),
      ]),
      element("h3", { text: item.subject }),
      element("p", { text: item.customer_email || "No verified customer email" }),
    ]),
    element(
      "div",
      { className: "detail-body" },
      [
        detailSection("Incoming request", element("p", { text: item.body })),
        detailSection(
          "Routing decision",
          element("p", { text: item.route_reason }),
          "reason-box",
        ),
        detailSection(
          "Guardrail checks",
          element("div", { className: "risk-list" }, riskChildren),
        ),
        detailSection(
          "Proposed draft · never auto-sent",
          element("p", { text: item.draft_reply }),
          "draft-box",
        ),
        receiptSection,
        actions,
      ].filter(Boolean),
    ),
  );
};

const renderSources = () => {
  const list = document.querySelector("#source-list");
  const rows = state.snapshot.source_health.map((source) =>
    element("div", { className: "source-row" }, [
      element("span", { className: "source-icon", text: source.source_id.slice(0, 2) }),
      element("span", {}, [
        element("strong", { text: titleCase(source.source_id) }),
        element("small", {
          text:
            source.last_error ||
            `${source.item_count} item${source.item_count === 1 ? "" : "s"} processed`,
        }),
      ]),
      element("span", {
        className: `health ${source.status}`,
        text: titleCase(source.status),
      }),
    ]),
  );
  replace(list, ...rows);
};

const renderAudit = () => {
  const list = document.querySelector("#audit-list");
  const events = state.snapshot.audit_events.slice(0, 8).map((event) =>
    element("li", { className: "audit-item" }, [
      element("span", {
        className: "audit-dot",
        text: event.event_type === "action_completed" ? "✓" : "•",
      }),
      element("span", {}, [
        element("strong", { text: titleCase(event.event_type) }),
        element("small", {
          text: `${event.actor}${
            event.details.source ? ` · ${titleCase(event.details.source)}` : ""
          }`,
        }),
      ]),
      element("time", {
        text: relativeTime(event.occurred_at),
        attributes: { datetime: event.occurred_at },
      }),
    ]),
  );
  replace(list, ...events);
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
    const result = await api(`/api/items/${item.id}/${action}`, {
      method: "POST",
      body: JSON.stringify({
        actor: "demo.operator@relayops.local",
        expected_version: item.version,
        note: `Reviewed through the portfolio demo (${action}).`,
      }),
    });
    const failed = result.receipt?.status === "failed";
    toast(
      failed
        ? "Approval recorded, but dispatch failed. The action can be retried safely."
        : action === "approve"
          ? "Draft approved; action receipt recorded."
          : "Draft rejected.",
    );
    await loadDashboard();
  } catch (error) {
    toast(error.message);
  }
};

const retryAction = async (receiptId) => {
  try {
    const result = await api(`/api/actions/${receiptId}/retry`, {
      method: "POST",
      body: JSON.stringify({
        actor: "demo.operator@relayops.local",
        note: "Manual retry requested from the operations console.",
      }),
    });
    toast(
      result.receipt.status === "completed"
        ? "Action completed on retry."
        : "Action failed again; the receipt remains available for review.",
    );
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
  const body = document.querySelector("#queue-body");
  replace(
    body,
    element("tr", {}, [
      element("td", {
        className: "loading-row",
        text: error.message,
        attributes: { colspan: "5" },
      }),
    ]),
  );
});
