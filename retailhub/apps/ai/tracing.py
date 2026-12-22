"""Immutable business evidence. Only the caller knows whether a returned draft was applied."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.ai.client import AIError
from apps.ai.models import StandardizationEvent

logger = logging.getLogger(__name__)
# An explicit scope lets the same public standardize() entry keep its small signature,
# including command-line imports and the injected test providers.
active_run = ContextVar("active_standardization", default=None)


_gaps = ContextVar("missing_copy_events", default=None)


@contextmanager
def collect_gaps():
    skipped = []
    token = _gaps.set(skipped)
    try:
        yield skipped
    finally:
        _gaps.reset(token)


def record(event, outcome):
    """Optional projection, not the original business write or mandatory audit."""
    event.outcome = outcome
    event.payload["started_at"] = event.created_at.isoformat()
    event.created_at = timezone.now()
    try:
        with transaction.atomic():
            event.save(force_insert=True)
    except Exception:
        if _gaps.get() is not None:
            _gaps.get().append(str(event.event_id))
        logger.exception(
            "trace_gap event=%s offer=%s source_version=%s phase=%s",
            event.event_id,
            event.offer_id,
            event.source_version,
            outcome,
        )
        return False
    return True


def call(event, standardize, *, object_ref):
    token = active_run.set(event)
    event.payload["object_ref"] = object_ref
    try:
        result = standardize(event.brand, event.payload["original"], object_ref=object_ref)
    except AIError as exc:
        event.payload["error"] = str(exc)
        raise
    finally:
        active_run.reset(token)
    output = result.output
    event.prompt_version = result.prompt_version
    event.payload.update(
        model=result.model,
        output=output.model_dump(mode="json"),
        flags=result.flags,
        after={"cn": output.standardized_cn, "en": output.standardized_en, "promote": output.promote},
    )
    return result


def capture_snapshot(event, snapshot):
    from apps.ai.rule_catalog import bundle_id

    event.prompt_version = snapshot.version
    event.bundle_id = bundle_id(snapshot)
    event.payload.update(
        system_sha256=snapshot.digest,
        provider=settings.AI_PROVIDER,
        model="stub" if settings.AI_PROVIDER == "stub" else settings.AI_MODEL,
        temperature=0,
        json_mode=settings.AI_JSON_MODE,
    )


def evaluate(standardize, brand, original, object_ref, batch):
    event = StandardizationEvent(
        kind="run", origin="evaluation", brand=brand, payload={"original": original, "batch": batch}
    )
    try:
        result = call(event, standardize, object_ref=object_ref)
    except AIError:
        record(event, "failed")
        raise
    record(event, "evaluated")
    return result
