import warnings
warnings.filterwarnings("ignore")
from dotenv import load_dotenv
import sys
import os
import threading
import time
import uuid
load_dotenv()

# Ensure we can import from the backend
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".agents_DONTOUCH"))

from langgraph.store.postgres import PostgresStore
from langgraph.checkpoint.postgres import PostgresSaver

# Import the backend early so if it wraps sys.stdout, it happens before rich captures it
# pyrefly: ignore [missing-import]
from graph import g, DB_URI

from rich.console import Console
from rich.live import Live

from dashboard import build_dashboard
from state import UIState
from header import header

console = Console()
ui_state = UIState()

def run_agent(user_input, live):
    """Run the LangGraph agent in a background thread, streaming updates to the UI."""
    try:
        # Generate a fresh thread_id for each prompt so the graph starts clean
        thread_config = {"configurable": {"thread_id": str(uuid.uuid4()), "user_id": "user-123"}}
        
        ui_state.add_log(f"Received: {user_input[:50]}...", style="dim")
        ui_state.add_log("Initializing agent graph...", style="yellow")
        live.update(build_dashboard(ui_state))
        
        inputs = {"user_request": user_input}
        
        with PostgresStore.from_conn_string(DB_URI) as store:
            store.setup()
            with PostgresSaver.from_conn_string(DB_URI) as checkpointer:
                checkpointer.setup()
                workflow = g.compile(checkpointer=checkpointer, store=store)
                
                for update in workflow.stream(inputs, config=thread_config, stream_mode="updates"):
                    for node_name, node_state in update.items():
                        if node_name == "__interrupt__":
                            ui_state.pending_interrupt = node_state
                            ui_state.add_log("Paused at human checkpoint for review.", style="bold yellow")
                            live.update(build_dashboard(ui_state))
                            continue

                        # Handle loop transitions cleanly in the workflow table
                        if node_name == "planner" and ui_state.workflow_nodes["planner"] == "completed":
                            ui_state.reset_cycle("planner")
                            ui_state.add_log("Re-planning workflow...", style="yellow")
                        elif node_name == "task_queue" and (
                            ui_state.workflow_nodes["coding"] == "completed"
                            or ui_state.workflow_nodes["research"] == "completed"
                        ):
                            ui_state.reset_cycle("task_queue")
                            ui_state.add_log("Dispatching next planned task...", style="yellow")
                        elif node_name == "coding" and ui_state.workflow_nodes["execute"] == "completed":
                            ui_state.reset_cycle("coding")
                            ui_state.add_log("Retrying coding step...", style="yellow")

                        ui_state.add_log(f"Completed node: {node_name}", style="bright_cyan")

                        # Capture agent responses only when exiting
                        if node_name == "chat":
                            messages = node_state.get("messages", [])
                            if messages:
                                ui_state.agent_response = messages[-1].content
                        elif node_name == "final":
                            status = str(node_state.get("status", "done")).lower()
                            iteration = node_state.get("iteration_count", 1)
                            ui_state.cycle_count = iteration
                            ui_state.add_log(
                                f"Cycle #{iteration} decision: {status}",
                                style="bold green" if status == "done" else "yellow",
                            )
                            if node_state.get("loop_limit_reached"):
                                ui_state.add_log("Loop cap reached; auto-finalized with summary.", style="yellow")
                            if status in ("done", "failed"):
                                ui_state.agent_response = (
                                    node_state.get("final_summary")
                                    or node_state.get("reflection", "")
                                )
                                ui_state.workflow_nodes["final"] = "completed"
                            else:
                                ui_state.workflow_nodes["final"] = "pending"
                            live.update(build_dashboard(ui_state))
                            continue

                        # Update workflow status based on nodes
                        if node_name in ui_state.workflow_nodes:
                            ui_state.workflow_nodes[node_name] = "completed"

                        # Mark next steps as in progress
                        if node_name == "intent":
                            ui_state.workflow_nodes["planner"] = "in_progress"
                        elif node_name == "planner":
                            ui_state.workflow_nodes["research"] = "in_progress"
                        elif node_name == "task_queue":
                            next_type = node_state.get("current_task", "coding")
                            if next_type == "done":
                                ui_state.workflow_nodes["final"] = "in_progress"
                            elif next_type == "research":
                                ui_state.workflow_nodes["research"] = "in_progress"
                            else:
                                ui_state.workflow_nodes["coding"] = "in_progress"
                        elif node_name == "research":
                            ui_state.workflow_nodes["coding"] = "in_progress"
                        elif node_name == "coding":
                            ui_state.workflow_nodes["execute"] = "in_progress"
                        elif node_name == "execute":
                            ui_state.workflow_nodes["verify"] = "in_progress"
                        elif node_name == "verify":
                            ui_state.workflow_nodes["final"] = "in_progress"

                        live.update(build_dashboard(ui_state))

        ui_state.add_log("Workflow finished!", style="bold green")
        live.update(build_dashboard(ui_state))

    except Exception as e:
        ui_state.add_log(f"Error: {str(e)}", style="bold red")
        live.update(build_dashboard(ui_state))
    finally:
        ui_state.agent_done = True

def main():
    console.print(header())
    console.print("[dim]Welcome to Raman AGENT. Type your request below.[/dim]")
    console.print("[dim](Press Enter on an empty line to submit your prompt)[/dim]")
    console.print("[dim]Type [bold]/exit[/bold] to quit.[/dim]\n")
    
    while True:
        # Prompt for input (normal terminal, no Live screen)
        try:
            lines = []
            while True:
                prompt_symbol = "[bold cyan]> [/bold cyan]" if not lines else "[bold cyan]... [/bold cyan]"
                line = console.input(prompt_symbol)
                
                # If the very first thing they type is exit
                if not lines and line.strip().lower() in ["/exit", "exit", "quit"]:
                    console.print("\n[bold cyan]Goodbye![/bold cyan]")
                    sys.exit(0)
                    
                if not line:
                    break
                lines.append(line)
                
            user_input = "\n".join(lines).strip()
            
        except (EOFError, KeyboardInterrupt):
            console.print("\n[bold cyan]Goodbye![/bold cyan]")
            break
        
        if not user_input:
            continue
        
        # Reset state for a fresh run
        ui_state.reset()
        ui_state.add_log("Starting session...", style="green")
        ui_state.workflow_nodes["intent"] = "in_progress"
        
        # Run the Live dashboard while the agent works in the background
        try:
            with Live(build_dashboard(ui_state), refresh_per_second=10, screen=True) as live:
                agent_thread = threading.Thread(target=run_agent, args=(user_input, live), daemon=True)
                agent_thread.start()
                
                # Wait for the agent to finish (with a 10-minute safety timeout)
                timeout = 600  # 10 minutes max
                elapsed = 0
                while not ui_state.agent_done and elapsed < timeout:
                    time.sleep(0.1)
                    elapsed += 0.1
                
                if elapsed >= timeout:
                    ui_state.add_log("Timeout: Agent exceeded 10 minutes. Stopping.", style="bold red")
                    live.update(build_dashboard(ui_state))
                
                # Keep the dashboard on screen for 3 seconds so the user can read the final logs
                time.sleep(3)
        except KeyboardInterrupt:
            console.print("\n[yellow]Agent interrupted.[/yellow]")
        
        # After Live exits, we are back to the normal terminal
        if ui_state.agent_response:
            console.print(f"\n[bold magenta]Agent:[/bold magenta] {ui_state.agent_response}\n")
        console.print("[green]Task complete.[/green] Ready for next prompt.\n")

if __name__ == "__main__":
    main()