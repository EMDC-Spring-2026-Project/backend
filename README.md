# EMDC Backend

A comprehensive Django REST Framework backend for the Engineering Machine Design Competition (EMDC) management system.

## Features

- **User Management**: Admin, Organizer, Judge, and Coach roles with role-based access control
- **Contest Management**: Create and manage competitions with teams, judges, and clusters
- **Scoring System**: Comprehensive scoresheet management for presentations, journals, machine design, and penalties
- **Tabulation**: Automated score calculation and ranking for preliminary, championship, and redesign rounds
- **Authentication**: Session-cookie authentication with CSRF protection with password reset/set functionality
- **Shared Passwords**: Support for shared passwords for Organizer and Judge roles

## Electronic steps and scoresheet assignments

For [backend #28](https://github.com/EMDC-Spring-2026-Project/backend/issues/28)
and [frontend #19](https://github.com/EMDC-Spring-2026-Project/frontend/issues/19),
judges count **extra** electronic steps after the two allowed. Send points
as `-10 * max(0, total_steps - 2)`. Three total steps mean `-10` and four
mean `-20`. The API also accepts positive magnitudes and stores deductions
as negative numbers. Omit the field to preserve it on edit or send zero to clear it.

| Scoresheet | Field in edits and sheet responses | Team and contest breakdown |
| --- | --- | --- |
| General penalties (5) | `field8` | `["5"]["8"]` |
| Championship (7) | `field43` | `["7"]["field43"]` |

Migration 0029 adds a nullable championship field. Missing entries count as
zero. Run penalties stay in fields 26–42. A team's championship score uses
the championship penalty only. The preliminary deduction stays in the preliminary total.

## Contest records and migration checks

Migrations 0030 and 0031 add 38 foreign keys for
[backend #24](https://github.com/EMDC-Spring-2026-Project/backend/issues/24).
PostgreSQL checks new references at commit, including each assignment's
scoresheet type. Historical records stay in place for review. Correction
audit IDs remain historical snapshots. An award with team ID 0 is unassigned.

1. Verify a backup and rehearse on an isolated copy first. Schedule a quiet
   window because 0031 adds stored columns to roles and awards and can lock
   those tables. Run the following commands from the directory with `manage.py`.
2. After migration, run the read-only audit. A nonzero exit means a constraint
   is missing or a record needs review. Check the sample IDs against the
   backup and resolve any discrepancies before proceeding.

```sh
python manage.py migrate
python manage.py check_contest_links
```

3. Once the audit passes, run `python manage.py check_contest_links --validate`
   to repeat the checks and mark historical references validated in PostgreSQL.
   This can scan large tables. For scoresheet assignments alone, use
   `python manage.py check_score_assignments`.

Only mapping rows and pending disqualification votes follow deleted parents
automatically. The API keeps shared judges and teams, clears removed award
winners and rejects deletion that would discard ballots or votes. Before
reversing 0031, review judges with a null contest ID and restore a verified
contest assignment for each. The older schema requires one.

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
gunicorn --bind 0.0.0.0:7004 --workers 3 --access-logfile - --error-logfile - emdcbackend.wsgi:application
```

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

### Concurrent scoring rehearsal

For [backend #5](https://github.com/EMDC-Spring-2026-Project/backend/issues/5),
run these commands from the backend root with Docker and Python available.
The rehearsal expects local copies of the backend image and `postgres:16`.

```sh
docker build -t emdc-judge-burst:local .
python scripts/rehearse_submissions.py
python scripts/rehearse_submissions.py --limited --threads 1
```

Each run starts one Gunicorn worker, a new memory-backed PostgreSQL database
limited to 20 connections, and a separate traffic driver. They share an isolated
network with no published ports. The script mounts the current Django source
read-only, uses fresh test credentials and stops the containers afterward.
No external URL or existing database is accepted.

The default uses four threads without a CPU cap. `--limited` caps the web
container alone at 0.1 CPU and 512 MiB. Use the same thread count and limits
when comparing code changes. These settings are local stress scenarios.
Actual hosting, network delays, sign-in and browser rendering need separate checks.

Twenty-four judges with pre-created sessions submit six presentation sheets
each while 100 anonymous viewers request the team list of an unpublished
contest for 25 seconds, pausing a second between requests. Viewer counts
therefore increase when responses get faster. The script reports p95 response
times and samples database connections including the observer. It checks
each saved value, team total and rank, and rejects any failed request.

The ranking worker groups saves for 0.75 seconds before each calculation.
Requests acknowledge the database save first, so intermediate totals can lag.
The queue lives in each worker process. Keep the final recalculation at contest
close. Django reuses connections for up to 60 seconds by default. Set
`EMDC_DB_CONN_MAX_AGE=0` to disable reuse. Budget one connection per request
thread plus a ranking connection per worker and reserve capacity for other jobs.

#### Local measurements for the issue branch

| Web server, one worker | Earlier submit p95 | Updated submit p95 | Updated viewer p95 |
| --- | ---: | ---: | ---: |
| Four threads, no cap | 6.23 s | 0.35, 0.33, 0.26 s | 0.02, 0.03, 0.03 s |
| Four threads, capped | 9.40 s | 6.10 s | 5.80 s |
| One thread, capped | 6.60 s | 3.10, 3.10 s | 2.89, 3.00 s |

Each entry is a separate local run. The capped comparison started after
the initial visibility and connection changes. The last run in each row
uses the rehearsal script above. Earlier runs used the same request
pattern with an inline driver. The earlier uncapped setup shared a container
between the web process and driver. All updated runs saved 144 sheets with
zero request failures. These numbers apply to the unpublished team list
and individual submissions, excluding simultaneous login, the full published
results page, remote database delays and cold starts.

### Automated tests

The project includes automated test coverage for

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
