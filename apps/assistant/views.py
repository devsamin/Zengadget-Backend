import json

from django.conf import settings
from django.http import StreamingHttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions, status
from rest_framework.permissions import AllowAny
from rest_framework.utils.encoders import JSONEncoder
from rest_framework.views import APIView

from utils.camelcase import camelize

from . import services
from .serializers import ChatSerializer


class AssistantOff(exceptions.APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "The assistant is not available."
    default_code = "assistant_off"


def _server_sent_events(events):
    for name, data in events:
        yield f"event: {name}\ndata: {json.dumps(camelize(data), cls=JSONEncoder)}\n\n"


@extend_schema(
    tags=["assistant"], request=ChatSerializer, responses={(200, "text/event-stream"): OpenApiTypes.STR}
)
class ChatView(APIView):
    """
    Ask the shopping assistant. The answer is a stream of server-sent events: `status`, `delta`
    (text as it is written), then `done` (final text, product cards, web sources) or `error`.
    Signed-in customers can also ask about their own orders.
    """

    permission_classes = [AllowAny]
    throttle_scope = "assistant"

    def post(self, request):
        if not settings.ASSISTANT_ENABLED:
            raise AssistantOff
        serializer = ChatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user_id = request.user.pk if request.user.is_authenticated else None
        events = services.reply(user_id=user_id, **serializer.validated_data)
        response = StreamingHttpResponse(_server_sent_events(events), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"  # proxies: pass each event on at once
        response["Content-Encoding"] = "identity"  # GZipMiddleware would hold the text back
        return response
