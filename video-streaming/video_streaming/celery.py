from celery import Celery
from video_streaming import settings


# celery instance
celery_app = Celery('tasks', task_cls=settings.BASE_TASK_CLASS)
celery_app.config_from_object(settings, namespace='CELERY')
celery_app.autodiscover_tasks(settings.AUTO_DISCOVER_TASKS)

# Ensure group/chain helpers imported from celery use this configured app.
celery_app.set_default()
celery_app.set_current()


# The worker publishes a short-lived, verified FFmpeg profile registry for
# the gRPC process in this same service container. API-only processes simply
# never emit worker lifecycle signals.
from video_streaming.workflows.worker_capability_registry import (
    connect_worker_capability_signals,
)

connect_worker_capability_signals()
