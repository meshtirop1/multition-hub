from urllib.error import URLError

from celery import shared_task

from website import indexnow


@shared_task(autoretry_for=(URLError, TimeoutError), retry_backoff=60, max_retries=3, ignore_result=True)
def tell_search_engines(pages: list[str]) -> None:
    if indexnow.key():
        indexnow.send(pages)
