from django.apps import AppConfig
from django.db import connections
from django.db.models.signals import post_migrate


def _lock_down_after_migrate(sender, using, **kwargs):
    # Tables added by later migrations start with RLS off, so this re-runs
    # after every `migrate` (the Docker entrypoint runs it on each start).
    from emdcbackend.db_lockdown import lock_down_public_schema

    lock_down_public_schema(connections[using])


class EmdcBackendConfig(AppConfig):
    name = "emdcbackend"

    def ready(self):
        post_migrate.connect(
            _lock_down_after_migrate,
            sender=self,
            dispatch_uid="emdcbackend.lock_down_public_schema",
        )
