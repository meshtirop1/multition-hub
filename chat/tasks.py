from celery import shared_task


@shared_task(name='chat.tasks.tell_about_unread', queue='default')
def tell_about_unread() -> int:
    from chat.notices import tell_about_unread as tell

    return tell()
