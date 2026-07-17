from langgraph.graph import StateGraph, END
from app.agents.state import AgentState
from app.agents.nodes import refine_script_node, classify_and_chunk_node, chat_node


def create_script_processing_graph():
    """
    File-upload pipeline:
      refine_script → classify_and_chunk → END
    Single query saves all chunks_json in one JSONB column.
    """
    graph = StateGraph(AgentState)
    graph.add_node("refine_script", refine_script_node)
    graph.add_node("classify_and_chunk", classify_and_chunk_node)
    graph.set_entry_point("refine_script")
    graph.add_edge("refine_script", "classify_and_chunk")
    graph.add_edge("classify_and_chunk", END)
    return graph.compile()


def create_chat_graph():
    """
    Plain-text conversation pipeline:
      chat → END
    """
    graph = StateGraph(AgentState)
    graph.add_node("chat", chat_node)
    graph.set_entry_point("chat")
    graph.add_edge("chat", END)
    return graph.compile()


# Module-level singletons — compiled once at import time
script_graph = create_script_processing_graph()
chat_graph = create_chat_graph()
