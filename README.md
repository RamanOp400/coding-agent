<div align="center">

# 🌌 Raman AGENT

[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Agentic-purple.svg)](https://python.langchain.com/docs/langgraph)
[![Rich](https://img.shields.io/badge/UI-Rich-brightgreen.svg)](https://rich.readthedocs.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**Your fully autonomous, self-reflecting, cyberpunk AI Pair Programmer.**

[Features](#-features) • [Architecture](#-architecture) • [Getting Started](#-getting-started) • [Usage](#-usage) • [Troubleshooting](#-troubleshooting)

---

</div>

Have you ever wanted an AI engineer that doesn't just write code, but **plans, researches, executes, and verifies** its own work—all while giving you a front-row seat to the action? 

Welcome to **Raman AGENT**. 

Powered by the blistering speed of NVIDIA's AI Endpoints (`gpt-oss-120b`) and orchestrated by a complex **LangGraph** state machine, Raman AGENT handles your toughest coding challenges autonomously. To top it off, you can watch it "think" via a jaw-dropping, custom-built terminal dashboard.

---

## ✨ Features

- 🧠 **Deep Agentic Workflow**: It doesn't just guess. It analyzes intent, builds context, dispatches tasks, researches, codes, and critically reflects on its own errors.
- 🛡️ **Human-in-the-Loop Safety**: Built-in safety checkpoints pause execution for human review before running potentially dangerous commands.
- 🎨 **State-of-the-Art Terminal UI**: Say goodbye to wall-of-text logs. Watch a gorgeous, split-pane `rich` dashboard update live as the graph navigates its nodes.
- ⚡ **Local & Modular**: Strictly separated frontend (`UI/`) and backend (`.agents_DONTOUCH/`) so you can tweak the interface without blowing up the agent logic.
- 💾 **Persistent Memory**: Backed by a local PostgreSQL database, Raman remembers previous interactions and project context across sessions.

---

## 🏗️ Architecture

How does Raman AGENT think? Below is the actual LangGraph orchestration that drives the brain of the operation.

```mermaid
graph TD
    classDef default fill:#1e1e1e,stroke:#00d2ff,stroke-width:2px,color:#fff;
    classDef safe fill:#1e1e1e,stroke:#ff0055,stroke-width:2px,color:#fff;
    classDef verify fill:#1e1e1e,stroke:#00ff88,stroke-width:2px,color:#fff;

    Start((Start)) --> Remember[Remember]
    Remember --> Classify{Chat or Task?}
    
    Classify -->|Chat| Chat[Chat Node]
    Chat --> End((Done))
    
    Classify -->|Task| Intent[Intent Analysis]
    Intent --> Context[Context Building]
    Context --> Planner[Planner]
    Planner --> Dispatch[Task Dispatcher]
    
    Dispatch -->|Research| Res[Research]
    Dispatch -->|Coding| Code[Coding]
    
    Res --> Merge[Merge Results]
    Code --> Merge
    
    Merge --> Safety{Safety Check}
    Safety -->|Needs Human| Human[Human Checkpoint]:::safe
    Safety -->|Execute| Exec[Tool Executor]
    
    Human -->|Approve| Exec
    Human -->|Reject| Planner
    
    Exec --> Verify{Verify}:::verify
    Verify -->|Failure| Err[Error Analyzer]
    Verify -->|Success| Rev[Review]
    
    Err --> Reflect[Reflection]
    Rev --> Reflect
    
    Reflect --> Route{Route Next}
    Route -->|Retry| Code
    Route -->|Replan| Planner
    Route -->|Next| Dispatch
    Route -->|Done| End
```

---

## 🚀 Getting Started

### Prerequisites
- **Python 3.9+**
- **Docker & Docker Compose** (for the PostgreSQL memory backend)
- **NVIDIA API Key** (or your preferred LLM provider)

### 1. Installation

Clone the repo and install the dependencies. A complete `requirements.txt` is provided for convenience:
```bash
git clone https://github.com/yourusername/raman-agent.git
cd raman-agent
pip install -r requirements.txt
```

### 2. Configuration

Set up your API key inside `.agents_DONTOUCH/memory.py` or `.env`:
```env
NVIDIA_API_KEY="your-nvcf-api-key-here"
```

### 3. Start the Database

Raman AGENT uses PostgreSQL for memory and state checkpointing. Start the container using Docker Compose:
```bash
docker-compose up -d
```
*Note: Make sure port `5442` is available on your machine.*

---

## 💻 Usage

Ready to pair program? Fire up the UI:

```bash
python UI/main.py
```

1. **The Dashboard**: You'll be greeted by the `pyfiglet` ansi-shadow banner. 
2. **The Prompt**: Type your request. (e.g., *"Build a snake game in Python using pygame."*)
   *Note: To submit multi-line prompts, just paste them in and press **Enter** on an empty line.*
3. **The Show**: Sit back and watch the left-hand **Workflow Table** light up green as tasks complete, while the right-hand **Live Logs** stream the agent's internal thoughts directly to your terminal. 

To gracefully exit the UI, simply type `/exit` or hit `Ctrl+C`.

---

## 🛠️ Troubleshooting

- **Agent looping endlessly?** 
  Make sure you are running the latest version! We recently patched the `final_response` node so that it tracks historically completed tasks properly before exiting.
- **Database Connection Error?**
  Ensure your Docker daemon is running and the `coding_assistant_db` container is up. You can check this by running `docker ps`.

---
<div align="center">
<i>"Code like a machine, design like an artist."</i><br>
Built with ❤️ and 🤖
</div>
