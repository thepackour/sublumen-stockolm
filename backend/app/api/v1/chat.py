from fastapi import APIRouter, Depends
from app.core.security import get_current_user
from pydantic import BaseModel

from app.ai.agent import agent

# Used by the Expo app only: login required.
router = APIRouter(prefix="/api/v1", tags=["Chat"], dependencies=[Depends(get_current_user)])


class ChatRequest(BaseModel):
    question: str


@router.post("/chat")
async def chat(req: ChatRequest):

    print(repr(req.question))

    result = agent.invoke(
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

    if isinstance(message.content, list):
        answer = message.content[0]["text"]
    else:
        answer = message.content

    return {
        "answer": answer
    }
