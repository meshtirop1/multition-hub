"""Messages between a client and Multition. Both sides read all of them."""

from __future__ import annotations

from security_ops.dlp import scan_text_for_phi
from services.access_rules import OPEN_WORK, TAKE_PART, WORK_ON_PROJECT, need, step
from services.models import Message, ServiceRequest
from services.notifications import record, tell_client, tell_staff
from services.requests import lock
from services.states import StepRefused

CLOSED = (ServiceRequest.Status.DECLINED, ServiceRequest.Status.WITHDRAWN)


def why_closed(service_request) -> str:
    if service_request.organization_id is None:
        return 'Messages can be sent once the client space is open.'
    if service_request.status in CLOSED:
        return 'This request is closed, so no more messages can be sent.'
    return ''


@step
def send_message(service_request, body: str, *, by, from_client: bool, request=None) -> Message:
    need(by, TAKE_PART if from_client else WORK_ON_PROJECT, service_request, request=request)
    service_request = lock(service_request)
    if reason := why_closed(service_request):
        raise StepRefused(reason)
    if found := scan_text_for_phi(body):
        # Messages are not encrypted like files are, so records of patients and card numbers do not belong here.
        raise StepRefused(f'The message seems to contain: {", ".join(match.label for match in found)}. Leave it out.')
    message = Message.objects.create(request=service_request, author=by, from_client=from_client, body=body)
    record('message_sent', service_request, by=by, request=request, message=message.pk)
    if from_client:
        tell_staff(service_request, OPEN_WORK, 'New message', 'The client sent a message.')
    else:
        tell_client(service_request, 'New message', 'There is a new message for you.')
    return message
