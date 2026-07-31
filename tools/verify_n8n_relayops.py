"""Run the RelayOps n8n reference workflow against disposable local services.

This harness intentionally uses production webhook paths while keeping the n8n
profile, SQLite data, authentication values, and injected faults disposable.
It never activates or rewrites the checked-in workflow export.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / "examples" / "n8n-relayops-intake.json"
FIXTURE_DIR = REPO_ROOT / "examples" / "n8n-fixtures"
RUNTIME_ROOT = REPO_ROOT / ".relayops-runtime"
DEFAULT_REPORT = REPO_ROOT / "reports" / "n8n-relayops-e2e.json"
WORKFLOW_ID = "RlyOpsN8nRef2026"
EXPECTED_N8N_VERSION = "2.32.6"
INTAKE_PATH = "/webhook/relayops-lead"
RECONCILE_PATH = "/webhook/relayops-lead/reconcile"


class HarnessError(RuntimeError):
    """Raised when infrastructure or an assertion makes the run invalid."""


@dataclasses.dataclass
class HttpResult:
    status: int
    body: Any


@dataclasses.dataclass
class ManagedProcess:
    name: str
    process: subprocess.Popen[bytes]
    log_handle: Any
    log_path: Path

    def stop(self) -> None:
        if self.process.poll() is not None:
            self.log_handle.close()
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                check=False,
                capture_output=True,
                timeout=15,
            )
        else:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=10)
        self.log_handle.close()

    def tail(self, limit: int = 12000) -> str:
        with contextlib.suppress(OSError):
            self.log_handle.flush()
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return ""


class ThreadedHttpServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class FaultProxy:
    """Deterministic local proxy for known downstream failure modes."""

    def __init__(self, port: int, upstream_base_url: str) -> None:
        self.port = port
        self.upstream_base_url = upstream_base_url.rstrip("/")
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._server = ThreadedHttpServer(
            ("127.0.0.1", port),
            self._handler_class(),
        )
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="relayops-fault-proxy",
            daemon=True,
        )

    def _next_attempt(self, external_id: str) -> int:
        with self._lock:
            attempt = self._counts.get(external_id, 0) + 1
            self._counts[external_id] = attempt
            return attempt

    def _handler_class(self) -> type[http.server.BaseHTTPRequestHandler]:
        proxy = self

        class Handler(http.server.BaseHTTPRequestHandler):
            server_version = "RelayOpsSyntheticFaultProxy/1"
            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *args: object) -> None:
                del args

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                request_body = self.rfile.read(length)
                try:
                    parsed = json.loads(request_body)
                except json.JSONDecodeError:
                    parsed = {}
                external_id = (
                    parsed.get("external_id", "")
                    if isinstance(parsed, dict)
                    else ""
                )
                attempt = proxy._next_attempt(external_id)

                if (
                    self.path == "/api/intake"
                    and external_id == "fault-temporary-503"
                    and attempt == 1
                ):
                    self._respond_json(
                        503,
                        {"detail": "synthetic temporary upstream fault"},
                    )
                    return

                if (
                    self.path == "/api/intake"
                    and external_id == "fault-unavailable"
                    and attempt == 1
                ):
                    self.close_connection = True
                    with contextlib.suppress(OSError):
                        self.connection.shutdown(socket.SHUT_RDWR)
                    with contextlib.suppress(OSError):
                        self.connection.close()
                    return

                authorization = self.headers.get("Authorization", "")
                if (
                    self.path == "/api/intake"
                    and external_id == "fault-service-auth"
                ):
                    authorization = "Bearer synthetic-invalid-service-token"

                result = proxy._forward(
                    self.path,
                    request_body,
                    authorization=authorization,
                )

                if (
                    self.path == "/api/intake"
                    and external_id == "fault-timeout-after-commit"
                    and attempt == 1
                ):
                    time.sleep(3.2)

                self._respond_bytes(
                    result.status,
                    result.body,
                    content_type="application/json",
                )

            def _respond_json(self, status: int, payload: Any) -> None:
                self._respond_bytes(
                    status,
                    json.dumps(payload, sort_keys=True).encode(),
                    content_type="application/json",
                )

            def _respond_bytes(
                self,
                status: int,
                body: bytes,
                *,
                content_type: str,
            ) -> None:
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True

        return Handler

    def _forward(
        self,
        path: str,
        body: bytes,
        *,
        authorization: str,
    ) -> HttpResult:
        request = urllib.request.Request(
            f"{self.upstream_base_url}{path}",
            data=body,
            method="POST",
            headers={
                "Authorization": authorization,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return HttpResult(response.status, response.read())
        except urllib.error.HTTPError as error:
            return HttpResult(error.code, error.read())

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def utc_timestamp() -> str:
    return dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def executable_command(executable: Path, *arguments: str) -> list[str]:
    if os.name == "nt" and executable.suffix.lower() in {".cmd", ".bat"}:
        command_line = subprocess.list2cmdline([str(executable), *arguments])
        return [
            os.environ.get("COMSPEC", "cmd.exe"),
            "/d",
            "/s",
            "/c",
            command_line,
        ]
    return [str(executable), *arguments]


def locate_python() -> Path:
    candidates = (
        REPO_ROOT / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise HarnessError("Repo-local .venv Python was not found.")


def locate_node() -> Path:
    executable = shutil.which("node")
    if executable is None:
        raise HarnessError("Node.js was not found on PATH.")
    return Path(executable).resolve()


def locate_n8n_entrypoint() -> Path:
    entrypoint = (
        REPO_ROOT
        / "tools"
        / "n8n-runtime"
        / "node_modules"
        / "n8n"
        / "bin"
        / "n8n"
    )
    if not entrypoint.is_file():
        raise HarnessError("Pinned repo-local n8n runtime was not found.")
    return entrypoint


def n8n_command(
    node_executable: Path,
    n8n_entrypoint: Path,
    *arguments: str,
) -> list[str]:
    return [str(node_executable), str(n8n_entrypoint), *arguments]


def start_process(
    name: str,
    command: list[str],
    *,
    environment: Mapping[str, str],
    runtime_dir: Path,
) -> ManagedProcess:
    log_path = runtime_dir / "logs" / f"{name}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("wb")
    creation_flags = (
        subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    )
    process = subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        env=dict(environment),
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=creation_flags,
        start_new_session=os.name != "nt",
    )
    return ManagedProcess(name, process, log_handle, log_path)


def run_command(
    command: list[str],
    *,
    environment: Mapping[str, str],
    timeout: int = 180,
) -> str:
    completed = subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=dict(environment),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    output = f"{completed.stdout}\n{completed.stderr}".strip()
    if completed.returncode != 0:
        raise HarnessError(
            f"Command failed with exit code {completed.returncode}: {output[-2500:]}"
        )
    return output


def request_json(
    method: str,
    url: str,
    *,
    payload: Any | None = None,
    token: str | None = None,
    timeout: float = 15,
) -> HttpResult:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_body = response.read()
            return HttpResult(response.status, decode_body(raw_body))
    except urllib.error.HTTPError as error:
        return HttpResult(error.code, decode_body(error.read()))


def decode_body(raw_body: bytes) -> Any:
    if not raw_body:
        return None
    text = raw_body.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def wait_for_http(
    process: ManagedProcess,
    url: str,
    *,
    timeout: float = 90,
) -> HttpResult:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if process.process.poll() is not None:
            raise HarnessError(
                f"{process.name} exited before readiness.\n{process.tail()}"
            )
        try:
            result = request_json("GET", url, timeout=1)
            if 200 <= result.status < 500:
                return result
        except (OSError, urllib.error.URLError) as error:
            last_error = str(error)
        time.sleep(0.25)
    raise HarnessError(
        f"{process.name} did not become ready: {last_error}\n{process.tail()}"
    )


def wait_for_webhook(
    process: ManagedProcess,
    url: str,
    *,
    payload: Any,
    timeout: float = 180,
) -> None:
    """Wait until an active workflow has registered its production webhook."""
    deadline = time.monotonic() + timeout
    last_result: HttpResult | None = None
    while time.monotonic() < deadline:
        if process.process.poll() is not None:
            raise HarnessError(
                f"{process.name} exited before webhook registration.\n"
                f"{process.tail()}"
            )
        try:
            last_result = request_json(
                "POST",
                url,
                payload=payload,
                token="synthetic-readiness-probe",
                timeout=3,
            )
            if last_result.status == 401:
                body = require_body(last_result)
                if body.get("code") == "invalid_authentication":
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(1)
    observed = (
        "no response"
        if last_result is None
        else f"HTTP {last_result.status}: {last_result.body!r}"
    )
    raise HarnessError(
        f"{process.name} did not register the production webhook; last {observed}.\n"
        f"{process.tail()}"
    )


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise HarnessError(message)


def require_body(result: HttpResult) -> dict[str, Any]:
    require(
        isinstance(result.body, dict),
        f"Expected an object response, got {type(result.body).__name__}.",
    )
    return result.body


def assert_outcome(
    result: HttpResult,
    *,
    status: int,
    outcome: str,
    code: str | None = None,
) -> dict[str, Any]:
    require(
        result.status == status,
        f"Expected HTTP {status}, got {result.status}: {result.body!r}",
    )
    body = require_body(result)
    require(
        body.get("outcome") == outcome,
        f"Expected outcome {outcome!r}, got {body!r}",
    )
    if code is not None:
        require(
            body.get("code") == code,
            f"Expected code {code!r}, got {body!r}",
        )
    return body


def public_case_detail(result: HttpResult) -> dict[str, Any]:
    body = result.body if isinstance(result.body, dict) else {}
    detail: dict[str, Any] = {"http_status": result.status}
    for field in (
        "outcome",
        "code",
        "created",
        "found",
        "safe_to_retry",
        "reconcile_first",
        "item_id",
        "item_status",
    ):
        if field in body:
            detail[field] = body[field]
    if isinstance(body.get("fields"), list):
        detail["fields"] = body["fields"]
    return detail


def fixture_identity(payload: dict[str, Any]) -> dict[str, str]:
    return {
        "tenant_id": payload["tenant_id"],
        "source": "web_form",
        "external_id": payload["external_id"],
    }


def load_export(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    workflows = payload if isinstance(payload, list) else [payload]
    require(len(workflows) == 1, "Expected one workflow in n8n export.")
    workflow = workflows[0]
    require(
        isinstance(workflow, dict),
        "Exported n8n workflow must be a JSON object.",
    )
    require(
        workflow.get("id") == WORKFLOW_ID,
        "Disposable n8n export has the wrong workflow ID.",
    )
    return workflow


def require_single_owner_mapping(runtime_dir: Path) -> None:
    database_path = runtime_dir / "n8n-profile" / ".n8n" / "database.sqlite"
    require(
        database_path.is_file(),
        "Disposable n8n database was not created.",
    )
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            (
                'SELECT "role" FROM "shared_workflow" '
                'WHERE "workflowId" = ?'
            ),
            (WORKFLOW_ID,),
        ).fetchall()
    require(
        rows == [("workflow:owner",)],
        "Imported workflow must have exactly one workflow:owner mapping.",
    )


def webhook_paths(workflow: Mapping[str, Any]) -> set[str]:
    nodes = workflow.get("nodes")
    require(isinstance(nodes, list), "Published workflow nodes are missing.")
    return {
        str(node.get("parameters", {}).get("path"))
        for node in nodes
        if isinstance(node, dict)
        and node.get("type") == "n8n-nodes-base.webhook"
    }


def sanitize_message(message: str, runtime_dir: Path, runtime_secrets: list[str]) -> str:
    sanitized = message
    for value in runtime_secrets:
        sanitized = sanitized.replace(value, "<redacted>")
    for path, replacement in (
        (runtime_dir, "<runtime>"),
        (REPO_ROOT, "<repo>"),
    ):
        sanitized = sanitized.replace(str(path), replacement)
        sanitized = sanitized.replace(str(path).replace("\\", "/"), replacement)
    sanitized = re.sub(
        r"(?i)\b[a-z]:\\[^\r\n\"']+",
        "<absolute-path>",
        sanitized,
    )
    return sanitized[-1500:]


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def n8n_environment(
    runtime_dir: Path,
    *,
    n8n_port: int,
    relayops_url: str,
    webhook_token: str,
    relayops_token: str,
    encryption_key: str,
) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "N8N_USER_FOLDER": str(runtime_dir / "n8n-profile"),
            "N8N_PORT": str(n8n_port),
            "N8N_LISTEN_ADDRESS": "127.0.0.1",
            "N8N_HOST": "127.0.0.1",
            "N8N_PROTOCOL": "http",
            "N8N_SECURE_COOKIE": "false",
            "N8N_ENCRYPTION_KEY": encryption_key,
            "N8N_BLOCK_ENV_ACCESS_IN_NODE": "false",
            "N8N_DIAGNOSTICS_ENABLED": "false",
            "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
            "N8N_PERSONALIZATION_ENABLED": "false",
            "N8N_TEMPLATES_ENABLED": "false",
            "N8N_COMMUNITY_PACKAGES_ENABLED": "false",
            "N8N_USE_WORKFLOW_PUBLICATION_SERVICE": "false",
            "EXECUTIONS_MODE": "regular",
            "N8N_DISABLE_PRODUCTION_MAIN_PROCESS": "false",
            "N8N_LOG_LEVEL": "info",
            "N8N_LOG_FORMAT": "text",
            "WEBHOOK_URL": f"http://127.0.0.1:{n8n_port}/",
            "RELAYOPS_URL": relayops_url,
            "RELAYOPS_WEBHOOK_TOKEN": webhook_token,
            "RELAYOPS_N8N_TOKEN": relayops_token,
        }
    )
    return environment


def relayops_environment(
    runtime_dir: Path,
    *,
    relayops_token: str,
) -> dict[str, str]:
    environment = os.environ.copy()
    python_path = str(REPO_ROOT / "src")
    existing_python_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        f"{python_path}{os.pathsep}{existing_python_path}"
        if existing_python_path
        else python_path
    )
    environment.update(
        {
            "WORKFLOW_DB_PATH": str(runtime_dir / "relayops.db"),
            "WORKFLOW_CLASSIFIER_PROVIDER": "rules",
            "WORKFLOW_ACTION_PROVIDER": "dry_run",
            "RELAYOPS_N8N_TOKEN": relayops_token,
        }
    )
    return environment


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify RelayOps through live n8n production webhooks.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT,
        help="Sanitized JSON report path.",
    )
    return parser.parse_args()


def main() -> int:
    arguments = parse_arguments()
    report_path = arguments.report
    if not report_path.is_absolute():
        report_path = (REPO_ROOT / report_path).resolve()

    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    runtime_dir = Path(
        tempfile.mkdtemp(prefix="n8n-e2e-", dir=RUNTIME_ROOT)
    ).resolve()
    webhook_token = f"wh_{secrets.token_urlsafe(32)}"
    relayops_token = f"svc_{secrets.token_urlsafe(32)}"
    encryption_key = f"enc_{secrets.token_urlsafe(32)}"
    owner_password = f"A9!{secrets.token_urlsafe(24)}"
    runtime_secrets = [
        webhook_token,
        relayops_token,
        encryption_key,
        owner_password,
    ]

    cases: list[dict[str, Any]] = []
    infrastructure_errors: list[str] = []
    lifecycle: dict[str, Any] = {
        "checked_in_initially_inactive": False,
        "imported_inactive": False,
        "imported_version_pinned": False,
        "owner_mapping_present": False,
        "temporarily_published": False,
        "published_version_matches": False,
        "published_webhooks_present": False,
        "both_webhooks_registered": False,
        "final_export_inactive": False,
        "checked_in_final_inactive": False,
    }
    n8n_process: ManagedProcess | None = None
    relayops_process: ManagedProcess | None = None
    fault_proxy: FaultProxy | None = None
    imported = False

    n8n_port = find_free_port()
    relayops_port = find_free_port()
    proxy_port = find_free_port()
    n8n_base_url = f"http://127.0.0.1:{n8n_port}"
    relayops_base_url = f"http://127.0.0.1:{relayops_port}"
    proxy_base_url = f"http://127.0.0.1:{proxy_port}"

    def record_case(name: str, operation: Callable[[], dict[str, Any]]) -> None:
        started = time.monotonic()
        try:
            detail = operation()
            cases.append(
                {
                    "name": name,
                    "passed": True,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    **detail,
                }
            )
            print(f"PASS {name}", flush=True)
        except Exception as error:  # noqa: BLE001
            cases.append(
                {
                    "name": name,
                    "passed": False,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "error": sanitize_message(
                        str(error),
                        runtime_dir,
                        runtime_secrets,
                    ),
                }
            )
            print(f"FAIL {name}: {error}", flush=True)

    try:
        checked_in = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
        require(
            checked_in.get("id") == WORKFLOW_ID,
            "Checked-in workflow has the wrong stable ID.",
        )
        require(
            checked_in.get("active") is False,
            "Checked-in workflow must remain inactive.",
        )
        lifecycle["checked_in_initially_inactive"] = True

        python_executable = locate_python()
        node_executable = locate_node()
        n8n_entrypoint = locate_n8n_entrypoint()
        n8n_env = n8n_environment(
            runtime_dir,
            n8n_port=n8n_port,
            relayops_url=proxy_base_url,
            webhook_token=webhook_token,
            relayops_token=relayops_token,
            encryption_key=encryption_key,
        )
        relayops_env = relayops_environment(
            runtime_dir,
            relayops_token=relayops_token,
        )

        version_output = run_command(
            n8n_command(node_executable, n8n_entrypoint, "--version"),
            environment=n8n_env,
        )
        version = version_output.splitlines()[-1].strip()
        require(
            version == EXPECTED_N8N_VERSION,
            f"Expected n8n {EXPECTED_N8N_VERSION}, got {version!r}.",
        )

        print("Bootstrapping disposable n8n owner...", flush=True)
        n8n_process = start_process(
            "n8n-bootstrap",
            n8n_command(node_executable, n8n_entrypoint, "start"),
            environment=n8n_env,
            runtime_dir=runtime_dir,
        )
        wait_for_http(
            n8n_process,
            f"{n8n_base_url}/healthz",
            timeout=180,
        )
        setup_result = request_json(
            "POST",
            f"{n8n_base_url}/rest/owner/setup",
            payload={
                "email": "relayops.verifier@example.com",
                "firstName": "RelayOps",
                "lastName": "Verifier",
                "password": owner_password,
            },
        )
        if setup_result.status not in {200, 201}:
            setup_text = json.dumps(setup_result.body, sort_keys=True).lower()
            require(
                setup_result.status == 400
                and "already"
                in setup_text
                and "setup" in setup_text,
                (
                    "Disposable n8n owner setup failed: "
                    f"{setup_result.status} {setup_result.body!r}"
                ),
            )
        n8n_process.stop()
        n8n_process = None

        print("Importing inactive workflow into disposable n8n DB...", flush=True)
        run_command(
            n8n_command(
                node_executable,
                n8n_entrypoint,
                "import:workflow",
                f"--input={WORKFLOW_PATH}",
            ),
            environment=n8n_env,
        )
        imported = True
        prepublish_export = runtime_dir / "prepublish-workflow.json"
        run_command(
            n8n_command(
                node_executable,
                n8n_entrypoint,
                "export:workflow",
                f"--id={WORKFLOW_ID}",
                f"--output={prepublish_export}",
                "--pretty",
            ),
            environment=n8n_env,
        )
        imported_workflow = load_export(prepublish_export)
        require(
            imported_workflow.get("active") is False,
            "Imported disposable workflow was unexpectedly active.",
        )
        require(
            imported_workflow.get("activeVersionId") in (None, ""),
            "Imported workflow unexpectedly retained an active version.",
        )
        require(
            imported_workflow.get("isArchived") is False,
            "Imported workflow was unexpectedly archived.",
        )
        imported_version_id = imported_workflow.get("versionId")
        require(
            isinstance(imported_version_id, str) and bool(imported_version_id),
            "Imported workflow did not expose a version ID.",
        )
        lifecycle["imported_inactive"] = True
        lifecycle["imported_version_pinned"] = True
        require_single_owner_mapping(runtime_dir)
        lifecycle["owner_mapping_present"] = True

        run_command(
            n8n_command(
                node_executable,
                n8n_entrypoint,
                "publish:workflow",
                f"--id={WORKFLOW_ID}",
                f"--versionId={imported_version_id}",
            ),
            environment=n8n_env,
        )
        published_export = runtime_dir / "published-workflow.json"
        run_command(
            n8n_command(
                node_executable,
                n8n_entrypoint,
                "export:workflow",
                f"--id={WORKFLOW_ID}",
                f"--output={published_export}",
                "--published",
                "--pretty",
            ),
            environment=n8n_env,
        )
        published_workflow = load_export(published_export)
        require(
            published_workflow.get("active") is True,
            "Disposable n8n publish did not activate the workflow.",
        )
        require(
            published_workflow.get("activeVersionId") == imported_version_id,
            "Published workflow did not activate the imported version.",
        )
        require(
            published_workflow.get("versionId") == imported_version_id,
            "Published export does not match the imported version.",
        )
        require(
            published_workflow.get("isArchived") is False,
            "Published workflow was unexpectedly archived.",
        )
        require(
            webhook_paths(published_workflow)
            == {"relayops-lead", "relayops-lead/reconcile"},
            "Published export does not contain both expected webhook paths.",
        )
        lifecycle["temporarily_published"] = True
        lifecycle["published_version_matches"] = True
        lifecycle["published_webhooks_present"] = True

        relayops_process = start_process(
            "relayops",
            executable_command(
                python_executable,
                "-m",
                "uvicorn",
                "workflow_console.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(relayops_port),
            ),
            environment=relayops_env,
            runtime_dir=runtime_dir,
        )
        relayops_health = wait_for_http(
            relayops_process,
            f"{relayops_base_url}/health",
        )
        relayops_health_body = require_body(relayops_health)
        require(
            relayops_health_body.get("intake_auth_required") is True,
            "RelayOps did not enable the n8n authentication boundary.",
        )
        require(
            relayops_health_body.get("external_actions") is False,
            "External RelayOps actions must stay disabled in verification.",
        )

        fault_proxy = FaultProxy(proxy_port, relayops_base_url)
        fault_proxy.start()

        n8n_process = start_process(
            "n8n-live",
            n8n_command(node_executable, n8n_entrypoint, "start"),
            environment=n8n_env,
            runtime_dir=runtime_dir,
        )
        wait_for_http(n8n_process, f"{n8n_base_url}/healthz")

        intake_url = f"{n8n_base_url}{INTAKE_PATH}"
        reconcile_url = f"{n8n_base_url}{RECONCILE_PATH}"
        valid_payload = load_fixture("valid-intake.json")
        wait_for_webhook(
            n8n_process,
            intake_url,
            payload=valid_payload,
        )
        wait_for_webhook(
            n8n_process,
            reconcile_url,
            payload=fixture_identity(valid_payload),
        )
        lifecycle["both_webhooks_registered"] = True
        valid_item_id: str | None = None

        def valid_case() -> dict[str, Any]:
            nonlocal valid_item_id
            result = request_json(
                "POST",
                intake_url,
                payload=valid_payload,
                token=webhook_token,
            )
            body = assert_outcome(result, status=201, outcome="created")
            require(body.get("created") is True, "Valid intake was not created.")
            require(
                isinstance(body.get("item_id"), str),
                "Valid intake did not return an item ID.",
            )
            valid_item_id = body["item_id"]
            return public_case_detail(result)

        record_case("valid intake", valid_case)

        def valid_reconciliation_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(valid_payload)},
                token=webhook_token,
            )
            body = assert_outcome(result, status=200, outcome="resolved")
            require(
                body.get("item_id") == valid_item_id,
                "Reconciliation returned a different item.",
            )
            require(body.get("safe_to_retry") is False, "Resolved event is retryable.")
            return public_case_detail(result)

        record_case("successful reconciliation", valid_reconciliation_case)

        def duplicate_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=valid_payload,
                token=webhook_token,
            )
            body = assert_outcome(result, status=200, outcome="duplicate")
            require(body.get("created") is False, "Duplicate was reported as created.")
            require(
                body.get("item_id") == valid_item_id,
                "Duplicate returned a different item.",
            )
            return public_case_detail(result)

        record_case("duplicate delivery", duplicate_case)

        def identity_conflict_case() -> dict[str, Any]:
            conflict_result = request_json(
                "POST",
                intake_url,
                payload=load_fixture("identity-conflict.json"),
                token=webhook_token,
            )
            conflict_body = assert_outcome(
                conflict_result,
                status=409,
                outcome="conflict",
                code="external_event_identity_conflict",
            )
            require(
                conflict_body.get("safe_to_retry") is False,
                "Changed content for an existing identity was retryable.",
            )

            duplicate_result = request_json(
                "POST",
                intake_url,
                payload=valid_payload,
                token=webhook_token,
            )
            duplicate_body = assert_outcome(
                duplicate_result,
                status=200,
                outcome="duplicate",
            )
            require(
                duplicate_body.get("item_id") == valid_item_id,
                "Conflict changed the item returned by the original payload.",
            )

            reconcile_result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(valid_payload)},
                token=webhook_token,
            )
            reconcile_body = assert_outcome(
                reconcile_result,
                status=200,
                outcome="resolved",
            )
            require(
                reconcile_body.get("item_id") == valid_item_id,
                "Conflict changed the reconciled original item.",
            )
            return {
                "changed_payload": public_case_detail(conflict_result),
                "original_duplicate": public_case_detail(duplicate_result),
                "reconciliation": public_case_detail(reconcile_result),
            }

        record_case(
            "changed payload cannot reuse event identity",
            identity_conflict_case,
        )

        def missing_fields_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=load_fixture("missing-fields.json"),
                token=webhook_token,
            )
            body = assert_outcome(
                result,
                status=400,
                outcome="rejected",
                code="invalid_payload",
            )
            fields = set(body.get("fields", []))
            require(
                {"subject", "body", "received_at"} <= fields,
                f"Missing-field response was incomplete: {sorted(fields)!r}",
            )
            return public_case_detail(result)

        record_case("missing fields rejected", missing_fields_case)

        def malformed_object_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=load_fixture("malformed-object.json"),
                token=webhook_token,
            )
            assert_outcome(
                result,
                status=400,
                outcome="rejected",
                code="malformed_payload",
            )
            return public_case_detail(result)

        record_case("malformed object rejected", malformed_object_case)

        def invalid_caller_auth_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=valid_payload,
                token="synthetic-invalid-caller-token",
            )
            assert_outcome(
                result,
                status=401,
                outcome="rejected",
                code="invalid_authentication",
            )
            return public_case_detail(result)

        record_case("invalid caller authentication", invalid_caller_auth_case)

        def missing_caller_auth_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=valid_payload,
            )
            assert_outcome(
                result,
                status=401,
                outcome="rejected",
                code="invalid_authentication",
            )
            return public_case_detail(result)

        record_case("missing caller authentication", missing_caller_auth_case)

        def service_auth_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=load_fixture("service-auth-failure.json"),
                token=webhook_token,
            )
            body = assert_outcome(
                result,
                status=502,
                outcome="configuration_error",
                code="relayops_authentication_failed",
            )
            require(body.get("safe_to_retry") is False, "Auth failure was retryable.")
            return public_case_detail(result)

        record_case("RelayOps service authentication failure", service_auth_case)

        def backend_validation_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=load_fixture("relayops-validation-rejected.json"),
                token=webhook_token,
            )
            body = assert_outcome(
                result,
                status=422,
                outcome="rejected",
                code="relayops_validation_rejected",
            )
            require(
                "tenant_id" in set(body.get("fields", [])),
                "RelayOps validation fields did not identify tenant_id.",
            )
            return public_case_detail(result)

        record_case("actual RelayOps validation rejection", backend_validation_case)

        timeout_payload = load_fixture("timeout-after-commit.json")

        def timeout_after_commit_case() -> dict[str, Any]:
            intake_result = request_json(
                "POST",
                intake_url,
                payload=timeout_payload,
                token=webhook_token,
            )
            intake_body = assert_outcome(
                intake_result,
                status=504,
                outcome="unknown",
                code="relayops_timeout",
            )
            require(
                intake_body.get("reconcile_first") is True,
                "Timeout did not require reconciliation.",
            )
            require(
                intake_body.get("safe_to_retry") is False,
                "Unknown timeout was incorrectly retryable.",
            )
            reconcile_result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(timeout_payload)},
                token=webhook_token,
            )
            reconcile_body = assert_outcome(
                reconcile_result,
                status=200,
                outcome="resolved",
            )
            require(
                reconcile_body.get("found") is True,
                "Committed timeout event was not found.",
            )
            return {
                "intake": public_case_detail(intake_result),
                "reconciliation": public_case_detail(reconcile_result),
            }

        record_case(
            "delayed headers after commit reconciled",
            timeout_after_commit_case,
        )

        temporary_payload = load_fixture("temporary-failure.json")

        def temporary_failure_case() -> dict[str, Any]:
            first_result = request_json(
                "POST",
                intake_url,
                payload=temporary_payload,
                token=webhook_token,
            )
            first_body = assert_outcome(
                first_result,
                status=503,
                outcome="unknown",
                code="relayops_temporarily_unavailable",
            )
            require(
                first_body.get("safe_to_retry") is False,
                "Unreconciled temporary failure was retryable.",
            )
            miss_result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(temporary_payload)},
                token=webhook_token,
            )
            miss_body = assert_outcome(
                miss_result,
                status=404,
                outcome="not_found",
            )
            require(
                miss_body.get("safe_to_retry") is True,
                "Confirmed reconciliation miss was not retryable.",
            )
            retry_result = request_json(
                "POST",
                intake_url,
                payload=temporary_payload,
                token=webhook_token,
            )
            retry_body = assert_outcome(
                retry_result,
                status=201,
                outcome="created",
            )
            final_result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(temporary_payload)},
                token=webhook_token,
            )
            final_body = assert_outcome(
                final_result,
                status=200,
                outcome="resolved",
            )
            require(
                retry_body.get("item_id") == final_body.get("item_id"),
                "Safe retry and final reconciliation returned different items.",
            )
            return {
                "first_attempt": public_case_detail(first_result),
                "reconciliation_miss": public_case_detail(miss_result),
                "same_identity_retry": public_case_detail(retry_result),
                "final_reconciliation": public_case_detail(final_result),
            }

        record_case(
            "temporary 503 reconciled before safe retry",
            temporary_failure_case,
        )

        unavailable_payload = load_fixture("unavailable.json")

        def unavailable_case() -> dict[str, Any]:
            result = request_json(
                "POST",
                intake_url,
                payload=unavailable_payload,
                token=webhook_token,
            )
            body = assert_outcome(
                result,
                status=503,
                outcome="unknown",
                code="relayops_unavailable",
            )
            require(body.get("reconcile_first") is True, "No reconcile-first flag.")
            require(body.get("safe_to_retry") is False, "Unknown event was retryable.")
            miss_result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(unavailable_payload)},
                token=webhook_token,
            )
            miss_body = assert_outcome(
                miss_result,
                status=404,
                outcome="not_found",
            )
            require(
                miss_body.get("safe_to_retry") is True,
                "Unavailable-event reconciliation miss was not retryable.",
            )
            return {
                "intake": public_case_detail(result),
                "reconciliation": public_case_detail(miss_result),
            }

        record_case("connection unavailable", unavailable_case)

        concurrent_payload = load_fixture("concurrent-delivery.json")

        def concurrent_case() -> dict[str, Any]:
            request_count = 8
            barrier = threading.Barrier(request_count)

            def deliver() -> HttpResult:
                barrier.wait(timeout=5)
                return request_json(
                    "POST",
                    intake_url,
                    payload=concurrent_payload,
                    token=webhook_token,
                    timeout=30,
                )

            with concurrent.futures.ThreadPoolExecutor(
                max_workers=request_count
            ) as executor:
                futures = [executor.submit(deliver) for _ in range(request_count)]
                results = [future.result(timeout=40) for future in futures]

            statuses = [result.status for result in results]
            bodies = [require_body(result) for result in results]
            require(
                statuses.count(201) == 1,
                f"Expected one concurrent create, got statuses {statuses!r}.",
            )
            require(
                statuses.count(200) == request_count - 1,
                f"Expected duplicate responses, got statuses {statuses!r}.",
            )
            outcomes = [body.get("outcome") for body in bodies]
            require(
                outcomes.count("created") == 1
                and outcomes.count("duplicate") == request_count - 1,
                f"Unexpected concurrent outcomes: {outcomes!r}",
            )
            item_ids = {body.get("item_id") for body in bodies}
            require(
                len(item_ids) == 1 and None not in item_ids,
                f"Concurrent requests returned different items: {item_ids!r}",
            )
            reconcile_result = request_json(
                "POST",
                reconcile_url,
                payload={"identity": fixture_identity(concurrent_payload)},
                token=webhook_token,
            )
            reconcile_body = assert_outcome(
                reconcile_result,
                status=200,
                outcome="resolved",
            )
            require(
                reconcile_body.get("item_id") in item_ids,
                "Concurrent event reconciliation returned a different item.",
            )
            return {
                "request_count": request_count,
                "created_count": statuses.count(201),
                "duplicate_count": statuses.count(200),
                "unique_item_count": len(item_ids),
                "reconciliation": public_case_detail(reconcile_result),
            }

        record_case("concurrent same-event delivery", concurrent_case)

    except Exception as error:  # noqa: BLE001
        infrastructure_errors.append(
            sanitize_message(str(error), runtime_dir, runtime_secrets)
        )
        print(f"HARNESS ERROR: {error}", flush=True)
    finally:
        if n8n_process is not None:
            n8n_process.stop()
            n8n_process = None

        if imported:
            try:
                node_executable = locate_node()
                n8n_entrypoint = locate_n8n_entrypoint()
                final_n8n_env = n8n_environment(
                    runtime_dir,
                    n8n_port=n8n_port,
                    relayops_url=proxy_base_url,
                    webhook_token=webhook_token,
                    relayops_token=relayops_token,
                    encryption_key=encryption_key,
                )
                run_command(
                    n8n_command(
                        node_executable,
                        n8n_entrypoint,
                        "unpublish:workflow",
                        f"--id={WORKFLOW_ID}",
                    ),
                    environment=final_n8n_env,
                )
                final_export = runtime_dir / "final-workflow.json"
                run_command(
                    n8n_command(
                        node_executable,
                        n8n_entrypoint,
                        "export:workflow",
                        f"--id={WORKFLOW_ID}",
                        f"--output={final_export}",
                        "--pretty",
                    ),
                    environment=final_n8n_env,
                )
                final_workflow = load_export(final_export)
                require(
                    final_workflow.get("active") is False,
                    "Final disposable workflow export remained active.",
                )
                lifecycle["final_export_inactive"] = True
            except Exception as error:  # noqa: BLE001
                infrastructure_errors.append(
                    sanitize_message(str(error), runtime_dir, runtime_secrets)
                )

        if fault_proxy is not None:
            fault_proxy.stop()
        if relayops_process is not None:
            relayops_process.stop()

        try:
            checked_in_final = json.loads(
                WORKFLOW_PATH.read_text(encoding="utf-8")
            )
            lifecycle["checked_in_final_inactive"] = (
                checked_in_final.get("active") is False
            )
            if not lifecycle["checked_in_final_inactive"]:
                infrastructure_errors.append(
                    "Checked-in workflow was active at final verification."
                )
        except (OSError, json.JSONDecodeError) as error:
            infrastructure_errors.append(
                sanitize_message(str(error), runtime_dir, runtime_secrets)
            )

        failed_cases = sum(not case["passed"] for case in cases)
        report = {
            "schema_version": 1,
            "generated_at": utc_timestamp(),
            "harness": "tools/verify_n8n_relayops.py",
            "command": (
                ".venv/Scripts/python.exe tools/verify_n8n_relayops.py"
            ),
            "n8n_version": EXPECTED_N8N_VERSION,
            "workflow_id": WORKFLOW_ID,
            "runtime": {
                "profile": "disposable",
                "credentials": "runtime-only synthetic values",
                "data": "synthetic fixtures only",
                "external_actions_enabled": False,
            },
            "lifecycle": lifecycle,
            "cases": cases,
            "summary": {
                "passed": len(cases) - failed_cases,
                "failed": failed_cases,
                "infrastructure_errors": len(infrastructure_errors),
                "success": failed_cases == 0 and not infrastructure_errors,
            },
            "infrastructure_errors": infrastructure_errors,
        }
        write_report(report_path, report)
        shutil.rmtree(runtime_dir, ignore_errors=True)

    success = (
        all(case["passed"] for case in cases)
        and bool(cases)
        and not infrastructure_errors
        and all(
            lifecycle[key]
            for key in (
                "checked_in_initially_inactive",
                "imported_inactive",
                "imported_version_pinned",
                "owner_mapping_present",
                "temporarily_published",
                "published_version_matches",
                "published_webhooks_present",
                "both_webhooks_registered",
                "final_export_inactive",
                "checked_in_final_inactive",
            )
        )
    )
    print(
        (
            f"Sanitized report: {report_path.relative_to(REPO_ROOT)} "
            f"({'PASS' if success else 'FAIL'})"
        ),
        flush=True,
    )
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
