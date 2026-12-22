"""Background work for the POP page (system design 8.2, 10): generating a deck, reading an
uploaded template. The POC runs it in a thread of the web process and keeps its progress in the
database (models.Task), so the page can show it, also after leaving and coming back.

While a task runs it reports every few seconds (heartbeat). A restart of the web process ends its
threads without a word: a task that has not reported for settings.POP_TASK_STALE_SECONDS is
marked interrupted, and the page offers to try again.
"""

import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import connections
from django.utils import timezone

from apps.pop.models import TaskStatus

log = logging.getLogger(__name__)
BEAT_SECONDS = 5
INTERRUPTED = "中断了（服务器重启或出错），请重试"


def start(target, *args):
    """Run target(*args) in the background; inline (in the request) when POP_TASKS_INLINE."""
    if settings.POP_TASKS_INLINE:
        target(*args)
        return
    threading.Thread(target=_run, args=(target, args), name=f"pop-{target.__name__}", daemon=True).start()


def _run(target, args):
    try:
        target(*args)
    except Exception:  # the task records its own failure; this only keeps the thread from dying loudly
        log.exception("POP background task %s failed", target.__name__)
    finally:
        connections.close_all()


class heartbeat:
    """`with heartbeat(Model, pk):` keeps the row's heartbeat_at fresh while the work inside runs,
    also through long single steps (LibreOffice converting a deck)."""

    def __init__(self, model, pk):
        self.model, self.pk = model, pk
        self.stop = threading.Event()
        self.thread = None

    def __enter__(self):
        self.model.objects.filter(pk=self.pk).update(heartbeat_at=timezone.now())
        if not settings.POP_TASKS_INLINE:
            self.thread = threading.Thread(target=self._beat, name="pop-heartbeat", daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=BEAT_SECONDS + 1)
        return False

    def _beat(self):
        try:
            while not self.stop.wait(BEAT_SECONDS):
                self.model.objects.filter(pk=self.pk, status=TaskStatus.RUNNING).update(heartbeat_at=timezone.now())
        finally:
            connections.close_all()


def report(model, pk, **fields):
    """Save progress (and that the task is alive) without touching the task's other fields."""
    model.objects.filter(pk=pk).update(heartbeat_at=timezone.now(), **fields)


def finish(task, status=TaskStatus.DONE, error=""):
    task.status, task.error, task.finished_at = status, error, timezone.now()
    task.save(update_fields=["status", "error", "finished_at"])


def mark_interrupted(queryset):
    """Running tasks that stopped reporting: cut off by a restart. Returns how many."""
    stale = timezone.now() - timedelta(seconds=settings.POP_TASK_STALE_SECONDS)
    return queryset.filter(status=TaskStatus.RUNNING, heartbeat_at__lt=stale).update(
        status=TaskStatus.INTERRUPTED, error=INTERRUPTED, finished_at=timezone.now(),
    )
