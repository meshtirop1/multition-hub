from celery import shared_task


@shared_task(name='ai_cloud.tasks.check_file', queue='default', time_limit=300)
def check_file(release_id: str) -> str:
    from ai_cloud.gates import check_file as check

    return check(release_id)


@shared_task(name='ai_cloud.tasks.look_after_calls', queue='default')
def look_after_calls() -> str:
    from ai_cloud import calls

    return f'{calls.end_lost_calls()} lost calls ended, {calls.delete_expired_answers()} answers deleted'
