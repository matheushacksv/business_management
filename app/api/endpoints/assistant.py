from ninja import Router, Schema
from pydantic import Field

from apps.assistant.services import ask_service

router = Router(tags=['Assistant'])


class AskIn(Schema):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None  # None = new conversation
    page: str = Field('', max_length=300)  # screen the user is on (e.g. /dunning?card=31)


class AskOut(Schema):
    conversation_id: int
    reply: str  # markdown, links relative to the app


@router.post('/assistant', response=AskOut)
def ask_endpoint(request, data: AskIn):
    """Admin only. Read-only answers, links and lookups (phase 1)."""
    conv, reply = ask_service(user=request.user, text=data.message, conversation_id=data.conversation_id, page=data.page)
    return {'conversation_id': conv.pk, 'reply': reply}
