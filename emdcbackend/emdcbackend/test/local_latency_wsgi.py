"""Opt-in entry point for the disposable local judge rehearsal only."""
import os
import time

from django.db.backends.signals import connection_created
from django.dispatch import receiver

if (os.getenv("POSTGRES_HOST"), os.getenv("POSTGRES_DB")) != ("127.0.0.1", "test_emdc_burst"):
    raise RuntimeError("Query delay is restricted to the local rehearsal database.")

delay_ms = int(os.environ["EMDC_TEST_QUERY_DELAY_MS"])
if not 1 <= delay_ms <= 50:
    raise ValueError("Choose a delay between 1 and 50 milliseconds.")


def _delay_query(execute, sql, params, many, context):
    time.sleep(delay_ms / 1000)
    return execute(sql, params, many, context)


@receiver(connection_created)
def _install_delay(sender, connection, **kwargs):
    # Django can reopen the same wrapper after its connection expires.
    if _delay_query not in connection.execute_wrappers:
        connection.execute_wrappers.append(_delay_query)


# Install the signal before opening any application connections.
from ..wsgi import application  # noqa: E402,F401
