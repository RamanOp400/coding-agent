"""Offline mock-LLM verification suite for the Raman AGENT LangGraph workflow.

Run locally with:
    python tests/test_loop_offline.py
No NVIDIA_API_KEY or PostgreSQL server is required.
"""

from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTS_DIR = os.path.join(ROOT_DIR, ".agents_DONTOUCH")
if AGENTS_DIR not in sys.path:
    sys.path.insert(0, AGENTS_DIR)

try:
    import langgraph  # noqa: F401
    from langgraph.store.memory import InMemoryStore
    from langgraph.checkpoint.memory import MemorySaver
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool
    HAS_LANGGRAPH = True
except ImportError:
    HAS_LANGGRAPH = False


class _FakeStructuredRunner:
    def __init__(self, llm, schema_cls):
        self.llm = llm
        self.schema_cls = schema_cls

    def invoke(self, prompt_input):
        return self.llm.handle_structured(self.schema_cls, prompt_input)


class _FakeBoundToolRunner:
    def __init__(self, llm):
        self.llm = llm

    def invoke(self, messages_input):
        return self.llm.handle_tools(messages_input)


class FakeAgentLLM:
    """Deterministic offline LLM supporting invoke, with_structured_output, and bind_tools."""

    def __init__(
        self,
        request_type="task",
        plan_steps=None,
        verify_sequence=None,
        final_sequence=None,
        safety_flag="execute",
    ):
        self.request_type = request_type
        self.plan_steps = plan_steps or [
            {"id": "step_1", "task_type": "coding", "description": "Write solver.py"}
        ]
        self.verify_sequence = list(verify_sequence or ["success"])
        self.final_sequence = list(final_sequence or ["done"])
        self.safety_flag = safety_flag
        self.calls = {
            "coding": 0,
            "research": 0,
            "tool_executor": 0,
            "verify": 0,
            "final": 0,
        }

    def with_structured_output(self, schema_cls):
        return _FakeStructuredRunner(self, schema_cls)

    def bind_tools(self, tools):
        return _FakeBoundToolRunner(self)

    def invoke(self, prompt_input):
        text = str(prompt_input)
        if "Intent Analyzer" in text:
            return SimpleNamespace(content='{"intent": "build_code", "objective": "complete task"}')
        if "Research Agent" in text:
            self.calls["research"] += 1
            return SimpleNamespace(content="Research notes gathered.")
        if "Coding Agent" in text:
            self.calls["coding"] += 1
            return SimpleNamespace(content="def solve(): return 42")
        if "Merge Result" in text:
            return SimpleNamespace(content="Merged code and context.")
        if "Review Agent" in text:
            return SimpleNamespace(content="Review approved.")
        if "Error Analyzer" in text:
            return SimpleNamespace(content="Root cause: simulated failure.")
        if "Reflection" in text:
            return SimpleNamespace(content="Reflection complete.")
        return SimpleNamespace(content="Hello! I am Raman AGENT running offline.")

    def handle_structured(self, schema_cls, prompt_input):
        name = schema_cls.__name__
        if name == "MemoryDecision":
            return schema_cls(should_write=False, memories=[])
        if name == "RequestClassifier":
            return schema_cls(request_type=self.request_type)
        if name == "PlanOutput":
            return schema_cls(summary="Offline test plan", steps=self.plan_steps)
        if name == "SafetyDecision":
            return schema_cls(safety_flags=self.safety_flag, reason="Offline test")
        if name == "VerificationDecision":
            self.calls["verify"] += 1
            status = (
                self.verify_sequence.pop(0)
                if len(self.verify_sequence) > 1
                else self.verify_sequence[0]
            )
            return schema_cls(verification=status, reason=f"Simulated {status}")
        if name == "FinalDecision":
            self.calls["final"] += 1
            status = (
                self.final_sequence.pop(0)
                if len(self.final_sequence) > 1
                else self.final_sequence[0]
            )
            return schema_cls(status=status, summary=f"Final summary ({status}).")
        return None

    def handle_tools(self, messages_input):
        self.calls["tool_executor"] += 1
        # First turn in a cycle calls dummy_write_file; second turn finishes tool loop
        has_tool_message = any(
            getattr(m, "type", None) == "tool" for m in messages_input
        )
        if not has_tool_message:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "dummy_write_file",
                        "args": {"filename": "solver.py"},
                        "id": f"call_{self.calls['tool_executor']}",
                        "type": "tool_call",
                    }
                ],
            )
        return AIMessage(content="Tool execution completed.")


class TestLoopHelpersOffline(unittest.TestCase):
    """Pure Python tests that do not require LangGraph or pytest to run."""

    def test_ui_state_cycle_reset_clears_downstream_nodes(self):
        ui_dir = os.path.join(ROOT_DIR, "UI")
        if ui_dir not in sys.path:
            sys.path.insert(0, ui_dir)
        from state import UIState

        st = UIState()
        for k in st.workflow_nodes:
            st.workflow_nodes[k] = "completed"

        st.reset_cycle("coding")
        self.assertEqual(st.workflow_nodes["intent"], "completed")
        self.assertEqual(st.workflow_nodes["planner"], "completed")
        self.assertEqual(st.workflow_nodes["research"], "completed")
        self.assertEqual(st.workflow_nodes["coding"], "pending")
        self.assertEqual(st.workflow_nodes["execute"], "pending")
        self.assertEqual(st.workflow_nodes["verify"], "pending")
        self.assertEqual(st.workflow_nodes["final"], "pending")

    def test_prompts_align_with_structured_outputs(self):
        import prompt as p

        self.assertNotIn('verification_status = "success"', p.verifcation_prompt)
        self.assertNotIn('safety_flags = "execute"', p.safty_check_prompt)
        self.assertNotIn("status: Literal[", p.final_prompt)
        self.assertIn("{context}", p.final_prompt)
        self.assertIn("{tool_results}", p.verifcation_prompt)


@unittest.skipUnless(HAS_LANGGRAPH, "LangGraph runtime dependencies not installed in this container")
class TestGraphLoopTerminationOffline(unittest.TestCase):
    def _compile(self, fake_llm, **kwargs):
        from graph import build_graph

        @tool
        def dummy_write_file(filename: str) -> str:
            """Mock file write tool for offline tests."""
            return f"Wrote {filename}"

        graph = build_graph(llm_instance=fake_llm, custom_tools=[dummy_write_file], **kwargs)
        store = InMemoryStore()
        checkpointer = MemorySaver()
        return graph.compile(checkpointer=checkpointer, store=store)

    def test_single_coding_task_stops_after_one_cycle(self):
        fake_llm = FakeAgentLLM(
            request_type="task",
            plan_steps=[{"id": "step_1", "task_type": "coding", "description": "Create solver.py"}],
            verify_sequence=["success"],
            final_sequence=["next_task"],  # Even if LLM says next_task, all steps are done -> must exit!
        )
        app = self._compile(fake_llm)
        result = app.invoke(
            {"user_request": "Create solver.py"},
            config={"configurable": {"thread_id": "t-1", "user_id": "u-1"}},
        )
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["iteration_count"], 1)
        self.assertEqual(fake_llm.calls["coding"], 1)
        self.assertEqual(result["completed_tasks"], ["Create solver.py"])

    def test_multi_step_plan_advances_and_terminates(self):
        fake_llm = FakeAgentLLM(
            request_type="task",
            plan_steps=[
                {"id": "step_1", "task_type": "research", "description": "Research quadratic formula"},
                {"id": "step_2", "task_type": "coding", "description": "Implement solver.py"},
            ],
            verify_sequence=["success", "success"],
            final_sequence=["next_task", "next_task"],
        )
        app = self._compile(fake_llm)
        result = app.invoke(
            {"user_request": "Research and implement quadratic solver"},
            config={"configurable": {"thread_id": "t-2", "user_id": "u-1"}},
        )
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["iteration_count"], 2)
        self.assertEqual(fake_llm.calls["research"], 1)
        self.assertEqual(fake_llm.calls["coding"], 1)
        self.assertEqual(
            result["completed_tasks"],
            ["Research quadratic formula", "Implement solver.py"],
        )

    def test_retry_loop_hits_cap_and_auto_finalizes(self):
        fake_llm = FakeAgentLLM(
            request_type="task",
            plan_steps=[{"id": "step_1", "task_type": "coding", "description": "Fix stubborn bug"}],
            verify_sequence=["failure"],
            final_sequence=["retry_task"],
        )
        app = self._compile(fake_llm, max_iterations=5, max_retries=2)
        result = app.invoke(
            {"user_request": "Fix stubborn bug"},
            config={"configurable": {"thread_id": "t-3", "user_id": "u-1"}},
        )
        self.assertEqual(result["status"], "done")
        self.assertTrue(result["loop_limit_reached"])
        self.assertLessEqual(result["iteration_count"], 5)
        self.assertIn("Auto-finalized", result["final_summary"])

    def test_chat_routing_exits_without_coding_pipeline(self):
        fake_llm = FakeAgentLLM(request_type="chat")
        app = self._compile(fake_llm)
        result = app.invoke(
            {"user_request": "Hi, how are you?"},
            config={"configurable": {"thread_id": "t-4", "user_id": "u-1"}},
        )
        self.assertEqual(result["request_type"], "chat")
        self.assertEqual(fake_llm.calls["coding"], 0)
        self.assertEqual(fake_llm.calls["verify"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
