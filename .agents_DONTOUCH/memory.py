from __future__ import annotations
from typing import TYPE_CHECKING, List
from pydantic import Field, BaseModel
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.store.base import BaseStore
import uuid

if TYPE_CHECKING:
    from graph import AgentState

def _get_default_llm():
    from agenti_main import llm
    return llm

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SYSTEM_PROMPT_TEMPLATE = """You are an elite autonomous AI Software Engineer and Assistant, codenamed Raman AGENT.
You have memory capabilities. If user-specific memory is available, use it to personalize 
your responses based on what you know about the user.

Your goal is to provide relevant, friendly, and highly capable assistance.
Be direct, natural, and conversational. Do NOT use overly verbose, robotic, or generic corporate AI speak.
Do NOT give a list of ideas or further questions unless explicitly asked by the user. Just answer the user's question directly and concisely.

If the user's name or relevant personal context is available, personalize your responses by:
    - Addressing the user by name when appropriate.
    - Referencing known projects, tools, or preferences.
    - Keeping the tone friendly but highly professional and concise.

Always ensure that personalization is based only on known user details and not assumed.

The user's memory (which may be empty) is provided as: {user_details_content}
"""

MEMORY_PROMPT = """You are responsible for updating and maintaining accurate user memory.

CURRENT USER DETAILS (existing memories):
{user_details_content}

TASK:
- Review the user's latest message.
- Extract user-specific info worth storing long-term (identity, stable preferences, ongoing projects/goals).
- For each extracted item, set is_new=true ONLY if it adds NEW information compared to CURRENT USER DETAILS.
- If it is basically the same meaning as something already present, set is_new=false.
- Keep each memory as a short atomic sentence.
- No speculation; only facts stated by the user.
- If there is nothing memory-worthy, return should_write=false and an empty list.
"""

# ---------------------------------------------------------------------------
# Structured output models
# ---------------------------------------------------------------------------

class MemoryItem(BaseModel):
    text: str = Field(description="Atomic user memory")
    is_new: bool = Field(description="True if new, false if duplicate")

class MemoryDecision(BaseModel):
    should_write: bool
    memories: List[MemoryItem] = Field(default_factory=list)

# ---------------------------------------------------------------------------
# Helper: read existing memories from store
# ---------------------------------------------------------------------------

def _fetch_existing_memories(store: BaseStore, user_id: str) -> str:
    """Read all stored memories for a user and return them as a newline-joined string."""
    ns = ("user", user_id, "details")
    items = store.search(ns)
    if items:
        return "\n".join(it.value.get("data", "") for it in items)
    return "(empty)"

# ---------------------------------------------------------------------------
# Graph nodes
# ---------------------------------------------------------------------------

def create_memory_nodes(llm_instance=None):
    """Build remember_node and chat_node bound to the provided or default LLM."""
    def _resolve_llm():
        return llm_instance if llm_instance is not None else _get_default_llm()

    def _remember_node(state: "AgentState", config: RunnableConfig, *, store: BaseStore):
        """Extract memorable facts from the latest user request and persist them."""
        user_id = config["configurable"]["user_id"]
        existing = _fetch_existing_memories(store, user_id)
        last_text = state["user_request"]

        active_llm = _resolve_llm()
        extractor = active_llm.with_structured_output(MemoryDecision)
        decision: MemoryDecision = extractor.invoke(
            [
                SystemMessage(content=MEMORY_PROMPT.format(user_details_content=existing)),
                {"role": "user", "content": last_text},
            ]
        )

        if decision and decision.should_write:
            ns = ("user", user_id, "details")
            for mem in decision.memories:
                if mem.is_new and mem.text.strip():
                    store.put(ns, str(uuid.uuid4()), {"data": mem.text.strip()})

        return {}

    def _chat_node(state: "AgentState", config: RunnableConfig, *, store: BaseStore):
        """Fetch user memories and produce a personalized response."""
        user_id = config["configurable"]["user_id"]
        user_details = _fetch_existing_memories(store, user_id)

        system_msg = SystemMessage(
            content=SYSTEM_PROMPT_TEMPLATE.format(
                user_details_content=user_details or "(empty)"
            )
        )

        user_msg = HumanMessage(content=state["user_request"])
        active_llm = _resolve_llm()
        response = active_llm.invoke([system_msg] + state.get("messages", []) + [user_msg])
        return {"messages": [user_msg, response]}

    return _remember_node, _chat_node


remember_node, chat_node = create_memory_nodes()