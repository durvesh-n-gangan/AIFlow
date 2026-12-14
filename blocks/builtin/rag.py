from ..base import Block, cfg, inp, outp, register
from ..context import BlockError


@register
class RagSearchBlock(Block):
    key = "rag_search"
    label = "Knowledge Search (RAG)"
    category = "Knowledge"
    description = "Retrieve the most relevant chunks from a knowledge base and emit them as LLM-ready context."
    icon = "⌕"
    inputs = [inp("query", "text")]
    outputs = [outp("context", "text"), outp("chunks", "json")]
    config = [
        cfg("kb", "kb", "Knowledge base", required=True),
        cfg("top_k", "number", "Top K", default=4, min=1, max=25),
        cfg("min_score", "number", "Min similarity", default=0.0, min=0, max=1, step=0.05),
        cfg("include_source", "checkbox", "Cite source documents", default=True),
    ]

    def run(self, ctx):
        query = ctx.inputs.get("query")
        if not query:
            raise BlockError("No query wired into the search block.")
        kb_id = ctx.require("kb", "Pick a knowledge base.")
        hits = ctx.services.kb_search(
            kb_id, str(query),
            int(ctx.config.get("top_k") or 4),
            float(ctx.config.get("min_score") or 0.0),
            node_uid=ctx.node_uid,
        )
        if not hits:
            ctx.log("No matching chunks.")
            return {"context": "", "chunks": []}
        parts = []
        for h in hits:
            src = f" — {h.get('document')}" if ctx.config.get("include_source", True) and h.get("document") else ""
            parts.append(f"[score {h['score']:.2f}{src}]\n{h['text']}")
        ctx.log(f"{len(hits)} chunk(s), best score {hits[0]['score']:.2f}")
        return {"context": "\n\n---\n\n".join(parts), "chunks": hits}
