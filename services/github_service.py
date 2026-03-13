"""
GitHub Service
==============
All calls to the GitHub REST API live here.

Functions:
  exchange_code_for_token  – OAuth step: code → access token
  get_github_user          – fetch the authenticated user's profile
  create_student_repo      – create a new repo and push template files
  get_latest_workflow_run  – fetch the most recent Actions run for a repo
  download_test_report     – download the pytest JSON artifact from a run
"""

import base64
import json
import logging
import time
import zipfile
import io
from typing import Optional

import requests

logger = logging.getLogger(__name__)

# Base URL for the GitHub REST API
GITHUB_API = "https://api.github.com"


# ---------------------------------------------------------------------------
# OAuth Helpers
# ---------------------------------------------------------------------------

def exchange_code_for_token(code: str, client_id: str, client_secret: str) -> Optional[str]:
    """
    Exchange the temporary OAuth authorization code for a long-lived access token.
    GitHub's token endpoint returns either JSON or form-encoded data.
    """
    resp = requests.post(
        "https://github.com/login/oauth/access_token",
        headers={"Accept": "application/json"},
        json={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
        },
        timeout=15,
    )
    if resp.status_code != 200:
        logger.error("Token exchange failed: %s", resp.text)
        return None

    data = resp.json()
    token = data.get("access_token")
    if not token:
        logger.error("No access_token in response: %s", data)
    return token


def get_github_user(access_token: str) -> Optional[dict]:
    """
    Fetch the authenticated user's public profile from GitHub.
    Returns a dict with at least 'login' (username) and 'id'.
    """
    resp = _github_get("/user", access_token)
    if resp is None:
        logger.error("Failed to fetch GitHub user")
    return resp


# ---------------------------------------------------------------------------
# Repository Creation
# ---------------------------------------------------------------------------

# Template files that will be pushed into every student repo.
# Stored inline here so the platform is self-contained.
TEMPLATE_FILES = {
    # Student-facing starter code – they must implement the /login endpoint
    "app.py": '''\
"""
Lab: Authentication API
=======================
Your task: implement a working /login endpoint.

Requirements (these are tested by pytest):
  POST /login
    Body: {"username": "...", "password": "..."}
    Returns 200 + {"token": "<any-string>"} when credentials are valid
    Returns 401 when credentials are invalid

Valid credentials for this lab:
  username: "student"
  password: "secret"
"""

from flask import Flask, request, jsonify

app = Flask(__name__)

# ── TODO: implement this endpoint ──────────────────────────────────────────

@app.route("/login", methods=["POST"])
def login():
    """Return a token when credentials are correct, 401 otherwise."""
    # Replace this with your implementation
    return jsonify({"error": "Not implemented"}), 501


# ── Extra endpoints (already implemented – do not modify) ──────────────────

@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/")
def index():
    return jsonify({"message": "Auth Lab API"})


if __name__ == "__main__":
    app.run(debug=True, port=8080)
''',

    # Dependencies
    "requirements.txt": """\
flask>=3.0
pytest>=8.0
pytest-json-report>=1.5
requests>=2.31
""",

    # pytest test suite – 10 tests covering the login endpoint
    "tests/test_auth.py": '''\
"""
Test Suite: Authentication API
===============================
10 tests that cover the /login endpoint.
The CI pipeline runs these and the score is based on how many pass.
"""

import pytest
import json
import sys
import os

# Make sure the app module is importable from the repo root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app as flask_app


@pytest.fixture
def client():
    """Create a test client for the Flask app."""
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as c:
        yield c


# ── Health / Smoke Tests ────────────────────────────────────────────────────

def test_health_endpoint(client):
    """The /health endpoint should return 200."""
    resp = client.get("/health")
    assert resp.status_code == 200


def test_health_returns_json(client):
    """The /health endpoint should return valid JSON."""
    resp = client.get("/health")
    data = json.loads(resp.data)
    assert "status" in data


# ── Login – Happy Path ──────────────────────────────────────────────────────

def test_login_valid_credentials_returns_200(client):
    """POST /login with valid creds should return 200."""
    resp = client.post(
        "/login",
        json={"username": "student", "password": "secret"},
    )
    assert resp.status_code == 200


def test_login_valid_credentials_returns_token(client):
    """Response body must contain a 'token' key."""
    resp = client.post(
        "/login",
        json={"username": "student", "password": "secret"},
    )
    data = json.loads(resp.data)
    assert "token" in data


def test_login_token_is_non_empty(client):
    """The token value must not be empty."""
    resp = client.post(
        "/login",
        json={"username": "student", "password": "secret"},
    )
    data = json.loads(resp.data)
    assert data["token"]


def test_login_accepts_content_type_json(client):
    """Endpoint must accept application/json."""
    resp = client.post(
        "/login",
        data=json.dumps({"username": "student", "password": "secret"}),
        content_type="application/json",
    )
    assert resp.status_code == 200


# ── Login – Error Cases ─────────────────────────────────────────────────────

def test_login_wrong_password_returns_401(client):
    """Wrong password must return 401 Unauthorized."""
    resp = client.post(
        "/login",
        json={"username": "student", "password": "wrong"},
    )
    assert resp.status_code == 401


def test_login_wrong_username_returns_401(client):
    """Unknown username must return 401."""
    resp = client.post(
        "/login",
        json={"username": "hacker", "password": "secret"},
    )
    assert resp.status_code == 401


def test_login_missing_body_does_not_crash(client):
    """Empty body should return 4xx, not 500."""
    resp = client.post("/login", json={})
    assert resp.status_code in (400, 401, 422)


def test_login_returns_json_on_error(client):
    """Error response should still be JSON."""
    resp = client.post(
        "/login",
        json={"username": "bad", "password": "bad"},
    )
    # Should be parseable JSON
    data = json.loads(resp.data)
    assert isinstance(data, dict)
''',

    # GitHub Actions workflow – runs pytest on every push
    ".github/workflows/test.yml": """\
name: Run Lab Tests

on:
  push:
    branches: ["**"]
  pull_request:
    branches: ["**"]

jobs:
  test:
    runs-on: ubuntu-latest

    steps:
      # 1. Check out student code
      - name: Checkout code
        uses: actions/checkout@v4

      # 2. Set up Python 3.11
      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      # 3. Install all dependencies from requirements.txt
      - name: Install dependencies
        run: pip install -r requirements.txt

      # 4. Run pytest and produce a machine-readable JSON report
      #    The report is used by the lab server to calculate the score.
      - name: Run tests
        run: |
          pytest tests/ \\
            --json-report \\
            --json-report-file=test-report.json \\
            -v
        continue-on-error: true   # keep going even if some tests fail

      # 5. Upload the JSON report as a build artifact so our server can fetch it
      - name: Upload test report
        uses: actions/upload-artifact@v4
        if: always()
        with:
          name: test-report
          path: test-report.json
          retention-days: 7
""",
}


def create_student_repo(access_token: str, repo_name: str) -> Optional[dict]:
    """
    1. Create a new private repository in the student's GitHub account.
    2. Push all template files into it via the Contents API.

    Returns the repository data dict on success, or None on failure.
    """
    # --- Create the repository ---
    repo_resp = requests.post(
        f"{GITHUB_API}/user/repos",
        headers=_auth_headers(access_token),
        json={
            "name": repo_name,
            "description": "Virtual Lab: Authentication API",
            "private": False,         # Public so GitHub Actions runs for free
            "auto_init": True,        # Creates an initial commit (needed for Contents API)
        },
        timeout=20,
    )

    if repo_resp.status_code not in (200, 201):
        logger.error("Repo creation failed: %s %s", repo_resp.status_code, repo_resp.text)
        return None

    repo_data = repo_resp.json()
    repo_full_name = repo_data["full_name"]
    logger.info("Created repo: %s", repo_full_name)

    # GitHub needs a moment to initialise the repo before we can push files
    time.sleep(2)

    # --- Push template files one by one via the Contents API ---
    for file_path, content in TEMPLATE_FILES.items():
        _push_file(access_token, repo_full_name, file_path, content)

    return repo_data


def _push_file(access_token: str, repo_full_name: str, file_path: str, content: str):
    """
    Create or update a single file in a GitHub repository using the Contents API.
    Content must be base64-encoded.
    """
    encoded = base64.b64encode(content.encode()).decode()

    # Check if the file already exists (so we can provide its SHA for updates)
    existing = requests.get(
        f"{GITHUB_API}/repos/{repo_full_name}/contents/{file_path}",
        headers=_auth_headers(access_token),
        timeout=10,
    )

    payload = {
        "message": f"Add {file_path} from lab template",
        "content": encoded,
    }
    if existing.status_code == 200:
        payload["sha"] = existing.json().get("sha")

    resp = requests.put(
        f"{GITHUB_API}/repos/{repo_full_name}/contents/{file_path}",
        headers=_auth_headers(access_token),
        json=payload,
        timeout=15,
    )

    if resp.status_code in (200, 201):
        logger.info("  ✓ Pushed: %s", file_path)
    else:
        logger.error("  ✗ Failed to push %s: %s", file_path, resp.text)


# ---------------------------------------------------------------------------
# GitHub Actions
# ---------------------------------------------------------------------------

def get_latest_workflow_run(access_token: str, repo_full_name: str) -> Optional[dict]:
    """
    Fetch the most recent GitHub Actions workflow run for a repository.
    Returns the run dict (includes id, status, conclusion) or None.
    """
    data = _github_get(
        f"/repos/{repo_full_name}/actions/runs?per_page=1",
        access_token,
    )
    if not data:
        return None

    runs = data.get("workflow_runs", [])
    if not runs:
        logger.info("No workflow runs yet for %s", repo_full_name)
        return None

    run = runs[0]
    logger.info(
        "Latest run for %s: id=%s status=%s conclusion=%s",
        repo_full_name, run["id"], run["status"], run.get("conclusion"),
    )
    return run


def download_test_report(
    access_token: str, repo_full_name: str, run_id: int
) -> Optional[dict]:
    """
    Download the 'test-report' artifact from a GitHub Actions run.

    GitHub stores artifacts as ZIP files. We:
      1. List artifacts for the run
      2. Find the one named 'test-report'
      3. Download and unzip it
      4. Parse and return the JSON content
    """
    # List artifacts for this run
    artifacts_data = _github_get(
        f"/repos/{repo_full_name}/actions/runs/{run_id}/artifacts",
        access_token,
    )
    if not artifacts_data:
        return None

    artifacts = artifacts_data.get("artifacts", [])
    report_artifact = next(
        (a for a in artifacts if a["name"] == "test-report"), None
    )

    if not report_artifact:
        logger.info("No 'test-report' artifact found for run %s", run_id)
        return None

    artifact_id = report_artifact["id"]

    # Download the ZIP – GitHub redirects to a signed S3 URL
    download_resp = requests.get(
        f"{GITHUB_API}/repos/{repo_full_name}/actions/artifacts/{artifact_id}/zip",
        headers=_auth_headers(access_token),
        allow_redirects=True,
        timeout=30,
    )

    if download_resp.status_code != 200:
        logger.error("Artifact download failed: %s", download_resp.status_code)
        return None

    # Unzip in memory and parse the JSON report
    try:
        with zipfile.ZipFile(io.BytesIO(download_resp.content)) as zf:
            # The artifact ZIP contains test-report.json
            json_filename = next(
                (n for n in zf.namelist() if n.endswith(".json")), None
            )
            if not json_filename:
                logger.error("No JSON file inside artifact ZIP")
                return None
            with zf.open(json_filename) as f:
                report = json.load(f)
                logger.info("Successfully parsed test report from artifact")
                return report
    except (zipfile.BadZipFile, json.JSONDecodeError, KeyError) as exc:
        logger.error("Failed to parse artifact: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Private Helpers
# ---------------------------------------------------------------------------

def _auth_headers(access_token: str) -> dict:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _github_get(path: str, access_token: str) -> Optional[dict]:
    """
    Generic authenticated GET to the GitHub API.
    Returns parsed JSON on success, None on failure.
    """
    url = f"{GITHUB_API}{path}" if path.startswith("/") else path
    try:
        resp = requests.get(
            url,
            headers=_auth_headers(access_token),
            timeout=15,
        )
        if resp.status_code == 200:
            return resp.json()
        logger.error("GET %s returned %s: %s", url, resp.status_code, resp.text[:200])
        return None
    except requests.RequestException as exc:
        logger.error("GET %s raised: %s", url, exc)
        return None
