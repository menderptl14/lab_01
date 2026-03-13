"""
Virtual Software Lab Platform - Main Application
Run with: python app.py
"""

import os
import hashlib
import hmac
import json
import logging
from datetime import datetime

import requests
from flask import (
    Flask, redirect, request, session,
    url_for, jsonify, render_template, abort
)

import database as db
from services.github_service import (
    exchange_code_for_token,
    get_github_user,
    create_student_repo,
    get_latest_workflow_run,
    download_test_report,
)
from services.scoring_service import calculate_score

# ---------------------------------------------------------------------------
# App Configuration
# ---------------------------------------------------------------------------

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-in-prod")

GITHUB_CLIENT_ID      = os.environ.get("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET  = os.environ.get("GITHUB_CLIENT_SECRET", "")
GITHUB_WEBHOOK_SECRET = os.environ.get("GITHUB_WEBHOOK_SECRET", "lab-webhook-secret")

db.init_db()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    return db.get_user_by_id(user_id)


def verify_github_signature(payload_bytes: bytes, signature_header: str) -> bool:
    """Verify HMAC-SHA256 signature from GitHub webhook."""
    if not signature_header:
        return False
    _, _, provided_hex = signature_header.partition("=")
    mac = hmac.new(
        GITHUB_WEBHOOK_SECRET.encode(), msg=payload_bytes, digestmod=hashlib.sha256
    )
    return hmac.compare_digest(mac.hexdigest(), provided_hex)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    if current_user():
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/login/github")
def login_github():
    """Step 1 of GitHub OAuth: redirect to GitHub authorization page."""
    if not GITHUB_CLIENT_ID:
        return (
            "<h2>GITHUB_CLIENT_ID not set.</h2>"
            "<p>Copy .env.example to .env and fill in your GitHub OAuth app credentials.</p>",
            500,
        )
    url = (
        "https://github.com/login/oauth/authorize"
        f"?client_id={GITHUB_CLIENT_ID}"
        "&scope=repo,read:user,user:email"
    )
    logger.info("Redirecting to GitHub OAuth")
    return redirect(url)


@app.route("/github/callback")
def github_callback():
    """Step 2 of GitHub OAuth: exchange code for token, save user."""
    code = request.args.get("code")
    if not code:
        return "Missing OAuth code. Please try logging in again.", 400

    access_token = exchange_code_for_token(code, GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET)
    if not access_token:
        return "Failed to get access token from GitHub. Please try again.", 400

    github_user = get_github_user(access_token)
    if not github_user:
        return "Failed to fetch GitHub profile. Please try again.", 400

    user = db.upsert_user(
        github_id=str(github_user["id"]),
        github_username=github_user["login"],
        access_token=access_token,
    )
    logger.info("Authenticated: @%s (db_id=%s)", user["github_username"], user["id"])
    session["user_id"] = user["id"]
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/dashboard")
def dashboard():
    user = current_user()
    if not user:
        return redirect(url_for("index"))
    lab = db.get_latest_lab_for_user(user["id"])
    return render_template("dashboard.html", user=user, lab=lab)


@app.route("/lab/start", methods=["POST"])
def start_lab():
    """Create a GitHub repo for the student and seed it with template files."""
    user = current_user()
    if not user:
        return jsonify({"error": "Not authenticated"}), 401

    existing = db.get_active_lab_for_user(user["id"])
    if existing:
        return jsonify({
            "error": "You already have an active lab",
            "repo_url": existing["repo_url"],
        }), 400

    repo_name = f"auth-lab-{user['id']}"
    logger.info("Creating repo '%s' for @%s", repo_name, user["github_username"])

    repo_data = create_student_repo(user["access_token"], repo_name)
    if not repo_data:
        return jsonify({"error": "Failed to create GitHub repository. Check that your token has 'repo' scope."}), 500

    lab = db.create_lab(
        user_id=user["id"],
        repo_name=repo_name,
        repo_url=repo_data["html_url"],
        repo_full_name=repo_data["full_name"],
    )
    logger.info("Lab created: %s", repo_data["html_url"])

    return jsonify({
        "success":   True,
        "repo_url":  repo_data["html_url"],
        "repo_name": repo_name,
        "message":   "Repository created! Clone it and implement POST /login in app.py.",
    })


@app.route("/github-webhook", methods=["POST"])
def github_webhook():
    """
    Receive GitHub push events, fetch the CI result, calculate score.

    Pipeline:
      verify signature → find lab → fetch workflow run →
      download test report → calculate score → save to db
    """
    payload_bytes = request.get_data()
    signature     = request.headers.get("X-Hub-Signature-256", "")

    # Security: reject requests with invalid signatures
    if GITHUB_WEBHOOK_SECRET and not verify_github_signature(payload_bytes, signature):
        logger.warning("Rejected webhook: bad signature")
        abort(403)

    event_type = request.headers.get("X-GitHub-Event", "unknown")
    logger.info("Webhook event: %s", event_type)

    if event_type == "ping":
        return jsonify({"message": "pong"}), 200

    if event_type not in ("push", "workflow_run"):
        return jsonify({"message": f"Event '{event_type}' ignored"}), 200

    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Empty payload"}), 400

    repo_full_name = payload.get("repository", {}).get("full_name")
    if not repo_full_name:
        return jsonify({"error": "No repository in payload"}), 400

    # Find the lab this webhook belongs to
    lab = db.get_lab_by_repo(repo_full_name)
    if not lab:
        logger.info("No lab found for repo: %s", repo_full_name)
        return jsonify({"message": "Repository not tracked"}), 200

    user = db.get_user_by_id(lab["user_id"])
    if not user:
        return jsonify({"error": "Lab user not found"}), 500

    # Mark lab as running so the dashboard shows a spinner
    db.update_lab(lab["id"], status="running", last_push_at=datetime.utcnow().isoformat())

    # Fetch the most recent Actions run for this repo
    workflow_run = get_latest_workflow_run(user["access_token"], repo_full_name)
    if not workflow_run:
        logger.warning("No workflow run found for %s", repo_full_name)
        db.update_lab(lab["id"], status="no_ci")
        return jsonify({"message": "No workflow run found yet"}), 200

    run_id     = workflow_run["id"]
    conclusion = workflow_run.get("conclusion")   # None while still running

    db.update_lab(lab["id"],
        workflow_run_id=str(run_id),
        ci_conclusion=conclusion or "pending",
    )

    # Download and parse the pytest JSON report artifact
    test_report = download_test_report(user["access_token"], repo_full_name, run_id)

    if test_report:
        # score = passed / total * 100
        score_data = calculate_score(test_report)
        db.update_lab(lab["id"],
            tests_passed=score_data["passed"],
            tests_total=score_data["total"],
            score=score_data["score"],
            status="scored",
        )
        logger.info(
            "Scored %s: %d/%d = %.1f%%",
            repo_full_name, score_data["passed"], score_data["total"], score_data["score"],
        )
    else:
        db.update_lab(lab["id"], status=conclusion or "running")
        logger.info("No report yet for run %s (conclusion=%s)", run_id, conclusion)

    updated_lab = db.get_lab_by_id(lab["id"])
    return jsonify({
        "message":    "Processed",
        "repo":       repo_full_name,
        "conclusion": conclusion,
        "score":      updated_lab.get("score"),
    })


@app.route("/api/lab/status")
def lab_status():
    """Polling endpoint: dashboard JS calls this every 12s to check for score updates."""
    user = current_user()
    if not user:
        return jsonify({"error": "Not authenticated"}), 401

    lab = db.get_latest_lab_for_user(user["id"])
    if not lab:
        return jsonify({"lab": None})

    return jsonify({"lab": {
        "repo_name":     lab["repo_name"],
        "repo_url":      lab["repo_url"],
        "status":        lab["status"],
        "ci_conclusion": lab["ci_conclusion"],
        "tests_passed":  lab["tests_passed"],
        "tests_total":   lab["tests_total"],
        "score":         lab["score"],
        "last_push_at":  lab["last_push_at"],
    }})


@app.route("/api/lab/refresh", methods=["POST"])
def refresh_lab():
    """
    Manual score refresh – useful when no webhook is configured locally.
    Re-fetches the latest Actions run and recalculates the score.
    """
    user = current_user()
    if not user:
        return jsonify({"error": "Not authenticated"}), 401

    lab = db.get_latest_lab_for_user(user["id"])
    if not lab:
        return jsonify({"error": "No lab found"}), 404

    logger.info("Manual refresh for %s", lab["repo_full_name"])

    workflow_run = get_latest_workflow_run(user["access_token"], lab["repo_full_name"])
    if not workflow_run:
        return jsonify({"message": "No workflow runs found. Push code to trigger Actions."})

    run_id     = workflow_run["id"]
    conclusion = workflow_run.get("conclusion")
    db.update_lab(lab["id"],
        workflow_run_id=str(run_id),
        ci_conclusion=conclusion or "pending",
    )

    test_report = download_test_report(user["access_token"], lab["repo_full_name"], run_id)
    if test_report:
        score_data = calculate_score(test_report)
        db.update_lab(lab["id"],
            tests_passed=score_data["passed"],
            tests_total=score_data["total"],
            score=score_data["score"],
            status="scored",
        )
        return jsonify({
            "message":      "Score updated",
            "score":        score_data["score"],
            "tests_passed": score_data["passed"],
            "tests_total":  score_data["total"],
        })

    return jsonify({
        "message":    "Test report not available yet. Actions run may still be in progress.",
        "conclusion": conclusion,
    })


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print()
    print("=" * 60)
    print("  Virtual Software Lab Platform")
    print("  http://localhost:5000")
    print()
    if not GITHUB_CLIENT_ID:
        print("  WARNING: GITHUB_CLIENT_ID not set.")
        print("  Copy .env.example -> .env and fill in your credentials.")
    else:
        print(f"  GitHub OAuth: {GITHUB_CLIENT_ID[:8]}...")
    print("=" * 60)
    print()
    app.run(debug=True, port=5000)
