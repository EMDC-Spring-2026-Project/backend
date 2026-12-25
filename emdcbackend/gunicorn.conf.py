"""Keep one ranking queue and a bounded number of requests on a small CPU."""
import os

workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
# A small thread pool avoids spending the free instance's CPU budget on
# contention while allowing another request through during database waits.
threads = int(os.environ.get("EMDC_THREADS", "2" if workers == 1 else "1"))
