from datetime import UTC
from importlib import import_module
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


def start_scheduler() -> Any | None:
    try:
        scheduler_module = import_module("apscheduler.schedulers.asyncio")
        scheduler_class = scheduler_module.AsyncIOScheduler
    except ImportError:
        logger.error("apscheduler_unavailable")
        return None

    from app.workers.async_tasks import (
        expire_pending_bookings,
        publish_outbox_batch,
        queue_booking_reminders,
        retry_notification_deliveries,
    )

    scheduler = scheduler_class(timezone=UTC)
    jobs = (
        ("publish_outbox_batch", publish_outbox_batch, 5),
        ("expire_pending_bookings", expire_pending_bookings, 60),
        ("retry_notification_deliveries", retry_notification_deliveries, 30),
        ("queue_booking_reminders", queue_booking_reminders, 300),
    )
    for job_id, function, interval_seconds in jobs:
        scheduler.add_job(
            function,
            trigger="interval",
            seconds=interval_seconds,
            id=job_id,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
            replace_existing=True,
        )
    scheduler.start()
    logger.info("apscheduler_started", recurring_job_count=len(jobs))
    return scheduler


def stop_scheduler(scheduler: Any | None) -> None:
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)
