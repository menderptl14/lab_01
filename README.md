# Virtual Software Lab Platform

A proof-of-concept platform where students complete programming assignments using real GitHub workflows — OAuth login, automated repo creation, GitHub Actions CI, and webhook-based scoring.

```
Student → GitHub OAuth → Repo Created → Clone & Code → Push → Actions → Webhook → Score
```

---

## Architecture

```
virtual-lab/
├── app.py                        # Flask app: routes, OAuth, webhook handler
├── database.py                   # SQLAlchemy models (User, Lab)
├── services/
│   ├── github_service.py         # All GitHub API calls
│   └── scoring_service.py        # pytest report → score calculation
├── templates/
│   ├── base.html                 # Layout + design system
│   ├── index.html                # Landing page
│   └── dashboard.html            # Student dashboard
├── requirements.txt
├── .env.example
└── README.md
```

**Template files** (pushed into every student repo by `github_service.py`):
```
auth-lab-{id}/
├── app.py                        # Starter code – student implements /login
├── requirements.txt
├── tests/
│   └── test_auth.py              # 10 pytest tests
└── .github/
    └── workflows/
        └── test.yml              # GitHub Actions: runs pytest, uploads report
```

---

## Full Workflow (Step by Step)

1. **Student visits** `http://localhost:5000`
2. **Clicks "Sign in with GitHub"** → redirected to `GET /login/github`
3. **GitHub OAuth** → `GET /github/callback?code=...`
   - Code is exchanged for an access token
   - User record created in SQLite (`users` table)
4. **Student clicks "Start Lab"** → `POST /lab/start`
   - `create_student_repo()` calls `POST https://api.github.com/user/repos`
   - Template files pushed via GitHub Contents API
   - Lab record created (`labs` table)
5. **Student clones the repo**, implements `POST /login` in `app.py`
6. **Student pushes** → GitHub Actions triggers `test.yml`
   - Installs Python + deps
   - Runs `pytest tests/ --json-report`
   - Uploads `test-report.json` as artifact
7. **GitHub sends webhook** → `POST /github-webhook`
   - Signature verified with HMAC-SHA256
   - Lab record located by `repo_full_name`
   - `get_latest_workflow_run()` fetches the Actions run
   - `download_test_report()` downloads and unzips the artifact
   - `calculate_score()` computes `passed / total * 100`
   - Score saved to `labs` table
8. **Dashboard polls** `/api/lab/status` every 12 seconds and reloads when scored

---

## Local Setup

### Prerequisites
- Python 3.11+
- A GitHub account
- [ngrok](https://ngrok.com) (to receive webhooks locally)

### 1. Clone & Install

```bash
git clone <this-repo>
cd virtual-lab
pip install -r requirements.txt
```

### 2. Create a GitHub OAuth App

1. Go to https://github.com/settings/developers
2. Click **New OAuth App**
3. Fill in:
   - **Application name**: Virtual Lab (local)
   - **Homepage URL**: `http://localhost:5000`
   - **Authorization callback URL**: `http://localhost:5000/github/callback`
4. Click **Register application**
5. Copy the **Client ID** and generate a **Client Secret**

### 3. Configure Environment

```bash
cp .env.example .env
# Edit .env and fill in GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET
```

Load the environment:
```bash
# Linux / macOS
export $(grep -v '^#' .env | xargs)

# Windows PowerShell
Get-Content .env | Where-Object { $_ -notmatch '^#' } | ForEach-Object {
  $name, $value = $_ -split '=', 2
  [System.Environment]::SetEnvironmentVariable($name, $value)
}
```

### 4. Run the Server

```bash
python app.py
# → http://localhost:5000
```

### 5. Set Up Webhook (for real push events)

Webhooks require a public URL. Use ngrok:

```bash
ngrok http 5000
# Copy the https:// URL, e.g. https://abc123.ngrok-free.app
```

The webhook URL will be: `https://abc123.ngrok-free.app/github-webhook`

> **Note:** The webhook must be configured on each student repo after it's created.  
> Go to: `github.com/<student>/<repo>/settings/hooks → Add webhook`  
> - Payload URL: `https://your-ngrok-url/github-webhook`  
> - Content type: `application/json`  
> - Secret: same value as `GITHUB_WEBHOOK_SECRET` in your `.env`  
> - Events: **Just the push event**

### 6. Test the Full Flow

1. Open `http://localhost:5000`
2. Sign in with GitHub
3. Click **Start Lab** → a repo `auth-lab-{id}` appears in your GitHub
4. Clone the repo:
   ```bash
   git clone https://github.com/<you>/auth-lab-1
   cd auth-lab-1
   pip install -r requirements.txt
   ```
5. Implement `POST /login` in `app.py` (see the TODO comment)
6. Run tests locally:
   ```bash
   pytest tests/ -v
   ```
7. Push:
   ```bash
   git add . && git commit -m "implement login" && git push
   ```
8. GitHub Actions runs automatically (check the **Actions** tab)
9. Webhook fires → dashboard score updates

---

## Testing Without a Webhook

If you can't receive webhooks (no ngrok), use the manual refresh button on the dashboard.  
It calls `POST /api/lab/refresh` which re-fetches the latest Actions run and recalculates the score.

---

## Score Formula

```
score = (passed_tests / total_tests) * 100
```

The pytest JSON report (`test-report.json`) is produced by `pytest-json-report` and uploaded as a GitHub Actions artifact. Our server downloads it, counts passed/failed, and applies the formula.

---

## API Reference

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Landing page |
| GET | `/login/github` | Redirect to GitHub OAuth |
| GET | `/github/callback` | OAuth callback – stores token |
| GET | `/logout` | Clear session |
| GET | `/dashboard` | Student dashboard |
| POST | `/lab/start` | Create student repo |
| POST | `/github-webhook` | Receive GitHub push events |
| GET | `/api/lab/status` | Polling endpoint |
| POST | `/api/lab/refresh` | Manual score refresh |

---

## Database Schema

**users**
| Column | Type | Notes |
|--------|------|-------|
| id | INTEGER | PK |
| github_id | TEXT | Unique GitHub user ID |
| github_username | TEXT | |
| access_token | TEXT | OAuth token |
| created_at | DATETIME | |

**labs**
| Column | Type | Notes |
|--------|------|-------|
| id | INTEGER | PK |
| user_id | INTEGER | FK → users |
| repo_name | TEXT | `auth-lab-{id}` |
| repo_url | TEXT | Full GitHub URL |
| repo_full_name | TEXT | `owner/repo` |
| status | TEXT | active\|running\|scored\|no_ci |
| workflow_run_id | TEXT | GitHub Actions run ID |
| ci_conclusion | TEXT | success\|failure\|pending |
| tests_passed | INTEGER | |
| tests_total | INTEGER | |
| score | REAL | 0.0–100.0 |
| last_push_at | DATETIME | |

---

## Production Considerations

This is a **prototype**. For production, you'd want:

- **PostgreSQL** instead of SQLite
- **Celery + Redis** for async webhook processing (don't process in the request cycle)
- **HTTPS** everywhere (TLS certificates)
- **Encrypted token storage** (don't store OAuth tokens in plain text)
- **Rate limiting** on webhook and API endpoints
- **Instructor portal** to manage lab templates and view all student scores
- **Per-repo webhook** setup automation (currently manual)
