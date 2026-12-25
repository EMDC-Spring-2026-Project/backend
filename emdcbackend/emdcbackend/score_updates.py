"""Reusable query layouts for scoring. No values are cached between requests."""
from functools import lru_cache

from django.db import DatabaseError, connection
from psycopg import sql

from .models import (
    MapContestToJudge, MapContestToTeam, MapScoresheetToTeamJudge,
    MapUserToRole, Scoresheet,
)


_SHEET_FIELDS = tuple(f.attname for f in Scoresheet._meta.concrete_fields)


@lru_cache(maxsize=1)
def _lock_sql():
    meta = Scoresheet._meta
    columns = sql.SQL(", ").join(sql.Identifier(field.column) for field in meta.concrete_fields)
    return sql.SQL(
        "SELECT {columns} FROM {table} WHERE {pk} = ANY(%s) ORDER BY {pk} FOR UPDATE"
    ).format(columns=columns, table=sql.Identifier(meta.db_table),
             pk=sql.Identifier(meta.pk.column)).as_string(connection.connection)


def lock_score_rows(ids):
    """Acquire all row locks in primary-key order before reading assignments."""
    if connection.vendor != "postgresql":
        return Scoresheet.objects.select_for_update().order_by("pk").in_bulk(ids)
    if not connection.in_atomic_block:
        raise RuntimeError("Scoresheet locks require an atomic transaction.")
    with connection.cursor() as cursor:
        cursor.execute(_lock_sql(), [list(ids)])
        sheets = (Scoresheet.from_db(connection.alias, _SHEET_FIELDS, row) for row in cursor)
        return {sheet.pk: sheet for sheet in sheets}


@lru_cache(maxsize=1)
def _access_sql():
    # Two independent joins in one round trip and one database snapshot.
    # A cross join would multiply assignments by the number of user roles.
    # LEFT JOIN preserves assignments with no contest. Only roles of type
    # judge contribute judge contests, even if role IDs overlap.
    return sql.SQL("""
        SELECT r.role, r.relatedid, NULL AS sheet, NULL AS team, NULL AS judge, j.contestid
        FROM {roles} r
        LEFT JOIN {judges} j
          ON r.role = %s AND j.judgeid = r.relatedid
        WHERE r.uuid = %s
        UNION ALL
        SELECT NULL, NULL, m.scoresheetid, m.teamid, m.judgeid, t.contestid
        FROM {mappings} m
        LEFT JOIN {teams} t ON t.teamid = m.teamid
        WHERE m.scoresheetid = ANY(%s)
    """).format(
        roles=sql.Identifier(MapUserToRole._meta.db_table),
        judges=sql.Identifier(MapContestToJudge._meta.db_table),
        mappings=sql.Identifier(MapScoresheetToTeamJudge._meta.db_table),
        teams=sql.Identifier(MapContestToTeam._meta.db_table),
    ).as_string(connection.connection).strip()


def score_access(user_id, sheet_ids):
    """Read fresh role and assignment data. Keep each team's full contest set."""
    roles, judge_contests = set(), set()
    links = {pk: set() for pk in sheet_ids}
    contests = {}
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(_access_sql(), [MapUserToRole.RoleEnum.JUDGE.value, user_id, list(sheet_ids)])
            for role, related, sheet, team, judge, contest in cursor:
                if sheet is None:
                    roles.add((role, related))
                    if contest is not None:
                        judge_contests.add(contest)
                else:
                    links[sheet].add((team, judge))
                    ids = contests.setdefault(team, set())
                    if contest is not None:
                        ids.add(contest)
    else:
        roles.update(MapUserToRole.objects.filter(uuid=user_id).values_list("role", "relatedid"))
        judges = {pk for role, pk in roles if role == MapUserToRole.RoleEnum.JUDGE}
        judge_contests.update(MapContestToJudge.objects.filter(
            judgeid__in=judges
        ).values_list("contestid", flat=True))
        for sheet, team, judge in MapScoresheetToTeamJudge.objects.filter(
            scoresheetid__in=sheet_ids
        ).values_list("scoresheetid", "teamid", "judgeid"):
            links[sheet].add((team, judge))
            contests[team] = set()
        for team, contest in MapContestToTeam.objects.filter(
            teamid__in=contests.keys()
        ).values_list("teamid", "contestid"):
            contests[team].add(contest)
    return roles, judge_contests, links, contests


@lru_cache(maxsize=64)
def _postgres_update(model, field_names):
    """Reuse only the SQL layout, never any score values or connections."""
    meta = model._meta
    fields = [meta.pk, *(meta.get_field(name) for name in field_names)]
    columns = [sql.Identifier(f.column) for f in fields]
    arrays = [sql.SQL("%s::{}[]").format(sql.SQL(f.db_type(connection))) for f in fields]
    assignments = [sql.SQL("{} = src.{}").format(col, col) for col in columns[1:]]
    comma = sql.SQL(", ")
    statement = sql.SQL(
        "UPDATE {} AS dest SET {} FROM unnest({}) AS src({}) WHERE dest.{} = src.{}"
    ).format(
        sql.Identifier(meta.db_table), comma.join(assignments), comma.join(arrays),
        comma.join(columns), columns[0], columns[0],
    )
    # Render identifiers once. Values still use bound parameters on every write.
    return statement.as_string(connection.connection), tuple(f.attname for f in fields)


def update_score_rows(rows, field_names):
    """Update existing rows only. Callers supply unique, validated model instances.

    PostgreSQL takes one typed array per column, including nullable scores.
    All identifiers and types come from model metadata. Values are bound
    separately, including comments. Like bulk_update, this skips save hooks.
    """
    if not rows or not field_names:
        return
    model = type(rows[0])
    if connection.vendor != "postgresql":
        count = model.objects.bulk_update(rows, field_names)
    else:
        statement, attributes = _postgres_update(model, tuple(field_names))
        params = [[getattr(row, name) for row in rows] for name in attributes]
        with connection.cursor() as cursor:
            cursor.execute(statement, params)
            count = cursor.rowcount
    if count != len(rows):
        raise DatabaseError("Not all score rows could be updated.")
