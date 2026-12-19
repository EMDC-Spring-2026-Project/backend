"""Disposable isolated EMDC staging service. Never connect a normal EMDC database."""
import os, sys, hashlib, hmac, json, time
from datetime import date
from urllib.parse import urlparse, unquote
db = urlparse(os.environ["STAGE_POSTGRES"])
if (db.path != "/emdc_probe_1218" or db.username != "emdc_probe_1218"
    or not db.hostname or not (db.hostname.startswith("dpg-") or db.hostname == "127.0.0.1")
    or not db.password or any(k.startswith("POSTGRES_") for k in os.environ)):
    raise RuntimeError("An independent probe database is required")
host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "localhost")
if host != "localhost" and not (host.startswith("emdc-check-1218-hn") and host.endswith(".onrender.com")):
    raise RuntimeError("Unexpected service")
os.environ.update(POSTGRES_DB="emdc_probe_1218", POSTGRES_USER=db.username,
    POSTGRES_PASSWORD=unquote(db.password), POSTGRES_HOST=db.hostname, POSTGRES_PORT=str(db.port or 5432),
    DJANGO_SETTINGS_MODULE="emdcbackend.settings", DEBUG="0", EMDC_DB_CONN_MAX_AGE="30",
    TRUST_X_FORWARDED_PROTO="1", SECURE_SSL_REDIRECT="1", EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend")
from django.conf import settings
settings.ALLOWED_HOSTS = [host]
settings.SESSION_COOKIE_DOMAIN = settings.CSRF_COOKIE_DOMAIN = None
settings.CSRF_TRUSTED_ORIGINS = ["https://" + host]
settings.CORS_ALLOWED_ORIGINS = []
from django.core.wsgi import get_wsgi_application
api = get_wsgi_application()
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.db import transaction, connections, connection
from django.core.management import call_command
from emdcbackend.models import (Contest, Judge, MapContestToJudge, MapContestToTeam,
    Teams, JudgeClusters, MapContestToCluster, MapClusterToTeam, Coach, MapCoachToTeam,
    RoleSharedPassword, MapUserToRole, SpecialAward, MapJudgeToCluster,
    Scoresheet, ScoresheetEnum, MapScoresheetToTeamJudge)
password = hmac.digest(settings.SECRET_KEY.encode(), b"synthetic-only", "sha256").hex()
size = 30

@transaction.atomic
def seed_contest():
    if Contest.objects.exists() or User.objects.exists():
        if (Contest.objects.count() != 1 or not Contest.objects.filter(name="Synthetic staging 1218").exists()
            or User.objects.count() != 120 or Scoresheet.objects.count() != 180):
            raise RuntimeError("Unexpected database contents")
        return
    RoleSharedPassword.objects.update_or_create(
        role=3, defaults={"password_hash": make_password(password)}
    )
    contest = Contest.objects.create(
        name="Synthetic staging 1218", date=date.today(), is_open=True, is_tabulated=False
    )
    teams = [Teams.objects.create(team_name=f"Team {i}") for i in range(size)]
    # Use six-team competition groups when possible. A single larger
    # group still gives each judge six distinct sheets for other sizes.
    group_size = 6 if size % 6 == 0 else size
    clusters = []
    for i, team in enumerate(teams):
        if i % group_size == 0:
            cluster = JudgeClusters.objects.create(cluster_name=f"Group {len(clusters) + 1}")
            clusters.append(cluster)
            MapContestToCluster.objects.create(contestid=contest.pk, clusterid=cluster.pk)
        MapClusterToTeam.objects.create(clusterid=cluster.pk, teamid=team.pk)
        MapContestToTeam.objects.create(contestid=contest.id, teamid=team.id)
        coach = Coach.objects.create(first_name="Coach", last_name=str(team.id))
        MapCoachToTeam.objects.create(teamid=team.id, coachid=coach.id)
    SpecialAward.objects.create(teamid=teams[0].id, award_name="Test award")
    assignments = []
    judge_ids = []

    def team_index(i, offset):
        return i // group_size * group_size + (i + offset) % group_size

    for i in range(size):
        judge = Judge.objects.create(first_name="Test", last_name=str(i), contestid=contest.id)
        judge_ids.append(judge.pk)
        user = User.objects.create_user(username=f"judge{i}")
        MapUserToRole.objects.create(uuid=user.id, role=3, relatedid=judge.id)
        MapContestToJudge.objects.create(contestid=contest.id, judgeid=judge.id)
        MapJudgeToCluster.objects.create(
            contestid=contest.id, judgeid=judge.id,
            clusterid=clusters[i // group_size].pk, presentation=True,
        )
        group = []
        for offset in range(6):
            sheet = Scoresheet.objects.create(
                sheetType=ScoresheetEnum.PRESENTATION, isSubmitted=False
            )
            MapScoresheetToTeamJudge.objects.create(
                teamid=teams[team_index(i, offset)].id, judgeid=judge.id,
                scoresheetid=sheet.id, sheetType=sheet.sheetType,
            )
            group.append(sheet.id)
        assignments.append(group)


    for i in range(30,120):
        judge = Judge.objects.create(first_name="Test", last_name=str(i), contestid=contest.id)
        user = User.objects.create_user(username=f"judge{i}")
        MapUserToRole.objects.create(uuid=user.id, role=3, relatedid=judge.id)
        MapContestToJudge.objects.create(contestid=contest.id, judgeid=judge.id)

if __name__ == "__main__":
    with connection.cursor() as c:
        c.execute("select current_database(), current_user")
        if c.fetchone() != ("emdc_probe_1218","emdc_probe_1218"):
            raise RuntimeError("Wrong database")
        c.execute("select tablename from pg_tables where schemaname='public'")
        names = {r[0] for r in c}
        if names and "emdc_probe_marker_1218" not in names:
            raise RuntimeError("Refusing existing database")
        c.execute("create table if not exists emdc_probe_marker_1218 (created timestamptz default now())")
        c.execute("insert into emdc_probe_marker_1218 select now() where not exists (select 1 from emdc_probe_marker_1218)")
    call_command("migrate", interactive=False, verbosity=0)
    seed_contest()
    connections.close_all()
    clean = {k:v for k,v in os.environ.items() if not k.startswith("POSTGRES_")}
    clean["HOME"] = "/tmp"
    os.execvpe("gunicorn",["gunicorn","--bind","0.0.0.0:"+os.environ.get("PORT","10000"),"probe:application"],clean)

with connection.cursor() as c:
    c.execute("select extract(epoch from created) from emdc_probe_marker_1218")
    expiry = float(c.fetchone()[0]) + 7200
connections.close_all()

def application(env, respond):
    path = env["PATH_INFO"]
    method = env["REQUEST_METHOD"]
    def reply(data, code="200 OK"):
        body=json.dumps(data).encode()
        respond(code,[("Content-Type","application/json"),("Cache-Control","no-store"),("Content-Length",str(len(body)))])
        return [body]
    if path == "/ready":
        return reply({"service":"emdc-check-1218-hn","commit":os.environ.get("RENDER_GIT_COMMIT","local")})
    if (time.time() >= expiry or env.get("HTTP_X_FORWARDED_PROTO") != "https" or
        not hmac.compare_digest(hashlib.sha256(env.get("HTTP_X_PROBE_KEY","").encode()).hexdigest(),"ae4b6fc41bd638958c36b47d1fb8a4b923650bd8e6f65918aab256ea996b638e")):
        return reply({}, "404 Not Found")
    if path.startswith("/probe/"):
        try:
            contest = Contest.objects.get(name="Synthetic staging 1218")
            if path == "/probe/fixture" and method == "GET":
                return reply(dict(contest=contest.id, password=password, teams=list(Teams.objects.order_by("id").values_list("id",flat=True)),
                   judges=list(Judge.objects.order_by("id").values_list("id",flat=True)),
                   clusters=list(JudgeClusters.objects.order_by("id").values_list("id",flat=True)),
                   sheets=list(Scoresheet.objects.order_by("id").values_list("id",flat=True))))
            if path == "/probe/verify" and method == "GET":
                return reply(dict(scores=list(Scoresheet.objects.filter(isSubmitted=True).values_list("id",*[f"field{i}" for i in range(1,9)])),
                   totals=list(Teams.objects.order_by("team_rank").values_list("id","total_score","team_rank","cluster_rank"))))
            if path in ("/probe/publish", "/probe/withdraw") and method == "POST":
                contest.is_open=False
                contest.is_tabulated=True
                contest.results_published=path=="/probe/publish"
                contest.save()
                return reply({"published":contest.results_published})
            return reply({}, "404 Not Found")
        finally:
            connections.close_all()
    if ((method=="GET" and path.startswith(("/api/contest/","/api/auth/csrf/", "/api/mapping/", "/api/judge/get/")))
        or (method=="POST" and path in ("/api/login/","/api/scoreSheet/submitBatch/"))):
        return api(env,respond)
    return reply({}, "404 Not Found")
