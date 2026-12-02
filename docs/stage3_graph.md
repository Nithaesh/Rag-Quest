# Stage 3 Q&A Workflow — Mermaid Diagram

Generated directly from the compiled LangGraph StateGraph (graph.get_graph().draw_mermaid()) in core/agents/qa_graph.py.

\\mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	classify_question(classify_question)
	route_tools(route_tools)
	execute_tools(execute_tools)
	organize_evidence(organize_evidence)
	synthesize_answer(synthesize_answer)
	check_citations(check_citations)
	handle_unsupported(handle_unsupported)
	handle_insufficient_evidence(handle_insufficient_evidence)
	finalize(finalize)
	__end__([<p>__end__</p>]):::last
	__start__ --> classify_question;
	check_citations -.-> finalize;
	check_citations -.-> synthesize_answer;
	classify_question -.-> finalize;
	classify_question -.-> handle_unsupported;
	classify_question -.-> route_tools;
	execute_tools --> organize_evidence;
	handle_insufficient_evidence --> finalize;
	handle_unsupported --> finalize;
	organize_evidence -.-> handle_insufficient_evidence;
	organize_evidence -.-> synthesize_answer;
	route_tools --> execute_tools;
	synthesize_answer --> check_citations;
	finalize --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc

\