from fastapi import APIRouter, Depends
from app.core.security import get_current_user
from pydantic import BaseModel

from app.ai.agent import get_agent
from app.services.stock_analysis_service import message_text

# Used by the Expo app only: login required.
router = APIRouter(prefix="/api/v1", tags=["Chat"], dependencies=[Depends(get_current_user)])


class ChatRequest(BaseModel):
    question: str


@router.post("/chat")
async def chat(req: ChatRequest):

    print(repr(req.question))

    result = get_agent().invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": req.question
                }
            ]
        }
    )

    message = result["messages"][-1]

    # The content can start with a reasoning part, which has no text.
    return {
        "answer": message_text(message)
    }
