import logging
from datetime import timedelta

from celery import shared_task

logger = logging.getLogger(__name__)

# An item still waiting after this time lost its task, for example because the worker was restarted.
PREPARE_AGAIN_AFTER = timedelta(minutes=10)
# Longer than the task may run, so a file that is being made is not started a second time.
MAKE_AGAIN_AFTER = timedelta(minutes=40)
GIVE_UP_AFTER = timedelta(days=1)


@shared_task(name='annotation.tasks.prepare_item', queue='default')
def prepare_item(item_id: str) -> str:
    from annotation.content import prepare

    return prepare(item_id)


@shared_task(name='annotation.tasks.measure_agreement', queue='default')
def measure_agreement(batch_id: str) -> None:
    from annotation.models import Batch
    from annotation.quality import measure

    measure(Batch.objects.select_related('project').get(pk=batch_id))


# A large project needs more than the usual five minutes.
@shared_task(name='annotation.tasks.make_result', queue='default', soft_time_limit=1500, time_limit=1800)
def make_result(result_id: str) -> str:
    from annotation.results import make

    return make(result_id)


@shared_task(name='annotation.tasks.delete_withdrawn_copies', queue='default')
def delete_withdrawn_copies() -> int:
    from annotation.upkeep import delete_withdrawn_copies as delete

    return delete()


@shared_task(name='annotation.tasks.upkeep', queue='default')
def upkeep() -> dict:
    """Every ten minutes. One part that fails does not stop the others."""
    from annotation import quality, upkeep as parts

    done = {}
    for name, part in (
        ('claims_released', parts.release_old_claims),
        ('annotators_paused', quality.check_annotators),
        ('items_taken_out', parts.drop_removed_files),
        ('items_prepared_again', parts.prepare_again),
        ('batches_measured', parts.measure_again),
        ('copies_deleted', parts.delete_withdrawn_copies),
        ('results_removed', parts.remove_old_results),
        ('results_made_again', parts.make_again),
    ):
        try:
            done[name] = part()
        except Exception:
            logger.exception('Annotation upkeep failed at %s', name)
            done[name] = 'failed'
    return done


@shared_task(name='annotation.tasks.refresh_shown_numbers', queue='default')
def refresh_shown_numbers() -> int:
    from annotation.quality import refresh_shown_numbers as refresh

    return refresh()
