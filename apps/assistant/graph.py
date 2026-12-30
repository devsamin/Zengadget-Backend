"""
The agent, as a LangGraph graph:

    retrieve ──> agent ──> END
                 ^   │ (wants to look something up)
                 └── tools

`retrieve` finds matching store knowledge first (RAG), so most questions need one model call.
`agent` answers, or asks for a tool; `tools` runs it and hands the result back.

This module loads LangChain and the Google client (about 100 MB per process), so it is imported
only when somebody uses the chat.
"""

import logging
from functools import lru_cache
from typing import Annotated, TypedDict

from django.conf import settings
from django.db import connections
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from . import knowledge
from .prompt import system_prompt
from .tools import available_tools

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 3


class State(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    knowledge: str
    rounds: int


def chat_model(tools: list):
    """The main model, and a second one that takes over when it is overloaded or too slow."""

    def build(name: str):
        model = ChatGoogleGenerativeAI(
            model=name,
            google_api_key=settings.GEMINI_API_KEY,
            thinking_level="low",
            max_output_tokens=1024,
            timeout=settings.ASSISTANT_MODEL_TIMEOUT,
            max_retries=1,
        )
        return model.bind_tools(tools) if tools else model

    return build(settings.GEMINI_CHAT_MODEL).with_fallbacks([build(settings.GEMINI_FALLBACK_MODEL)])


def retrieve(state: State) -> dict:
    questions = [m.text for m in state["messages"] if isinstance(m, HumanMessage)]
    # A short follow-up ("and in black?") only makes sense together with the question before it.
    question = "\n".join(questions[-2:]) if len(questions[-1]) < 40 else questions[-1]
    try:
        passages = knowledge.search(question)
    except Exception:
        # The tools and store facts still work without it.
        logger.warning("Assistant: knowledge search failed", exc_info=True)
        passages = []
    finally:
        connections.close_all()  # LangGraph runs nodes in its own threads; see run_tools
    text = "\n\n".join(f"[{p.title}] (page: {p.url})\n{p.text}" for p in passages)
    return {"knowledge": text, "rounds": 0}


def agent(state: State, config: RunnableConfig) -> dict:
    signed_in = config["configurable"].get("user_id") is not None
    question = next(m.text for m in reversed(state["messages"]) if isinstance(m, HumanMessage))
    try:
        system = SystemMessage(system_prompt(state["knowledge"], message=question, signed_in=signed_in))
    finally:
        connections.close_all()
    # After the last round the model gets no tools, so it has to answer with what it has.
    tools = available_tools() if state["rounds"] < MAX_TOOL_ROUNDS else []
    return {"messages": [chat_model(tools).invoke([system, *state["messages"]], config)]}


def run_tools(state: State, config: RunnableConfig) -> dict:
    """Like LangGraph's ToolNode, but one after another in this thread, whose database
    connection is closed at the end: Django never cleans up connections of foreign threads."""
    notify = get_stream_writer()
    tools = {t.name: t for t in available_tools()}
    results = []
    try:
        for call in state["messages"][-1].tool_calls:
            notify(call["name"])
            try:
                results.append(tools[call["name"]].invoke(call, config))
            except Exception:
                logger.warning("Assistant: tool %s failed", call["name"], exc_info=True)
                results.append(ToolMessage("This lookup failed. Answer without it.", tool_call_id=call["id"]))
    finally:
        connections.close_all()
    return {"messages": results, "rounds": state["rounds"] + 1}


def _next(state: State) -> str:
    last = state["messages"][-1]
    return "tools" if isinstance(last, AIMessage) and last.tool_calls else END


@lru_cache(maxsize=1)
def assistant_graph():
    graph = StateGraph(State)
    graph.add_node("retrieve", retrieve)
    graph.add_node("agent", agent)
    graph.add_node("tools", run_tools)
    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "agent")
    graph.add_conditional_edges("agent", _next, ["tools", END])
    graph.add_edge("tools", "agent")
    return graph.compile()
