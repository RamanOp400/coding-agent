import datetime


class UIState:
    def __init__(self):
        self.logs = []
        self.workflow_nodes = {
            "intent": "pending",
            "planner": "pending",
            "research": "pending",
            "coding": "pending",
            "execute": "pending",
            "verify": "pending",
            "final": "pending",
        }
        self.agent_done = False
        self.agent_response = None
        self.cycle_count = 0
        self.pending_interrupt = None

    def add_log(self, text, style="white"):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.logs.append((f"[{timestamp}] {text}\n", style))

    def reset_cycle(self, from_node="task_queue"):
        """Reset downstream workflow indicators when the graph loops to a prior node."""
        order = ["intent", "planner", "research", "coding", "execute", "verify", "final"]
        if from_node == "planner":
            start_idx = order.index("planner")
        elif from_node == "coding":
            start_idx = order.index("coding")
        else:
            start_idx = order.index("research")

        for node in order[start_idx:]:
            self.workflow_nodes[node] = "pending"

    def reset(self):
        """Reset state for a new prompt, just like starting fresh."""
        self.logs = []
        self.workflow_nodes = {
            "intent": "pending",
            "planner": "pending",
            "research": "pending",
            "coding": "pending",
            "execute": "pending",
            "verify": "pending",
            "final": "pending",
        }
        self.agent_done = False
        self.agent_response = None
        self.cycle_count = 0
        self.pending_interrupt = None
