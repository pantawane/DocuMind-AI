import logging
from pathlib import Path

from langgraph.graph import StateGraph, START, END

from app.core.config import get_settings
from app.providers.llm import get_llm
from app.rag import nodes
from app.rag.state import AgentState

logger = logging.getLogger(__name__)
settings = get_settings()


def llm():
    """Shared LLM accessor.

    Delegates to the single factory in ``app.providers.llm``. Kept as a
    module-level function so existing tests can patch ``app.rag.workflow.llm``
    and exercise ``generate_from_kb`` directly.
    """
    return get_llm()


def generate_from_kb(state: AgentState):
    citations = []
    citation_ids = {}
    context_parts = []
    for doc in state["kb_docs"]:
        source = doc.metadata.get("source", "Private KB")
        page = doc.metadata.get("page")
        page_number = page + 1 if isinstance(page, int) else None
        section = doc.metadata.get("section")
        key = (source, page_number, section, doc.page_content)
        if key not in citation_ids:
            citation_id = len(citations) + 1
            citation_ids[key] = citation_id
            citations.append({
                "id": citation_id,
                "title": Path(str(source)).name or "Private knowledge base",
                "url": "",
                "type": "private_kb",
                "page": page_number,
                "section": section,
                "excerpt": doc.page_content[:320].strip(),
            })

        location = f" page {page_number}" if page_number is not None else ""
        location += f", section {section}" if section else ""
        context_parts.append(
            f"[Source {citation_ids[key]}: {Path(str(source)).name or 'Private knowledge base'}{location}]\n{doc.page_content}"
        )
    context = "\n\n".join(context_parts)
    answer = llm().invoke(f"""
You are an enterprise IT support copilot. Answer ONLY from the private company KB below.
Be concise, actionable, and safe. If steps are present, present them clearly.
Do not invent policy details. Mention that the answer is based on the company's private knowledge base.
Add a [number] citation after factual claims, using only the source numbers provided below. Do not create or guess source numbers.
Question: {state['question']}\n\nPrivate KB:\n{context}
""").content
    return {"answer": answer, "source_used": "private_kb", "citations": citations, "trace": add_trace(state, "Answer generation → PRIVATE KB")}


def add_trace(state: AgentState, message: str):
    return [*state.get("trace", []), message]


def build_graph():
    graph = StateGraph(AgentState)
    for name, fn in {
        "route_question": nodes.route_question,
        "retrieve_kb": nodes.retrieve_kb,
        "grade_kb": nodes.grade_kb,
        "search_web": nodes.search_web,
        "grade_web": nodes.grade_web,
        "rewrite_query": nodes.rewrite_query,
        "generate_from_kb": generate_from_kb,
        "generate_from_web": nodes.generate_from_web,
        "direct_answer": nodes.direct_answer,
        "insufficient": nodes.insufficient,
    }.items():
        graph.add_node(name, fn)

    graph.add_edge(START, "route_question")
    graph.add_conditional_edges("route_question", nodes.route_after_router, {
        "retrieve_kb": "retrieve_kb", "direct_answer": "direct_answer"
    })
    graph.add_edge("retrieve_kb", "grade_kb")
    graph.add_conditional_edges("grade_kb", nodes.after_kb, {
        "generate_from_kb": "generate_from_kb", "search_web": "search_web"
    })
    graph.add_edge("search_web", "grade_web")
    graph.add_conditional_edges("grade_web", nodes.after_web, {
        "generate_from_web": "generate_from_web", "rewrite_query": "rewrite_query", "insufficient": "insufficient"
    })
    graph.add_edge("rewrite_query", "retrieve_kb")
    graph.add_edge("generate_from_kb", END)
    graph.add_edge("generate_from_web", END)
    graph.add_edge("direct_answer", END)
    graph.add_edge("insufficient", END)
    return graph.compile()


agent_graph = build_graph()


def ask(question: str):
    initial: AgentState = {
        "question": question,
        "current_query": question,
        "kb_docs": [],
        "web_results": "",
        "kb_grade": "",
        "web_grade": "",
        "answer": "",
        "source_used": "",
        "retry_count": 0,
        "trace": [],
        "citations": [],
    }
    return agent_graph.invoke(initial)
