"""Keep one ranking queue and a bounded number of requests on a small CPU."""
import os

workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
threads = int(os.environ.get("EMDC_THREADS", "6" if workers == 1 else "1"))
