"""Seed (or refresh) the built-in template gallery:

    python manage.py seed_templates
"""
from django.core.management.base import BaseCommand

from templates_library.models import Template

F = "aiflow.workflow/1"


def _wf(name, description, nodes, edges, required, category):
    return {
        "name": name,
        "description": description,
        "category": category,
        "required_providers": required,
        "snapshot": {
            "format": F,
            "name": name,
            "description": description,
            "nodes": nodes,
            "edges": edges,
            "variables": [],
            "required_providers": required,
        },
    }


def _n(uid, type_, name, x, y, config=None):
    return {"uid": uid, "type": type_, "name": name, "x": x, "y": y,
            "config": config or {}}


def _e(i, src, sp, dst, dp):
    return {"uid": f"e{i}", "source": src, "source_port": sp,
            "target": dst, "target_port": dp}


def builtin_templates():
    out = []

    # 1 ── Summarize a document & email it ------------------------------------
    out.append(_wf(
        "Summarize a document & email it",
        "Upload any PDF/DOCX/TXT, get a crisp summary, have it emailed to you "
        "and returned as the pipeline output.",
        nodes=[
            _n("in1", "input", "Input", 60, 200, {
                "fields": [{"key": "doc", "type": "file", "label": "Document",
                            "required": True, "default": ""}]}),
            _n("ft1", "file_text", "Extract text", 320, 200, {"max_chars": 200000}),
            _n("llm1", "llm", "Summarize", 580, 200, {
                "credential": None, "model": "",
                "system": "You are a precise summarizer. No filler.",
                "prompt": "Summarize the following document as 5–8 crisp bullet "
                          "points followed by a one-paragraph executive summary.",
                "temperature": 0.3, "max_tokens": 800}),
            _n("nt1", "notify", "Email me", 840, 120, {
                "channel": "email", "to": "", "subject": "Your document summary",
                "message": ""}),
            _n("out1", "output", "Output", 840, 300, {"key": "summary"}),
        ],
        edges=[
            _e(1, "in1", "doc", "ft1", "file"),
            _e(2, "ft1", "text", "llm1", "context"),
            _e(3, "llm1", "text", "nt1", "value"),
            _e(4, "llm1", "text", "out1", "value"),
        ],
        required=["openai"], category="Documents"))

    # 2 ── RAG Q&A over your documents ----------------------------------------
    out.append(_wf(
        "RAG Q&A over your documents",
        "Asks a question against one of your knowledge bases and answers "
        "strictly from the retrieved context. Pick your KB and credential, "
        "then deploy as an API.",
        nodes=[
            _n("in1", "input", "Input", 60, 200, {
                "fields": [{"key": "question", "type": "text", "label": "Question",
                            "required": True, "default": ""}]}),
            _n("rag1", "rag_search", "Retrieve", 320, 280, {
                "kb": None, "top_k": 4, "min_score": 0.0, "include_source": True}),
            _n("llm1", "llm", "Answer", 600, 200, {
                "credential": None, "model": "",
                "system": "Answer using ONLY the provided context. If the answer "
                          "is not in the context, say you don't know.",
                "prompt": "", "temperature": 0.2, "max_tokens": 700}),
            _n("out1", "output", "Output", 860, 200, {"key": "answer"}),
        ],
        edges=[
            _e(1, "in1", "question", "rag1", "query"),
            _e(2, "in1", "question", "llm1", "prompt"),
            _e(3, "rag1", "context", "llm1", "context"),
            _e(4, "llm1", "text", "out1", "value"),
        ],
        required=["openai"], category="RAG"))

    # 3 ── Multi-agent research brief ------------------------------------------
    out.append(_wf(
        "Multi-agent research brief",
        "A supervisor model plans the work, three specialist agents execute, "
        "and the result is synthesized into an executive brief.",
        nodes=[
            _n("in1", "input", "Input", 60, 200, {
                "fields": [{"key": "topic", "type": "text", "label": "Topic",
                            "required": True, "default": ""}]}),
            _n("ma1", "multi_agent", "Research team", 340, 200, {
                "pattern": "supervisor", "credential": None, "model": "",
                "task": "",
                "agents": [
                    {"name": "Researcher",
                     "role": "You gather concrete facts, numbers and recent "
                             "developments about the topic."},
                    {"name": "Analyst",
                     "role": "You analyse implications, risks, and second-order "
                             "effects of the findings."},
                    {"name": "Writer",
                     "role": "You turn everything into tight, structured prose "
                             "for an executive audience."},
                ],
                "rounds": 2, "temperature": 0.5}),
            _n("out1", "output", "Output", 640, 200, {"key": "brief"}),
        ],
        edges=[
            _e(1, "in1", "topic", "ma1", "task"),
            _e(2, "ma1", "answer", "out1", "value"),
        ],
        required=["anthropic"], category="Agents"))

    # 4 ── Draft → human approval → send ---------------------------------------
    out.append(_wf(
        "Draft, approve, then send",
        "An LLM drafts a post, the run pauses for your review (edit allowed), "
        "and only the approved text is emailed onward.",
        nodes=[
            _n("in1", "input", "Input", 60, 200, {
                "fields": [{"key": "topic", "type": "text", "label": "Topic",
                            "required": True, "default": ""}]}),
            _n("llm1", "llm", "Draft post", 320, 200, {
                "credential": None, "model": "",
                "system": "You write engaging, concise LinkedIn-style posts. "
                          "One strong hook, short paragraphs, no hashtags spam.",
                "prompt": "", "temperature": 0.8, "max_tokens": 500}),
            _n("ap1", "approval", "Human review", 580, 200, {
                "message": "Review the draft before it is sent.",
                "allow_edit": True}),
            _n("nt1", "notify", "Send it", 840, 120, {
                "channel": "email", "to": "", "subject": "Approved post",
                "message": ""}),
            _n("out1", "output", "Output", 840, 300, {"key": "post"}),
        ],
        edges=[
            _e(1, "in1", "topic", "llm1", "prompt"),
            _e(2, "llm1", "text", "ap1", "value"),
            _e(3, "ap1", "approved", "nt1", "value"),
            _e(4, "ap1", "approved", "out1", "value"),
        ],
        required=["openai"], category="Human-in-the-loop"))

    return out


class Command(BaseCommand):
    help = "Create or refresh the built-in workflow templates."

    def handle(self, *args, **options):
        created, updated = 0, 0
        for spec in builtin_templates():
            obj, was_created = Template.objects.update_or_create(
                is_builtin=True, name=spec["name"], user=None,
                defaults={
                    "description": spec["description"],
                    "category": spec["category"],
                    "snapshot": spec["snapshot"],
                    "required_providers": spec["required_providers"],
                })
            created += was_created
            updated += (not was_created)
        self.stdout.write(self.style.SUCCESS(
            f"Templates seeded — {created} created, {updated} refreshed."))
