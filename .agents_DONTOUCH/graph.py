from pydantic import BaseModel, Field
from typing import TypedDict, Literal, Annotated, Optional, Any
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import AnyMessage, add_messages
from langgraph.types import interrupt, Command
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.store.base import BaseStore
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import AIMessage
from memory import create_memory_nodes, _fetch_existing_memories, SYSTEM_PROMPT_TEMPLATE
from prompt import (
    intention_analyzer,
    planner_prompt,
    task_dispatcher_prompt,
    resercher_prompt,
    Coding_prompt,
    meriging_agent,
    safty_check_prompt,
    tool_executor_prompt,
    verifcation_prompt,
    review_prompt,
    error_analysis_prompt,
    reflection_prompt,
    final_prompt,
)
from dotenv import load_dotenv
import operator
import re
import sys
import os
import io

load_dotenv()

if hasattr(sys.stdout, "buffer") and (getattr(sys.stdout, "encoding", "") or "").lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DEFAULT_MAX_ITERATIONS = 6
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_REPLANS = 2
DEFAULT_MAX_TOOL_ROUNDS = 8

DB_URI = os.getenv(
    "DB_URI",
    "postgresql://postgres:postgres@localhost:5442/postgres?sslmode=disable",
)


def _get_default_llm():
    from agenti_main import llm
    return llm


def _get_default_tools():
    from tools import all_tools
    return all_tools


def format_prompt(template: str, **kwargs) -> str:
    result = template
    for k, v in kwargs.items():
        result = result.replace(f"{{{k}}}", str(v))
    return result


def unique_tasks_reducer(left: Optional[list[str]], right: Optional[list[str]]) -> list[str]:
    merged: list[str] = []
    for item in (left or []) + (right or []):
        if item and item not in merged:
            merged.append(item)
    return merged


def tool_messages_reducer(
    left: Optional[list[AnyMessage]],
    right: Optional[list[AnyMessage] | str],
) -> list[AnyMessage]:
    if right == "__RESET__":
        return []
    return add_messages(left or [], right or [])


def tool_results_reducer(
    left: Optional[list[dict]],
    right: Optional[list[dict] | str],
) -> list[dict]:
    if right == "__RESET__":
        return []
    return (left or []) + (right or [])


def extract_safety_flag(raw: Any) -> Literal["execute", "needs_human"]:
    if hasattr(raw, "safety_flags"):
        val = str(raw.safety_flags).strip().lower()
        return "needs_human" if val == "needs_human" else "execute"
    text = str(raw or "").strip().lower()
    if "needs_human" in text:
        return "needs_human"
    return "execute"


def extract_verification_status(raw: Any) -> Literal["success", "failure"]:
    if hasattr(raw, "verification"):
        val = str(raw.verification).strip().lower()
        return "success" if val == "success" else "failure"
    text = str(raw or "").strip().lower()
    match = re.search(r"verification_status\s*=\s*['\"]?(success|failure)", text)
    if match:
        return "success" if match.group(1) == "success" else "failure"
    if re.search(r"\bsuccess\b", text) and not re.search(r"\bfailure\b", text):
        return "success"
    if text == "success":
        return "success"
    return "failure"


def extract_final_status(
    raw: Any,
) -> Literal["next_task", "retry_task", "replan", "done", "failed"]:
    valid = ("next_task", "retry_task", "replan", "done", "failed")
    if hasattr(raw, "status"):
        val = str(raw.status).strip().lower()
        if val in valid:
            return val  # type: ignore[return-value]
    text = str(raw or "").strip().lower()
    match = re.search(
        r"(?:status\s*[:=]\s*['\"]?)(next_task|retry_task|replan|done|failed)\b",
        text,
    )
    if match:
        return match.group(1)  # type: ignore[return-value]
    last_match = None
    last_pos = -1
    for kw in valid:
        pos = text.rfind(kw)
        if pos > last_pos:
            last_pos = pos
            last_match = kw
    return (last_match if last_match else "done")  # type: ignore[return-value]


class AgentState(TypedDict, total=False):
    user_request: str
    request_type: Literal["chat", "task"]
    intent: str
    context: dict
    plan: str
    plan_steps: list[dict]
    task_queue: str
    current_task: Literal["research", "coding", "done"]
    research_results: Annotated[Optional[list], operator.add]
    code_changes: str
    merging_data: str
    safety_flags: Literal["needs_human", "execute"]
    tool_messages: Annotated[list[AnyMessage], tool_messages_reducer]
    tool_results: Annotated[list[dict], tool_results_reducer]
    messages: Annotated[list[AnyMessage], add_messages]
    verification: Literal["success", "failure"]
    error_analysis: str
    review: str
    reflection: str
    final_summary: str
    retry_local: Optional[bool]
    status: Literal[
        "planning",
        "running",
        "review",
        "next_task",
        "retry_task",
        "replan",
        "done",
        "failed",
    ]
    completed_tasks: Annotated[list[str], unique_tasks_reducer]
    iteration_count: int
    retry_count: int
    replan_count: int
    loop_limit_reached: bool


class RequestClassifier(BaseModel):
    """Classify whether a user request is conversational chat or a coding task."""
    request_type: Literal["chat", "task"] = Field(description="'chat' or 'task'")


class PlanStep(BaseModel):
    id: str = Field(description="Step identifier, e.g. step_1")
    task_type: Literal["research", "coding"] = Field(
        description="Agent responsible: 'research' or 'coding'"
    )
    description: str = Field(description="Atomic, actionable task description")


class PlanOutput(BaseModel):
    summary: str = Field(default="", description="Brief overview of the execution plan")
    steps: list[PlanStep] = Field(
        default_factory=list,
        description="Ordered list of atomic execution steps",
    )


class TaskQueue(BaseModel):
    task_type: Literal["research", "coding"]
    description: str = Field(..., description="Write the task which you want to perform")


class SafetyDecision(BaseModel):
    safety_flags: Literal["execute", "needs_human"] = Field(
        description="'execute' if safe, 'needs_human' if risky or destructive"
    )
    reason: str = Field(default="", description="Brief explanation")


class VerificationDecision(BaseModel):
    verification: Literal["success", "failure"] = Field(
        description="'success' if the task succeeded, 'failure' otherwise"
    )
    reason: str = Field(default="", description="Evidence-based explanation")


class FinalDecision(BaseModel):
    status: Literal["next_task", "retry_task", "replan", "done", "failed"] = Field(
        description="Next workflow status"
    )
    summary: str = Field(
        default="",
        description="Concise summary of what was completed or why workflow stopped",
    )


CLASSIFY_PROMPT = """You are a request classifier. Classify the user's request as EXACTLY one of:

- "task": The user wants you to DO something — create files, write code, build a project, 
  run commands, install packages, modify code, fix bugs, scaffold a project, make a folder, 
  generate an app, or any action requiring tools or code generation.
  Examples: "create a file called hello.py", "build me a snake game", "make a folder", 
  "write a function that sorts a list", "fix this bug", "install numpy"

- "chat": The user is having a conversation — greetings, asking questions, requesting 
  explanations, asking for opinions, or anything that only needs a text response.
  Examples: "hi how are you", "what is a decorator in python?", "explain recursion", 
  "what's my name?", "tell me a joke"

When in doubt, choose "task" — it's better to over-prepare than to miss a coding request.

User request: {user_request}"""


def build_graph(
    llm_instance=None,
    custom_tools=None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    max_replans: int = DEFAULT_MAX_REPLANS,
    max_tool_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
):
    """Build the LangGraph workflow with structured outputs and bounded loop caps."""

    def _llm():
        return llm_instance if llm_instance is not None else _get_default_llm()

    active_tools = custom_tools if custom_tools is not None else _get_default_tools()
    remember_fn, chat_fn = create_memory_nodes(llm_instance=llm_instance)

    def _invoke_structured(schema_cls, prompt_input):
        model = _llm()
        try:
            structured = model.with_structured_output(schema_cls)
            res = structured.invoke(prompt_input)
            if res is not None:
                return res, None
        except Exception:
            pass
        raw = model.invoke(prompt_input)
        return None, getattr(raw, "content", raw)

    def classify_request(state: AgentState):
        parsed, raw = _invoke_structured(
            RequestClassifier,
            CLASSIFY_PROMPT.format(user_request=state["user_request"]),
        )
        if parsed is not None:
            req_type = parsed.request_type
        else:
            text = str(raw or "").strip().lower()
            req_type = "chat" if text == "chat" else "task"
        return {"request_type": req_type}

    def intent_analyzer(state: AgentState):
        response = _llm().invoke(
            format_prompt(intention_analyzer, user_request=state["user_request"])
        )
        return {"intent": getattr(response, "content", str(response))}

    def context_builder(state: AgentState, config: RunnableConfig, *, store: BaseStore):
        user_id = config["configurable"]["user_id"]
        user_details = _fetch_existing_memories(store, user_id)
        system_msg = SYSTEM_PROMPT_TEMPLATE.format(
            user_details_content=user_details or "(empty)"
        )
        return {"context": {"user_memories": user_details, "system_prompt": system_msg}}

    def planner(state: AgentState):
        prompt_text = format_prompt(
            planner_prompt,
            intent=state.get("intent", ""),
            context=state.get("user_request", ""),
        )
        parsed, raw = _invoke_structured(PlanOutput, prompt_text)
        if parsed is not None and parsed.steps:
            steps = [s.model_dump() for s in parsed.steps]
            plan_lines = [
                f"{i + 1}. [{s['task_type']}] {s['description']}"
                for i, s in enumerate(steps)
            ]
            plan_text = (
                f"{parsed.summary}\n" + "\n".join(plan_lines)
                if parsed.summary
                else "\n".join(plan_lines)
            )
            return {"plan": plan_text, "plan_steps": steps}

        plan_text = str(raw or "")
        fallback_step = {
            "id": "step_1",
            "task_type": "coding",
            "description": state.get("user_request", "Complete user coding request"),
        }
        return {"plan": plan_text, "plan_steps": [fallback_step]}

    def task_dispatcher(state: AgentState):
        plan_steps = state.get("plan_steps") or []
        completed_set = set(state.get("completed_tasks") or [])
        remaining = [
            step for step in plan_steps if step.get("description") not in completed_set
        ]

        if plan_steps:
            if not remaining:
                return {"task_queue": "", "current_task": "done", "code_changes": ""}
            next_step = remaining[0]
            task_type = (
                "research"
                if next_step.get("task_type") == "research"
                else "coding"
            )
            return {
                "task_queue": next_step.get("description", ""),
                "current_task": task_type,
                "code_changes": "",
            }

        completed_str = (
            "\n".join(state.get("completed_tasks") or [])
            if state.get("completed_tasks")
            else "None"
        )
        prompt_text = format_prompt(
            task_dispatcher_prompt,
            User_paln=state.get("plan", ""),
            user_intend=state.get("intent", ""),
            user_input=state.get("user_request", ""),
            reflection=state.get("reflection", "None"),
            task_queue=state.get("task_queue", "None"),
            completed_tasks=completed_str,
        )
        parsed, raw = _invoke_structured(TaskQueue, prompt_text)
        if parsed is not None:
            return {
                "task_queue": parsed.description,
                "current_task": parsed.task_type,
                "code_changes": "",
            }
        return {
            "task_queue": str(raw or state.get("user_request", "")),
            "current_task": "coding",
            "code_changes": "",
        }

    def research(state: AgentState):
        response = _llm().invoke(
            format_prompt(
                resercher_prompt,
                intent=state.get("intent", ""),
                plan=state.get("plan", ""),
                task=state.get("task_queue", ""),
            )
        )
        return {"research_results": [getattr(response, "content", str(response))]}

    def coding(state: AgentState):
        response = _llm().invoke(
            format_prompt(
                Coding_prompt,
                intent=state.get("intent", ""),
                plan=state.get("plan", ""),
                task=state.get("task_queue", ""),
                research=state.get("research_results", ""),
            )
        )
        return {"code_changes": getattr(response, "content", str(response))}

    def mergin_content(state: AgentState):
        context: dict[str, Any] = {}
        if state.get("research_results"):
            context["research_results"] = state["research_results"]
        if state.get("code_changes"):
            context["code_changes"] = state["code_changes"]

        response = _llm().invoke(format_prompt(meriging_agent, context=context))
        return {
            "merging_data": getattr(response, "content", str(response)),
            "tool_messages": "__RESET__",
            "tool_results": "__RESET__",
        }

    def safety_check(state: AgentState):
        prompt_text = format_prompt(
            safty_check_prompt, context=state.get("merging_data", "")
        )
        parsed, raw = _invoke_structured(SafetyDecision, prompt_text)
        flag = extract_safety_flag(parsed if parsed is not None else raw)
        return {"safety_flags": flag}

    def human_checkpoint(state: AgentState):
        human_response = interrupt(
            {
                "question": "Please review the proposed changes before execution.",
                "merged_context": state.get("merging_data", ""),
                "safety_flags": state.get("safety_flags", ""),
            }
        )
        if human_response == "approve":
            return Command(goto="execute")
        return Command(goto="planner")

    def tool_executor(state: AgentState):
        msgs = state.get("tool_messages") or []
        tool_call_turns = sum(1 for m in msgs if getattr(m, "tool_calls", None))
        if tool_call_turns >= max_tool_rounds:
            stop_msg = AIMessage(
                content=(
                    f"Stopped tool execution after reaching the max tool round limit "
                    f"({max_tool_rounds}). Proceeding to verification."
                )
            )
            return {
                "tool_messages": [stop_msg],
                "tool_results": [{"output": stop_msg.content}],
            }

        sys_msg = format_prompt(
            tool_executor_prompt, context=state.get("merging_data", "")
        )
        messages_to_invoke = [("user", sys_msg)] + list(msgs)
        llm_with_tools = _llm().bind_tools(active_tools)
        response = llm_with_tools.invoke(messages_to_invoke)

        content = getattr(response, "content", "")
        tool_calls = getattr(response, "tool_calls", None)
        history_str = content if content else str(tool_calls)

        return {
            "tool_messages": [response],
            "tool_results": [{"output": history_str}],
        }

    def verification(state: AgentState):
        prompt_text = format_prompt(
            verifcation_prompt,
            task=state.get("task_queue", ""),
            tool_results=state.get("tool_results", ""),
        )
        parsed, raw = _invoke_structured(VerificationDecision, prompt_text)
        status = extract_verification_status(parsed if parsed is not None else raw)
        return {"verification": status}

    def error_analyzer(state: AgentState):
        response = _llm().invoke(
            format_prompt(
                error_analysis_prompt,
                task=state.get("task_queue", ""),
                tool_results=state.get("tool_results", ""),
                verification=state.get("verification", ""),
            )
        )
        return {"error_analysis": getattr(response, "content", str(response))}

    def review(state: AgentState):
        response = _llm().invoke(
            format_prompt(
                review_prompt,
                task=state.get("task_queue", ""),
                code=state.get("merging_data", ""),
                verification=state.get("verification", ""),
            )
        )
        return {"review": getattr(response, "content", str(response))}

    def reflection(state: AgentState):
        feedback = (
            state.get("error_analysis")
            if state.get("verification") == "failure"
            else state.get("review")
        )
        response = _llm().invoke(
            format_prompt(
                reflection_prompt,
                task=state.get("task_queue", ""),
                plan=state.get("plan", ""),
                feedback=feedback or "",
            )
        )
        return {"reflection": getattr(response, "content", str(response))}

    def final_response(state: AgentState):
        next_iteration = state.get("iteration_count", 0) + 1
        retry_count = state.get("retry_count", 0)
        replan_count = state.get("replan_count", 0)
        verification_status = state.get("verification", "success")
        current_task_desc = state.get("task_queue", "")
        current_task_type = state.get("current_task", "")

        newly_completed: list[str] = []
        if (
            current_task_desc
            and current_task_type != "done"
            and verification_status == "success"
        ):
            newly_completed = [current_task_desc]

        existing_completed = state.get("completed_tasks") or []
        all_completed = list(dict.fromkeys(existing_completed + newly_completed))
        plan_steps = state.get("plan_steps") or []
        remaining_steps = [
            s for s in plan_steps if s.get("description") not in set(all_completed)
        ]

        completed_str = "\n".join(all_completed) if all_completed else "None"
        remaining_str = (
            "\n".join(s.get("description", "") for s in remaining_steps)
            if remaining_steps
            else "None"
        )

        # Fast-path exit when dispatcher saw no remaining planned steps
        if current_task_type == "done":
            summary = (
                state.get("final_summary")
                or state.get("reflection")
                or f"Completed all {len(all_completed)} planned step(s)."
            )
            return {
                "status": "done",
                "completed_tasks": newly_completed,
                "iteration_count": next_iteration,
                "retry_count": 0,
                "replan_count": replan_count,
                "loop_limit_reached": False,
                "final_summary": summary,
                "reflection": summary,
            }

        full_context = (
            f"Original Plan:\n{state.get('plan', '')}\n\n"
            f"Completed Tasks:\n{completed_str}\n\n"
            f"Remaining Planned Tasks:\n{remaining_str}\n\n"
            f"Task Just Executed:\n{current_task_desc}\n"
            f"Verification Status: {verification_status}\n"
            f"Cycle: {next_iteration}/{max_iterations}, Retries: {retry_count}/{max_retries}, Replans: {replan_count}/{max_replans}\n\n"
            f"Reflection:\n{state.get('reflection', '')}"
        )

        parsed, raw = _invoke_structured(
            FinalDecision, format_prompt(final_prompt, context=full_context)
        )
        extracted = extract_final_status(parsed if parsed is not None else raw)
        summary = (
            parsed.summary.strip()
            if parsed is not None and parsed.summary
            else (state.get("reflection") or str(raw or "Task workflow finished."))
        )

        # Enforce completion when all planned steps succeeded
        if plan_steps and len(remaining_steps) == 0 and verification_status == "success":
            extracted = "done"
        elif extracted == "next_task" and plan_steps and len(remaining_steps) == 0:
            extracted = "done"

        # Enforce hard loop caps with auto-finalization summary
        loop_limit_reached = False
        limit_reasons: list[str] = []
        if extracted in ("next_task", "retry_task", "replan"):
            if next_iteration >= max_iterations:
                limit_reasons.append(f"max cycle limit ({max_iterations})")
            if extracted == "retry_task" and retry_count >= max_retries:
                limit_reasons.append(f"max retry limit ({max_retries})")
            if extracted == "replan" and replan_count >= max_replans:
                limit_reasons.append(f"max replan limit ({max_replans})")

        if limit_reasons:
            loop_limit_reached = True
            extracted = "done"
            reason_str = ", ".join(limit_reasons)
            summary = (
                f"{summary}\n\n[Auto-finalized: reached {reason_str}. "
                f"Completed tasks: {completed_str}. Remaining: {remaining_str}.]"
            ).strip()

        next_retry = (retry_count + 1) if extracted == "retry_task" else 0
        next_replan = (replan_count + 1) if extracted == "replan" else replan_count

        return {
            "status": extracted,
            "completed_tasks": newly_completed,
            "iteration_count": next_iteration,
            "retry_count": next_retry,
            "replan_count": next_replan,
            "loop_limit_reached": loop_limit_reached,
            "final_summary": summary,
            "reflection": summary,
        }

    def route_classify(state: AgentState):
        return "chat" if state.get("request_type") == "chat" else "task"

    def route_task(state: AgentState):
        current = state.get("current_task", "coding")
        if current == "done":
            return "done"
        return "research" if current == "research" else "coding"

    def route_safety(state: AgentState):
        return "human" if state.get("safety_flags") == "needs_human" else "execute"

    def route_tools(state: AgentState):
        msgs = state.get("tool_messages") or []
        tool_call_turns = sum(1 for m in msgs if getattr(m, "tool_calls", None))
        if tool_call_turns > max_tool_rounds:
            return "__end__"
        return tools_condition(state, messages_key="tool_messages")

    def route_verification(state: AgentState):
        return "review" if state.get("verification") == "success" else "error_analyzer"

    def route_reflection(state: AgentState):
        status = str(state.get("status", "")).strip().lower()
        if status == "retry_task":
            return "coding"
        if status == "replan":
            return "planner"
        if status == "next_task":
            return "task_queue"
        return "done"

    graph = StateGraph(AgentState)

    graph.add_node("intent", intent_analyzer)
    graph.add_node("context", context_builder)
    graph.add_node("planner", planner)
    graph.add_node("task_queue", task_dispatcher)
    graph.add_node("research", research)
    graph.add_node("coding", coding)
    graph.add_node("merge", mergin_content)
    graph.add_node("safety", safety_check)
    graph.add_node("human", human_checkpoint)
    graph.add_node("execute", tool_executor)
    tool_node = ToolNode(active_tools, messages_key="tool_messages")
    graph.add_node("tool_node", tool_node)
    graph.add_node("verify", verification)
    graph.add_node("error_analyzer", error_analyzer)
    graph.add_node("review", review)
    graph.add_node("reflect", reflection)
    graph.add_node("final", final_response)

    graph.add_node("remember", remember_fn)
    graph.add_node("classify", classify_request)
    graph.add_node("chat", chat_fn)

    graph.add_edge(START, "remember")
    graph.add_edge("remember", "classify")
    graph.add_conditional_edges(
        "classify", route_classify, {"chat": "chat", "task": "intent"}
    )
    graph.add_edge("chat", END)

    graph.add_edge("intent", "context")
    graph.add_edge("context", "planner")
    graph.add_edge("planner", "task_queue")

    graph.add_conditional_edges(
        "task_queue",
        route_task,
        {"research": "research", "coding": "coding", "done": "final"},
    )
    graph.add_edge("research", "merge")
    graph.add_edge("coding", "merge")
    graph.add_edge("merge", "safety")

    graph.add_conditional_edges(
        "safety", route_safety, {"human": "human", "execute": "execute"}
    )

    graph.add_conditional_edges(
        "execute", route_tools, {"tools": "tool_node", "__end__": "verify"}
    )
    graph.add_edge("tool_node", "execute")

    graph.add_conditional_edges(
        "verify",
        route_verification,
        {"review": "review", "error_analyzer": "error_analyzer"},
    )
    graph.add_edge("error_analyzer", "reflect")
    graph.add_edge("review", "reflect")

    graph.add_edge("reflect", "final")
    graph.add_conditional_edges(
        "final",
        route_reflection,
        {
            "coding": "coding",
            "planner": "planner",
            "task_queue": "task_queue",
            "done": END,
        },
    )

    return graph


g = build_graph()


def main():
    """Run the agent workflow with persistent Postgres connections."""
    from langgraph.store.postgres import PostgresStore
    from langgraph.checkpoint.postgres import PostgresSaver

    with PostgresStore.from_conn_string(DB_URI) as store:
        store.setup()
        with PostgresSaver.from_conn_string(DB_URI) as checkpointer:
            checkpointer.setup()

            workflow = g.compile(checkpointer=checkpointer, store=store)

            config = {
                "configurable": {
                    "thread_id": "user-123",
                    "user_id": "user-123",
                }
            }

            inputs = {
                "user_request": (
                    "make a folder named 'quadratic_project' and inside of that folder "
                    "make a file named 'solver.py', and inside of that file write python "
                    "code to solve a quadratic equation. Make sure to use tools to create "
                    "the folder and file. and also make it UI in html and css and in java "
                    "script so i can use it in my local host make sure u use seperated "
                    "file and folder so i can undersatnd code easily"
                )
            }

            for output in workflow.stream(inputs, config=config, stream_mode="values"):
                print(output)


if __name__ == "__main__":
    main()