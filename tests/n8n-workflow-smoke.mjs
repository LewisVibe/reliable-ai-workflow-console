import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const testDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(testDir, "..");
const workflowPath = path.join(repoRoot, "examples", "n8n-relayops-intake.json");
const workflowText = fs.readFileSync(workflowPath, "utf8");
const workflow = JSON.parse(workflowText);
const nodesByName = new Map(workflow.nodes.map((node) => [node.name, node]));

function reachableNodeNames(startName) {
  const visited = new Set();
  const pending = [startName];
  while (pending.length > 0) {
    const current = pending.pop();
    if (visited.has(current)) continue;
    visited.add(current);
    const outputs = workflow.connections[current]?.main ?? [];
    for (const output of outputs) {
      for (const connection of output ?? []) pending.push(connection.node);
    }
  }
  return visited;
}

test("n8n export is inactive, current, and internally consistent", () => {
  assert.equal(workflow.id, "RlyOpsN8nRef2026");
  assert.equal(workflow.active, false);
  assert.equal(workflow.triggerCount, 2);
  assert.equal(workflow.nodes.length, 18);
  assert.equal(nodesByName.size, workflow.nodes.length);
  assert.equal(new Set(workflow.nodes.map((node) => node.id)).size, workflow.nodes.length);

  const expectedVersions = {
    "Lead intake webhook": 2.1,
    "Validate and normalize": 2,
    "Caller authenticated?": 2.3,
    "Payload valid?": 2.3,
    "Send to RelayOps": 4.4,
    "Respond intake outcome": 1.5,
    "Reconciliation webhook": 2.1,
    "Query RelayOps event": 4.4,
    "Respond reconciliation outcome": 1.5,
  };
  for (const [name, version] of Object.entries(expectedVersions)) {
    assert.equal(nodesByName.get(name)?.typeVersion, version, name);
  }
  for (const name of ["Send to RelayOps", "Query RelayOps event"]) {
    assert.equal(
      nodesByName.get(name)?.parameters?.options?.response?.response?.responseFormat,
      "autodetect",
      `${name} must decode application/json responses in n8n 2.32.6`,
    );
  }

  for (const [source, outputs] of Object.entries(workflow.connections)) {
    assert.ok(nodesByName.has(source), `unknown connection source: ${source}`);
    for (const output of outputs.main ?? []) {
      for (const connection of output ?? []) {
        assert.ok(nodesByName.has(connection.node), `unknown target: ${connection.node}`);
      }
    }
  }
});

test("both webhook lanes terminate in explicit response nodes", () => {
  const intakeReachable = reachableNodeNames("Lead intake webhook");
  const reconcileReachable = reachableNodeNames("Reconciliation webhook");
  for (const responseName of ["Respond intake outcome", "Reject intake request"]) {
    assert.ok(intakeReachable.has(responseName), responseName);
  }
  for (const responseName of [
    "Respond reconciliation outcome",
    "Reject reconciliation request",
  ]) {
    assert.ok(reconcileReachable.has(responseName), responseName);
  }
  assert.equal(workflow.connections["Send to RelayOps"].main.length, 2);
  assert.equal(workflow.connections["Query RelayOps event"].main.length, 2);
});

test("code nodes are syntactically valid JavaScript", () => {
  const codeNodes = workflow.nodes.filter(
    (node) => node.type === "n8n-nodes-base.code",
  );
  assert.ok(codeNodes.length >= 6);
  for (const node of codeNodes) {
    assert.doesNotThrow(
      () => new Function(node.parameters.jsCode),
      `invalid JavaScript in ${node.name}`,
    );
  }
});

test("HTTP response mappers accept the JSON strings returned by n8n 2.32.6", () => {
  const context = () => ({
    first: () => ({
      json: {
        identity: {
          tenant_id: "fictional-lab",
          source: "web_form",
          external_id: "lead-001",
        },
      },
    }),
  });

  const intakeMapper = new Function(
    "$json",
    "$",
    nodesByName.get("Map RelayOps response").parameters.jsCode,
  );
  const intakeOutput = intakeMapper(
    {
      statusCode: 201,
      body: JSON.stringify({
        created: true,
        item: { id: "item-001", status: "ready" },
      }),
    },
    context,
  );
  assert.equal(intakeOutput[0].json.statusCode, 201);
  assert.equal(intakeOutput[0].json.response.outcome, "created");
  assert.equal(intakeOutput[0].json.response.item_id, "item-001");

  const reconciliationMapper = new Function(
    "$json",
    "$",
    nodesByName.get("Map reconciliation response").parameters.jsCode,
  );
  const reconciliationOutput = reconciliationMapper(
    {
      statusCode: 200,
      body: JSON.stringify({
        found: true,
        item_id: "item-001",
        status: "ready",
      }),
    },
    context,
  );
  assert.equal(reconciliationOutput[0].json.statusCode, 200);
  assert.equal(reconciliationOutput[0].json.response.outcome, "resolved");
  assert.equal(reconciliationOutput[0].json.response.item_id, "item-001");
});

test("export references runtime secrets without embedding them", () => {
  assert.match(workflowText, /\$env\.RELAYOPS_WEBHOOK_TOKEN/);
  assert.match(workflowText, /\$env\.RELAYOPS_N8N_TOKEN/);
  assert.match(workflowText, /\$env\.RELAYOPS_URL/);
  assert.doesNotMatch(workflowText, /C:\\Users\\/i);
  assert.doesNotMatch(workflowText, /E:\\UpWork/i);
  assert.doesNotMatch(workflowText, /openai-site-verification/i);
  assert.doesNotMatch(workflowText, /sk-[A-Za-z0-9_-]{16,}/);
  assert.doesNotMatch(workflowText, /Bearer [A-Za-z0-9_-]{16,}/);
  assert.equal("credentials" in workflow, false);
});

test("uncertain outcomes require reconciliation before retry", () => {
  for (const name of ["Map transport failure", "Map RelayOps response"]) {
    const source = nodesByName.get(name).parameters.jsCode;
    assert.match(source, /reconcile_first/);
    assert.match(source, /safe_to_retry/);
  }
  const reconciliationSource =
    nodesByName.get("Map reconciliation response").parameters.jsCode;
  assert.match(reconciliationSource, /outcome: 'not_found'/);
  assert.match(reconciliationSource, /safe_to_retry: true/);
});
