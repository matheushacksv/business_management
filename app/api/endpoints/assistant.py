from datetime import datetime
from typing import Literal

from django.http import StreamingHttpResponse
from ninja import Router, Schema
from pydantic import Field

from api.endpoints.assistant_actions import ActionOut
from apps.assistant.services import (
    conversation_service, conversations_service, delete_conversation_service, stream_service, usage_service,
)

router = Router(tags=['Assistant'])


class SelectionIn(Schema):
    kind: Literal['transactions']
    ids: list[int] = Field(max_length=200)


class AskIn(Schema):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None  # None = new conversation
    page: str = Field('', max_length=300)  # screen the user is on (e.g. /dunning?card=31)
    selection: SelectionIn | None = None  # rows selected on that screen


class ConversationOut(Schema):
    id: int
    title: str
    updated_at: datetime


class MessageOut(Schema):
    id: str
    role: Literal['user', 'assistant']
    text: str  # markdown, links relative to the app
    actions: list[ActionOut]


class ConversationDetailOut(Schema):
    id: int
    title: str
    messages: list[MessageOut]


class UsageOut(Schema):
    month: str  # YYYY-MM
    conversations: int
    input_tokens: int
    output_tokens: int


@router.post('/assistant/stream')
def stream_endpoint(request, data: AskIn):
    """Admin only. Server-sent events, each `data: {json}`: status {text} while a tool runs, delta {text}, reset {text}
    (the answer so far, replaced), action {action}, then done {conversation_id} or error {message, conversation_id}."""
    events = stream_service(user=request.user, text=data.message, conversation_id=data.conversation_id, page=data.page,
                            selection=data.selection.dict() if data.selection else None)
    response = StreamingHttpResponse(events, content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


@router.get('/assistant/conversations', response=list[ConversationOut])
def conversations_endpoint(request):
    return conversations_service(user=request.user)


@router.get('/assistant/conversations/{conversation_id}', response=ConversationDetailOut)
def conversation_endpoint(request, conversation_id: int):
    return conversation_service(user=request.user, conversation_id=conversation_id)


@router.delete('/assistant/conversations/{conversation_id}', response={204: None})
def delete_conversation_endpoint(request, conversation_id: int):
    delete_conversation_service(user=request.user, conversation_id=conversation_id)
    return 204, None


@router.get('/assistant/usage', response=list[UsageOut])
def usage_endpoint(request):
    return usage_service(user=request.user)
