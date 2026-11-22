"""Job child process: ``python -m app.jobs.runner <job_id>``.

Started by the worker supervisor in its own session/process group so the
supervisor can kill the job together with any ffmpeg children.
"""
from __future__ import annotations

import logging
import sqlite3
import sys
import traceback

from sqlalchemy.exc import OperationalError

from app.core.db import init_engine
from app.core.ffmpeg import FFmpegError
from app.core.logging import setup_logging
from app.jobs import queue
from app.jobs.context import JobCancelled, JobContext, PermanentJobError, RetryableJobError


def run(job_id: str) -> int:
    log = setup_logging("beatsync.job")
    init_engine()
    from app.jobs.handlers import HANDLERS
    from app.video.probe import MediaValidationError

    try:
        ctx = JobContext(job_id)
    except Exception as e:  # noqa: BLE001
        log.error("cannot load job %s: %s", job_id, e)
        return 2
    handler = HANDLERS.get(ctx.kind)
    if handler is None:
        queue.finish(job_id, status="failed", error=f"Unknown job kind '{ctx.kind}'")
        return 0
    log.info("job %s (%s) attempt %s starting", job_id, ctx.kind, ctx.attempts)
    try:
        result = handler(ctx) or {}
        final = queue.finish(job_id, status="succeeded", result=result)
        log.info("job %s finished: %s", job_id, final)
    except JobCancelled:
        queue.finish(job_id, status="cancelled")
        log.info("job %s cancelled", job_id)
    except (PermanentJobError, MediaValidationError, ValueError) as e:
        _on_failure(ctx, str(e))
        queue.finish(job_id, status="failed", error=str(e), retryable=False)
        log.warning("job %s failed permanently: %s", job_id, e)
    except (RetryableJobError, OSError, OperationalError, sqlite3.OperationalError, FFmpegError) as e:
        retry = not isinstance(e, FFmpegError) or e.retryable or ctx.attempts < 2
        status = queue.finish(job_id, status="failed", error=str(e), retryable=retry)
        if status == "failed":
            _on_failure(ctx, str(e))
        log.warning("job %s error (%s): %s", job_id, status, e)
    except Exception as e:  # noqa: BLE001
        log.error("job %s crashed: %s\n%s", job_id, e, traceback.format_exc())
        _on_failure(ctx, f"Internal error: {e}")
        queue.finish(job_id, status="failed", error=f"Internal error: {e}", retryable=False)
    return 0


def _on_failure(ctx: JobContext, error: str) -> None:
    from app.jobs.handlers import ON_FAILURE

    fn = ON_FAILURE.get(ctx.kind)
    if fn:
        try:
            fn(ctx, error)
        except Exception:  # noqa: BLE001
            logging.getLogger("beatsync.job").exception("failure hook error")


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
