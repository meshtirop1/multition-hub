"""The addresses for clients, under /api/v1/ai/ (docs/AI_CLIENT_API.md). Closed unless AI_GATEWAY_ENABLED is on."""

from __future__ import annotations

import json
import logging

from django.conf import settings
from django.http import Http404
from rest_framework.exceptions import APIException
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_cloud import calls, gateway
from ai_cloud.models import ModelRelease
from deployments.api_views import authenticate_tenant_key

logger = logging.getLogger(__name__)

MAX_BYTES = 1024 * 1024


class GatewayView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    renderer_classes = [JSONRenderer]
    metadata_class = None  # No OPTIONS answer for people without a key.
    schema = None

    def initial(self, request, *args, **kwargs):
        if not settings.AI_GATEWAY_ENABLED:
            raise Http404
        super().initial(request, *args, **kwargs)

    def handle_exception(self, exc):
        if isinstance(exc, gateway.CallRefused):
            return _refusal(exc)
        if isinstance(exc, (APIException, Http404)):
            return super().handle_exception(exc)
        # Only the kind of error. Its text, or the mail that Django would send, could repeat what the client sent.
        logger.error('An AI call ended with %s', type(exc).__name__)
        return Response({'code': 'internal_error', 'detail': 'Something went wrong on our side.'}, status=500)


class RunView(GatewayView):
    def post(self, request):
        # Both before the key: nothing may read a form or a big body into memory, also not the report of an error.
        if (request.content_type or '').partition(';')[0].strip().lower() != 'application/json':
            raise gateway.CallRefused(415, 'json_needed', 'Send JSON, with "Content-Type: application/json".')
        if _length(request) > MAX_BYTES:
            raise gateway.CallRefused(413, 'too_large', 'A request can have at most 1 MB.')
        key, problem = authenticate_tenant_key(request, 'inference:run')
        if problem is not None:
            return problem
        answered = gateway.run(key, number=request.headers.get('Idempotency-Key', '').strip(), data=_json(request))
        return _answer(answered)


class CallView(GatewayView):
    def get(self, request, pk):
        key, problem = authenticate_tenant_key(request, 'inference:read')
        if problem is not None:
            return problem
        call = calls.find(key, pk=pk)
        if call is None:
            raise gateway.CallRefused(404, 'unknown_call', 'You have no call with this ID.')
        if call.state == call.State.FAILED:
            return Response({**_facts(call), 'code': call.failure, 'detail': gateway.FAILURES[call.failure][1]})
        return _answer(gateway.read(call))


def _length(request) -> int:
    try:
        return int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        return 0


def _json(request):
    def refuse(_word):
        raise ValueError

    try:
        return json.loads(request._request.body, parse_constant=refuse)
    except (ValueError, RecursionError):
        raise gateway.CallRefused(400, 'invalid_json', 'This is not valid JSON.') from None


def _facts(call) -> dict:
    return {
        'call_id': str(call.pk),
        'model': str(call.release),
        'state': call.state,
        'is_test': call.is_test,
        'accepted_at': call.accepted_at.isoformat(),
    }


def _answer(answered: gateway.Answered) -> Response:
    call = answered.call
    return Response({
        **_facts(call),
        'repeated': answered.repeated,
        'answer': answered.answer,
        'notice': call.release.notice,
        'model_is_stopped': call.release.stage == ModelRelease.Stage.STOPPED,
    })


def _refusal(refused: gateway.CallRefused) -> Response:
    body = {'code': refused.code, 'detail': refused.detail}
    if refused.call is not None:
        body |= _facts(refused.call)
    headers = {'Retry-After': str(refused.retry_after)} if refused.retry_after else None
    return Response(body, status=refused.status, headers=headers)
