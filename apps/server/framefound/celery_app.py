"""Celery application object.

Lives in its own module so task modules can import it without circular
imports; `framefound.worker` remains the `-A` entrypoint and pulls in the
task modules for registration.

Queues are segregated by resource class (ADR-0004):
  default    - metadata extraction, light work
  media      - FFmpeg transcodes (CPU/NVENC heavy)
  exports    - the operator's own renders and exports; server workers only
  transcribe - ASR (GPU-eligible)
  vision     - embeddings, captions, OCR (GPU-eligible)
  local_ai   - local AI models: a wake-up only; the work is the rows of
               local_ai_jobs (local_models/jobs.py). One job at a time, at
               the lowest priority; on the Mac, worker-local-ai consumes it
"""

import time
from contextvars import ContextVar
from typing import Any, NoReturn

import structlog
from celery import Celery, Task
from celery.exceptions import Reject
from celery.schedules import crontab

from framefound.config import Settings, get_settings
from framefound.logging import configure_logging
from framefound.storage import worker_roots
from framefound.storage.worker_roots import NotHere, data_store_problem, is_remote_worker

configure_logging()


# Which jobs a worker takes first. Redis keeps one list per queue and
# priority step, and a worker empties the lower numbers first. A message
# sent with no priority counts as 0, ahead of everything, so ordinary work
# is given a number of its own and new footage one below it. Step 0 is left
# for what was already queued when this arrived, and step 9 is spare.
PRIORITY_STEPS = (0, 3, 6, 9)
PRIORITY_FIRST = 3
PRIORITY_NORMAL = 6
_PRIORITY_SEP = "\x06\x16"  # kombu's separator between a queue and its step

_first_in_line: ContextVar[bool] = ContextVar("framefound_first_in_line", default=False)


def send_first() -> None:
    """Everything queued from here on, in this task, goes ahead of ordinary
    work (processing/first.py says which files earn it). The tasks those
    start are sent at the same step, so a file keeps its place throughout."""
    _first_in_line.set(True)


def queue_keys(queue: str) -> list[str]:
    """Every Redis list holding a queue's waiting messages, one per priority
    step. Anything that counts a queue must count all of them: the plain
    name alone holds only step 0."""
    return [queue if step == 0 else f"{queue}{_PRIORITY_SEP}{step}" for step in PRIORITY_STEPS]


def _running_priority(app: Any) -> int | None:
    """The step the task running in this worker was sent at, if one is."""
    try:
        running = app.current_worker_task
        info = running.request.delivery_info if running is not None else None
        step = (info or {}).get("priority")
    except Exception:
        return None
    return step if isinstance(step, int) and not isinstance(step, bool) else None


class FrameFoundTask(Task):  # type: ignore[misc]
    """Every FrameFound task. Adds one thing: on a worker running on another
    machine (docs/remote-workers.md), a job that machine cannot do goes back
    to its queue for another worker instead of failing.

    Two cases: the shared data store is not mounted there (checked before
    every task, so nothing is ever written to an empty mountpoint), or the
    task raised NotHere (a library it has no mapping for, or whose share it
    cannot see). On the server neither can happen and this is a pass-through.
    """

    # Most tasks autoretry on any exception, which would turn a hand-back into
    # a counted retry — and, after a few, a failure.
    dont_autoretry_for = (Reject, NotHere)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if not is_remote_worker():
            return super().__call__(*args, **kwargs)
        problem = data_store_problem(get_settings().data_dir)
        if problem is not None:
            self._hand_back(problem)
        try:
            return super().__call__(*args, **kwargs)
        except NotHere as err:
            self._hand_back(str(err))

    def apply_async(self, args: Any = None, kwargs: Any = None, **options: Any) -> Any:
        if "priority" not in options:
            if _first_in_line.get():
                options["priority"] = PRIORITY_FIRST
            else:
                # A stage hands its place on to the stages it starts. Celery
                # has a setting for this (task_inherit_parent_priority), but
                # it only fills in a priority nobody gave, and the default
                # step below counts as given.
                # Only "first" is handed on. A job queued before priorities
                # existed runs at step 0; its children go back to ordinary.
                if _running_priority(self.app) == PRIORITY_FIRST:
                    options["priority"] = PRIORITY_FIRST
        return super().apply_async(args, kwargs, **options)

    def _hand_back(self, reason: str) -> NoReturn:
        structlog.get_logger().warning("task.handed_back", task=self.name, reason=reason)
        time.sleep(worker_roots.HAND_BACK_PAUSE_S)
        raise Reject(reason, requeue=True)


celery_app = Celery("framefound", broker=get_settings().redis_url, task_cls=FrameFoundTask)
celery_app.conf.update(
    task_default_queue="default",
    task_acks_late=True,  # a killed worker re-queues the job instead of losing it
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # long-running media jobs: no hoarding
    # With acks_late on Redis, a message still unacked after the visibility
    # timeout is put back on its queue while the first run carries on.
    # kombu's default is one hour, and a long auction recording (the speech
    # mix alone may take two, then Whisper on a no-AVX CPU) outlived it: the
    # copy ran as soon as the original finished, outlived the hour too, and
    # the only transcribe slot re-transcribed the same file in a loop. The
    # 4 h proxy transcode was exposed the same way. Twelve hours is twice
    # the scanner's ORPHAN_JOB_AGE (6 h, when a "running" job is declared
    # dead), so the broker never redelivers a run the scanner still thinks
    # is alive. The cost falls on every deploy or restart mid-run: Celery's
    # warm shutdown (SIGTERM) waits for the task rather than requeueing it,
    # docker stop SIGKILLs it after 10 s, and the unacked message only comes
    # back when this timeout runs out — up to 12 h. Only a dying child
    # process (task_reject_on_worker_lost) requeues at once. The scanner's
    # transcript sweep waits out the same 12 h (BROKER_REDELIVERY_AGE, held
    # equal by a test) so that copy is the only one: queueing its own at
    # the 6 h reap heard the whole file twice.
    broker_transport_options={
        "visibility_timeout": 12 * 3600,
        "priority_steps": list(PRIORITY_STEPS),
    },
    # New footage first (processing/first.py): ordinary work at one step, a
    # file from a hot folder a step ahead, and each stage hands its place on
    # to the stages it starts (FrameFoundTask.apply_async).
    task_default_priority=PRIORITY_NORMAL,
    broker_connection_retry_on_startup=True,
    result_backend=None,  # results live in our own tables, not Redis
    timezone="UTC",
    beat_schedule={
        # Library scan schedules run in the scanner service, not beat.
        # TODO(m3): derivative retention cleanup
        # TODO(m7): DDNS update checks
        # The tag learner's safety net. New media is scored against every
        # learned tag as it is embedded; this re-runs every tag against the
        # whole library to catch what that missed and refresh each bar.
        "tag-suggest-sweep": {
            "task": "framefound.suggest_all_tags",
            "schedule": crontab(hour=7, minute=40),  # 02:40 Eastern
        },
        # The Claude tag reviewer's nightly sweep. The task itself checks
        # whether automatic review is on, so scheduling it is free when off.
        "ai-tag-review-sweep": {
            "task": "framefound.review_sweep",
            "schedule": crontab(hour=8, minute=20),  # 03:20 Eastern
        },
        # What was learned about people that day, taken to the faces already
        # in the catalogue (ai/face_recheck.py). The task checks whether
        # faces are on. After the two sweeps above, so they do not share the
        # processor.
        "face-recheck-overnight": {
            "task": "framefound.recheck_faces",
            "schedule": crontab(hour=9, minute=0),  # 04:00 Eastern
            "kwargs": {"trigger": "overnight"},
        },
    },
)


# The local-AI lane's tick (local_models/jobs.py): what starts a job when the
# overnight window opens or a pause is lifted from another tab, reaps a job
# whose worker died, and unloads a model that may no longer be loaded. Once a
# minute, in UTC like every beat entry; whether it is overnight is decided by
# the Mac's own clock inside the tick, never by a crontab. `expires` so ticks
# cannot pile up behind a long download (the lane runs one job at a time).
LOCAL_AI_TICK: dict[str, Any] = {
    "task": "framefound.local_ai_tick",
    "schedule": 60.0,
    "options": {"expires": 50},
}


def local_ai_beat(settings: Settings | None = None) -> dict[str, dict[str, Any]]:
    """The beat entries local AI adds: the tick, only on an install that can run
    models. The containers get none (D26): there is nothing there for it to do.
    Nor does the review copy (demo mode): its jobs run inside the API, and a
    worker ticking beside it would drive stand-ins of its own (P30)."""
    from framefound import local_models

    if local_models.availability(settings).mode != "ready":
        return {}
    return {"local-ai-tick": {**LOCAL_AI_TICK, "options": dict(LOCAL_AI_TICK["options"])}}


celery_app.conf.beat_schedule.update(local_ai_beat())
