# Historical credential exposure

Removing the database exports from the current source tree does not remove
password hashes or credentials from existing Git history and repository copies.
The new image exclusions also prevent environment files and database archives
from being included in future image builds.

Run `python scripts/check_private_files.py` from the repository root after
staging changes. The same filename check runs in CI. It does not inspect
file contents or old commits and cannot establish that credentials have
been rotated. Keep operational settings, including `backup.env`, outside
the repository.

Before deployment, coordinate these steps with the account and hosting owners:

1. Identify which exported users and credentials still exist in the live system.
   Do not paste password hashes, tokens, or passwords into PRs or issue comments.
2. Reset affected individual account passwords and rotate any exposed shared
   judge/organizer passwords. Arrange how contest staff receive replacement
   credentials before invalidating the old ones.
3. Invalidate affected authenticated sessions after the replacement credentials
   are ready. Confirm old sessions cannot access private routes.
4. Rotate database, mail, or hosting secrets only if those secrets were exposed.
   Update the corresponding deployment configuration and verify connectivity.
5. Verify old credentials fail and replacement credentials work for each role.
   Document the completion date and responsible person, without recording secrets.

History cleanup requires separate coordination with repository owners and
contributors. Rewriting history is not a substitute for credential rotation.

These actions have not been performed by a migration or startup script. A
database migration must not unexpectedly lock out contest staff.
