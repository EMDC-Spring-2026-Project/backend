# EMDC Backend

A comprehensive Django REST Framework backend for the Engineering Machine Design Competition (EMDC) management system.

## Features

- **User Management**: Admin, Organizer, Judge, and Coach roles with role-based access control
- **Contest Management**: Create and manage competitions with teams, judges, and clusters
- **Scoring System**: Comprehensive scoresheet management for presentations, journals, machine design, and penalties
- **Tabulation**: Automated score calculation and ranking for preliminary, championship, and redesign rounds
- **Authentication**: Session-cookie authentication with CSRF protection with password reset/set functionality
- **Shared Passwords**: Support for shared passwords for Organizer and Judge roles

## Prerequisites

- Python 3.12+ (matching the Docker image)
- PostgreSQL 12+
- pip (Python package manager)

## Installation

### 1. Clone the Repository

```bash
git clone <repository-url>
cd backend
```

### 2. Create Virtual Environment

```bash
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Database Setup

Configure your database settings in `emdcbackend/settings.py` or use environment variables:

```bash
export POSTGRES_DB=your_database_name
export POSTGRES_USER=your_database_user
export POSTGRES_PASSWORD=your_database_password
export POSTGRES_HOST=localhost
export POSTGRES_PORT=5432
```

### 5. Run Migrations

```bash
cd emdcbackend
python manage.py migrate
```

### 6. Create Superuser (Optional)

```bash
python manage.py createsuperuser
```

## Running the Server

### Development Server

```bash
python manage.py runserver 7004
```

The server will be available at `http://127.0.0.1:7004/`

### Production Server

The production Docker image starts Gunicorn. To run it outside Docker, install the requirements (which include Gunicorn) and run:

```bash
gunicorn --bind 0.0.0.0:7004 --access-logfile - --error-logfile - emdcbackend.wsgi:application
```

Run from the directory containing `manage.py` so Gunicorn loads `gunicorn.conf.py`.
The default is one worker with two request threads to share ranking work and
coordinate identical shared-password checks on a small CPU. Override with
`WEB_CONCURRENCY` (workers) and `EMDC_THREADS` (threads per worker). Selecting
multiple workers defaults to one thread per worker. Each worker has its own
login checks, in-memory throttles and queue for ranking updates.
The Docker health check runs a small query using the same `POSTGRES_*`
environment variables as the app. Configure the hosting service to check
`/api/health/` to verify that the running web process can also reach the database.

Keep `DEBUG=0`, set a unique `DJANGO_SECRET_KEY`, configure the production database and allowed hosts, and run Django's deployment checks before going live. The local Docker Compose setup overrides the image command to use Django's auto-reloading development server.

## API Documentation

### Authentication Endpoints

- `POST /api/login/` - User login
- `POST /api/signup/` - User registration
- `GET /api/testToken/` - Verify authentication token
- `POST /api/auth/send-set-password/` - Request password set email
- `POST /api/auth/forgot-password/` - Request password reset
- `POST /api/auth/password-token/validate/` - Validate password token
- `POST /api/auth/password/complete/` - Complete password set/reset
- `POST /api/auth/set-shared-password/` - Set shared password (Admin only)

### Contest Management

- `GET /api/contest/getAll/` - List all contests
- `GET /api/contest/get/<contest_id>/` - Get contest details
- `POST /api/contest/create/` - Create new contest
- `POST /api/contest/edit/` - Update contest
- `DELETE /api/contest/delete/<contest_id>/` - Delete contest

### Team Management

- `GET /api/team/getAll/` - List all teams
- `GET /api/team/get/<team_id>/` - Get team details
- `POST /api/team/create/` - Create new team
- `POST /api/team/edit/` - Update team
- `DELETE /api/team/delete/<team_id>/` - Delete team
- `POST /api/team/createAfterJudge/` - Create team after judge assignment

### Judge Management

- `GET /api/judge/getAll/` - List all judges
- `GET /api/judge/get/<judge_id>/` - Get judge details
- `POST /api/judge/create/` - Create new judge
- `POST /api/judge/edit/` - Update judge
- `DELETE /api/judge/delete/<judge_id>/` - Delete judge
- `POST /api/judge/allScoreSheetsSubmitted/` - Check if all scoresheets are submitted
- `POST /api/judge/disqualifyTeam/` - Judge disqualify team

### Scoresheet Management

- `GET /api/scoreSheet/get/<scores_id>/` - Get scoresheet details
- `POST /api/scoreSheet/create/` - Create new scoresheet
- `POST /api/scoreSheet/edit/` - Update scoresheet
- `DELETE /api/scoreSheet/delete/<scores_id>/` - Delete scoresheet
- `POST /api/scoreSheet/edit/editField/` - Edit single scoresheet field
- `POST /api/scoreSheet/edit/updateScores/` - Update scores
- `GET /api/scoreSheet/getDetails/<team_id>/` - Get scoresheets by team
- `GET /api/scoreSheet/getMasterDetails/` - Get scoresheet details for contest

### Tabulation

- `PUT /api/tabulation/tabulateScores/` - Tabulate all scores for a contest
- `PUT /api/tabulation/preliminaryResults/` - Get preliminary results
- `PUT /api/tabulation/championshipResults/` - Get championship results
- `PUT /api/tabulation/redesignResults/` - Get redesign results
- `PUT /api/tabulation/setAdvancers/` - Set advancing teams
- `GET /api/tabulation/listAdvancers/` - List advanced teams

### Advancement

- `POST /api/advance/advanceToChampionship/` - Advance teams to championship
- `POST /api/advance/undoChampionshipAdvancement/` - Undo championship advancement

## 🚀 CI/CD Pipeline

This project uses **GitHub Actions** for checks and Docker image builds. This repository's automated production deployment is not configured yet; the public site could be hosted separately:

- ✅ **Automated Testing**: Backend tests run on every push and pull request
- ✅ **Code Quality**: Flake8, Black, and isort validation
- ✅ **Security Scanning**: `pip-audit` checks dependencies; Bandit runs as an advisory scan
- ✅ **Migration Checks**: Ensures no missing migrations
- ✅ **Docker Images**: Automated builds pushed to GitHub Container Registry
- ⚠️ **Deployment**: Provider examples are templates only; the manual deployment workflow stops until a provider is configured

Note: the current Flake8, Black, and isort jobs report findings but are configured as advisory, so those findings do not block a merge. The dependency vulnerability scan and test job do block on failure.

**📖 For detailed CI/CD documentation, see [CI-CD.md](./CI-CD.md)**

### CI/CD Workflows

1. **ci.yml** - Runs tests, linting, security scans, and migration checks
2. **docker.yml** - Builds and publishes Docker images
3. **deploy.yml** - Manual-only template; no production deployment is configured

## Testing

The project includes automated test coverage (493 tests passed locally on October 28, 2026) covering:

- API endpoints
- Security (SQL injection, XSS, authentication)
- Transaction integrity
- Data validation
- API contracts
- Helper functions
- Management commands

### Running Tests

```bash
# Run all tests
python manage.py test emdcbackend.test

# Run specific test file
python manage.py test emdcbackend.test.test_models

# Run with verbosity
python manage.py test emdcbackend.test --verbosity=2

# Run with coverage
pip install coverage
coverage run --source='.' manage.py test emdcbackend.test
coverage report
```

### Test Coverage

- **493 backend tests passed** in the Docker-based PostgreSQL validation on October 28, 2026.
- Frontend browser-based and live-hosting validation remain required before launch.

## Project Structure

```
emdcbackend/
├── emdcbackend/
│   ├── auth/              # Authentication and password management
│   ├── views/             # API views
│   │   ├── Maps/          # Mapping views
│   │   └── ...            # Other view modules
│   ├── models.py          # Database models
│   ├── serializers.py     # DRF serializers
│   ├── urls.py            # URL routing
│   └── settings.py        # Django settings
├── emdcbackend/
│   └── test/              # Test files
│       ├── test_models.py
│       ├── test_security.py
│       ├── test_transactions.py
│       └── ...
├── manage.py
└── requirements.txt
```

## Local contest performance check

With Docker running, run these commands from the backend repository.

```sh
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 30 --viewers 90
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 30 --viewers 90 --submit-mode batch
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 30 --viewers 90 --submit-mode batch --group-drafts
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 60 --viewers 60 --submit-mode batch --group-drafts
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 60 --viewers 60 --submit-mode batch --group-drafts --threads 1
python scripts/check_judge_burst.py --cpus 0.5 --isolate-server --judges 60 --viewers 60 --submit-mode batch --group-drafts
python scripts/check_judge_burst.py --cpus 0.5 --isolate-server --judges 150 --viewers 150 --submit-mode batch --group-drafts
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 60 --viewers 60 --submit-mode batch
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 30 --viewers 90 --submit-mode parallel
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 120 --login-only
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 120 --dashboard-only
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 60 --viewers 60 --submit-mode batch --compare-dashboard
python scripts/check_judge_burst.py --cpus 0.1 --isolate-server --judges 30 --viewers 90 --login-batch 5
python scripts/check_judge_burst.py --cpus 0.5 --judges 30 --viewers 120
python scripts/check_judge_burst.py --cpus 1 --judges 120 --viewers 30
python scripts/check_judge_burst.py --cpus 2 --judges 120 --viewers 30
python scripts/check_judge_burst.py --cpus 2 --judges 150 --viewers 50
python scripts/check_judge_burst.py --cpus 0.5 --judges 120 --viewers 30 --login-batch 30
```

### Replay the December 60-team scenarios

From the backend directory with Docker running, use the following PowerShell
loop. It runs one scenario at a time. Each run uses a fresh private database,
fake accounts and a warm, isolated Gunicorn server on loopback. No hosted URL,
account, credentials file or local development database is needed.

```powershell
foreach ($mode in 'stress', 'realistic', 'reveal', 'ramp') {
    python scripts/check_judge_burst.py --rehearsal $mode --cpus 0.1 --memory 512m
    python scripts/check_judge_burst.py --rehearsal $mode --cpus 0.5 --memory 512m
    python scripts/check_judge_burst.py --rehearsal $mode --cpus 1 --memory 2g
}
```

The rehearsal has fixed participant counts, seeded scores, arrival times and
pauses. The regular burst flags for judges, viewers, login and submission mode
do not apply. Each `REPLAY` line reports successful request count, median,
95th percentile and maximum in seconds, in that order, plus any errors.
The stress run also fails if the 90-second limit keeps a judge from starting
all six sheets. Work in progress can finish after the limit. A test with
missing submissions cannot certify final ranks. See the
[rehearsal results](LOCAL_PERFORMANCE.md#december-contest-rehearsal) for details.

### Compare simultaneous submissions on paid plans

For the paid-plan comparison, use the same number of judges and spectators.
Run the pair below with 60, 100 and 150 of each to simulate 120, 200 and
300 people. Run one test at a time so the servers do not compete for CPU.

```sh
python scripts/check_judge_burst.py --isolate-server --submit-mode batch --judges 150 --viewers 150 --cpus 0.5 --memory 512m
python scripts/check_judge_burst.py --isolate-server --submit-mode batch --judges 150 --viewers 150 --cpus 1 --memory 2g
```

With `--isolate-server`, the runner verifies Docker's configured CPU, RAM
and swap limits before generating traffic. See the [local comparison](LOCAL_PERFORMANCE.md#paid-plan-simulation)
for the test conditions and timings.

The runner builds the current backend and starts a disposable PostgreSQL 16
database with 20 connections. By default, the Gunicorn server and the test
client share 512 MB and the selected CPU limit. With `--isolate-server` the
limits apply only to the server, the client runs in a separate container and
one warm-up request precedes measurement. PostgreSQL runs separately in both
modes. All traffic stays on a private loopback network. The test times
simultaneous sign-ins and dashboard loads. Use `--dashboard-only` to stop
after checking the identity, team and scoresheet assignments of each judge.
Use `--compare-dashboard` to also time the previous six overlapping requests
before the new one on the same warm server. With `--group-drafts` each judge
also opens the multi-team page data, saves six drafts in a single request
and reloads them before final submission. The test checks judge and team
assignments, a zero, a blank, a unique comment and the unsubmitted status
of every draft. When the judge count is divisible by six the
fixture uses six-team groups. Otherwise it uses one group. It submits six
sheets per judge while each spectator checks for results three times. It
verifies every submitted score, team total, group rank, overall rank, public
award, and the withdrawal of published results.

For the 60-judge comparison, use the 0.1 CPU command with 60 viewers,
`--submit-mode batch` and `--group-drafts`. Repeat the run sequentially.
`Six-sheet batch` times the judge's single submission request. The
`Mixed phase through verified rankings` time includes all spectator reads,
their pauses, and the database checks after the burst. It provides an upper
bound on when correct rankings were first available.

During a burst, the background worker groups changes for one second and
extends that window to at most three seconds if the same contest keeps
receiving scores. Each submission still waits for its database transaction
to commit. A judge's confirmation does not guarantee that the organizer's
rankings have already refreshed. The organizer's explicit tabulation action
still recalculates synchronously.

Everyone reads the published results at once. Each request has a 20-second
timeout. The single-save line reports the 95th percentile and maximum per save.

The defaults are 30 judges and 30 spectators. Use `--threads 6` to compare
the earlier thread count with the new default on the same code. Setting
`--threads 1` switches Gunicorn to synchronous requests with one worker.
To test sensitivity to database waits, add `--query-delay-ms 5` to either
isolated 60-judge command. This uses a separate test entry point and
adds five milliseconds to each Django cursor execution in the web server
and ranking worker. It leaves the test client and fixture setup unchanged.
The default is zero. Use 1–50 ms with `--isolate-server` for this experiment.
It does not simulate connection setup, transfer time, or network jitter.

The default `single` mode saves
six sheets sequentially per judge. `--submit-mode batch` models Submit All
with one request per six sheets. `--submit-mode parallel` reproduces the
previous six concurrent requests per judge and may exceed the timeout.
`--login-only` stops after verifying each judge's identity and unique session.
No spectator traffic or scoring runs in that mode. Use `--login-batch` to separate
the cost of simultaneous sign-ins from simultaneous scoring. Only sign-in is
staggered. Use `--legacy-viewers` to compare the previous team list request
during scoring with the current public results request.

The updated judging page requires `GET /api/judge/dashboard/<judge_id>/`.
It returns the judge's name and ID, teams with their contest and round status,
each assigned sheet's ID, submission status and total, and a count of missing
or inconsistent sheets. It does not return judge contact details, rubric
answers, comments or team rankings. The individual scoring forms still
load the full sheet when opened. Use the backend with this route before
switching the frontend. Earlier frontend versions can still use the old routes.

Release the backend before the frontend that uses `/api/contest/results/<id>/`
and `POST /api/scoreSheet/submitBatch/`. The latter takes a `sheets` list
of one to six distinct scoresheet edits and submits each as final.
For open contests, the server checks each sheet independently and writes
valid changes together. If the grouped update fails, it rolls back that
update and retries the valid sheets individually. Closed-contest corrections
retain individual audit records. Read `submitted_ids` and `failed_ids`
even on HTTP 200. A contest closing during
a batch can return HTTP 409 and roll back the entire batch. Reload the
contest before trying again. A timeout leaves the
outcome unknown. Check the saved sheets before retrying. Individual edit
endpoints remain available. Background rankings group saves for one second.
The Docker command reuses database connections for up to 30 seconds per
request thread. Set `EMDC_DB_CONN_MAX_AGE=0` to disable reuse. Account for
background ranking tasks and all replicas when sizing database connections.

Record the commit and repeat runs on the same machine for comparisons. This
check excludes browser rendering, hosting limits, external network delays and
the hosted database. For a reported outage, compare the deployed revision,
workload, timestamps, errors and server metrics before drawing conclusions.

## Environment Variables

The following environment variables can be configured:

- `POSTGRES_DB` - Database name
- `POSTGRES_USER` - Database user
- `POSTGRES_PASSWORD` - Database password
- `POSTGRES_HOST` - Database host (default: localhost)
- `POSTGRES_PORT` - Database port (default: 5432)
- `FRONTEND_BASE_URL` - Frontend URL for password reset links (default: http://127.0.0.1:5173)

## Security Features

- Session-cookie authentication with CSRF protection
- Role-based access control (Admin, Organizer, Judge, Coach)
- Input validation and sanitization
- SQL injection prevention
- XSS attack prevention
- Password hashing
- Shared password support for Organizer/Judge roles

## Contributing

1. Create a feature branch
2. Make your changes
3. Add tests for new functionality
4. Ensure all tests pass
5. Submit a pull request

## License

[Your License Here]

## Support

For issues and questions, please contact [your contact information].
