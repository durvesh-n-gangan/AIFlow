"""Agent blocks.

The single Agent runs a provider-agnostic JSON-ReAct loop (works on any chat
model, no native function-calling needed): the model must reply with
    {"thought": "...", "action": {"tool": "...", "args": {...}}}
or  {"thought": "...", "final": "..."}
Tools come from the builtin catalog (http_get, calculator, kb_search, now)
plus user-defined HTTP tools.

The Multi-Agent block coordinates several lightweight agents (no tools) in
sequential / supervisor / debate patterns.
"""
import json

from django.conf import settings

from .. import tools as toolmod
from ..base import Block, cfg, inp, outp, register
from ..context import BlockError
from .llm import parse_json_loose

AGENT_PROTOCOL = """Respond ONLY with a single JSON object, no prose outside it.
To use a tool: {"thought": "<reasoning>", "action": {"tool": "<name>", "args": {...}}}
To finish:     {"thought": "<reasoning>", "final": "<your complete answer>"}"""


def _agent_system(role, tool_list):
    lines = [role.strip() or "You are a capable assistant.", ""]
    if tool_list:
        lines.append("You can use these tools:")
        for name, desc, _ in tool_list:
            lines.append(f"- {name}: {desc}")
        lines.append("")
    lines.append(AGENT_PROTOCOL)
    return "\n".join(lines)


def run_react_loop(ctx, *, credential, model, role, tool_list, task, temperature=0.7,
                   max_iterations=None):
    # The instance-wide setting is a hard ceiling; a block may only go lower.
    ceiling = int(settings.AIFLOW["MAX_AGENT_ITERATIONS"])
    limit = min(int(max_iterations or ceiling), ceiling)
    messages = [
        {"role": "system", "content": _agent_system(role, tool_list)},
        {"role": "user", "content": task},
    ]
    transcript = []
    tools_by_name = {name: fn for name, _, fn in tool_list}
    for step in range(1, int(limit) + 1):
        result = ctx.llm(credential, model, messages, {"temperature": temperature, "max_tokens": 1500})
        raw = result.get("text") or ""
        messages.append({"role": "assistant", "content": raw})
        parsed = parse_json_loose(raw)
        if not isinstance(parsed, dict):
            transcript.append({"step": step, "error": "unparseable", "raw": raw[:500]})
            messages.append({"role": "user",
                             "content": "Your last reply was not valid JSON. " + AGENT_PROTOCOL})
            continue
        thought = parsed.get("thought") or ""
        if "final" in parsed:
            transcript.append({"step": step, "thought": thought, "final": True})
            return str(parsed.get("final") or ""), transcript
        action = parsed.get("action") or {}
        tool_name = action.get("tool") or ""
        args = action.get("args") or {}
        entry = {"step": step, "thought": thought, "tool": tool_name, "args": args}
        fn = tools_by_name.get(tool_name)
        if not fn:
            observation = f"Unknown tool “{tool_name}”. Available: {', '.join(tools_by_name) or 'none'}."
        else:
            try:
                observation = str(fn(ctx, args))
            except BlockError as exc:
                observation = f"Tool error: {exc}"
            except Exception as exc:
                observation = f"Tool error: {exc}"
        entry["observation"] = observation[:2000]
        transcript.append(entry)
        ctx.log(f"[{step}] {tool_name or 'no-tool'} → {observation[:200]}")
        messages.append({"role": "user", "content": f"Observation: {observation[:6000]}"})
    transcript.append({"step": limit, "error": "max_iterations"})
    return "(Agent hit the iteration limit without a final answer.)", transcript


@register
class AgentBlock(Block):
    key = "agent"
    label = "Agent"
    category = "Agents"
    description = "An LLM with a role and tools, reasoning step-by-step (ReAct) until it produces a final answer."
    icon = "✣"
    inputs = [inp("task", "text", required=False), inp("context", "any", required=False)]
    outputs = [outp("answer", "text"), outp("transcript", "json")]
    config = [
        cfg("credential", "credential", "Credential", required=True, capability="chat"),
        cfg("model", "model", "Model", capability="chat"),
        cfg("role", "textarea", "Role / persona", rows=4,
            placeholder="You are a meticulous research assistant…"),
        cfg("task", "textarea", "Task", rows=3,
            help="Optional fixed task; wired-in task takes priority. Supports {{references}}."),
        cfg("tools", "tools", "Tools", default={"builtin": ["calculator"], "custom": []}),
        cfg("kb", "kb", "Knowledge base", required=False,
            help="Used by the kb_search tool if enabled."),
        cfg("temperature", "number", "Temperature", default=0.7, min=0, max=2, step=0.1),
        cfg("max_iterations", "number", "Max steps", default=8, min=1, max=25),
    ]

    def run(self, ctx):
        task = ctx.inputs.get("task") or ctx.conf("task")
        if not task:
            raise BlockError("No task: set one in the block or wire one in.")
        context = ctx.inputs.get("context")
        if context:
            ctx_text = context if isinstance(context, str) else json.dumps(context, default=str)[:6000]
            task = f"{task}\n\nContext:\n{ctx_text}"
        tool_cfg = ctx.config.get("tools") or {}
        tool_list = toolmod.tool_catalog(
            ctx, tool_cfg.get("builtin"), tool_cfg.get("custom"), kb_id=ctx.config.get("kb")
        )
        answer, transcript = run_react_loop(
            ctx,
            credential=ctx.config.get("credential"),
            model=ctx.config.get("model"),
            role=ctx.conf("role") or "",
            tool_list=tool_list,
            task=task,
            temperature=float(ctx.config.get("temperature") or 0.7),
            max_iterations=int(ctx.config.get("max_iterations") or 8),
        )
        return {"answer": answer, "transcript": transcript}


@register
class MultiAgentBlock(Block):
    key = "multi_agent"
    label = "Multi-Agent"
    category = "Agents"
    description = ("Coordinate several agents: sequential hand-off, supervisor/workers, "
                   "or a debate that a judge resolves.")
    icon = "⁂"
    inputs = [inp("task", "text", required=False)]
    outputs = [outp("answer", "text"), outp("transcript", "json")]
    config = [
        cfg("pattern", "select", "Pattern", default="sequential", options=[
            {"value": "sequential", "label": "Sequential hand-off"},
            {"value": "supervisor", "label": "Supervisor / workers"},
            {"value": "debate", "label": "Debate + judge"},
        ]),
        cfg("credential", "credential", "Default credential", required=True, capability="chat"),
        cfg("model", "model", "Default model", capability="chat"),
        cfg("agents", "agents", "Agents", default=[
            {"name": "Researcher", "role": "You research the topic and list key facts."},
            {"name": "Writer", "role": "You turn facts into clear, engaging prose."},
        ], help="Each agent may override credential/model; otherwise the defaults above are used."),
        cfg("task", "textarea", "Task", rows=3),
        cfg("rounds", "number", "Debate rounds", default=1, min=1, max=4),
        cfg("temperature", "number", "Temperature", default=0.7, min=0, max=2, step=0.1),
    ]

    def run(self, ctx):
        task = ctx.inputs.get("task") or ctx.conf("task")
        if not task:
            raise BlockError("No task provided.")
        agents = [a for a in (ctx.config.get("agents") or []) if (a.get("role") or "").strip()]
        if len(agents) < 2:
            raise BlockError("Define at least two agents.")
        pattern = ctx.config.get("pattern") or "sequential"
        runner = {"sequential": self._sequential, "supervisor": self._supervisor,
                  "debate": self._debate}.get(pattern)
        if not runner:
            raise BlockError(f"Unknown pattern: {pattern}")
        return runner(ctx, task, agents)

    # -- helpers ---------------------------------------------------------------
    def _ask(self, ctx, agent, prompt, temperature):
        cred = agent.get("credential") or ctx.config.get("credential")
        model = agent.get("model") or ctx.config.get("model")
        messages = [
            {"role": "system", "content": agent.get("role") or "You are a helpful specialist."},
            {"role": "user", "content": prompt},
        ]
        res = ctx.llm(cred, model, messages, {"temperature": temperature, "max_tokens": 1500})
        return res.get("text") or ""

    def _sequential(self, ctx, task, agents):
        temp = float(ctx.config.get("temperature") or 0.7)
        transcript, current = [], task
        for agent in agents:
            prompt = (f"Overall task: {task}\n\nInput from the previous step:\n{current}"
                      if current is not task else f"Task: {task}")
            answer = self._ask(ctx, agent, prompt, temp)
            transcript.append({"agent": agent.get("name") or "agent", "output": answer})
            ctx.log(f"{agent.get('name')}: {answer[:160]}")
            current = answer
        return {"answer": current, "transcript": transcript}

    def _supervisor(self, ctx, task, agents):
        temp = float(ctx.config.get("temperature") or 0.7)
        cred = ctx.config.get("credential")
        model = ctx.config.get("model")
        roster = "\n".join(f"- {a.get('name') or f'agent{i}'}: {a.get('role')}" for i, a in enumerate(agents))
        plan_prompt = (
            f"You are a supervisor. Task: {task}\n\nYour team:\n{roster}\n\n"
            "Assign each team member one focused subtask. Respond ONLY with JSON: "
            '{"assignments": [{"agent": "<name>", "subtask": "<what they should do>"}]}'
        )
        res = ctx.llm(cred, model, [{"role": "user", "content": plan_prompt}],
                      {"temperature": 0.3, "max_tokens": 800})
        plan = parse_json_loose(res.get("text") or "") or {}
        assignments = plan.get("assignments") or [
            {"agent": a.get("name"), "subtask": task} for a in agents
        ]
        transcript = [{"supervisor": "plan", "assignments": assignments}]
        by_name = {a.get("name"): a for a in agents}
        results = []
        for item in assignments:
            agent = by_name.get(item.get("agent")) or agents[len(results) % len(agents)]
            answer = self._ask(ctx, agent, f"Overall task: {task}\nYour subtask: {item.get('subtask')}", temp)
            results.append({"agent": agent.get("name"), "subtask": item.get("subtask"), "output": answer})
            transcript.append(results[-1])
        synth_prompt = (
            f"Task: {task}\n\nYour team produced:\n"
            + "\n\n".join(f"## {r['agent']}\n{r['output']}" for r in results)
            + "\n\nSynthesize a single, final answer."
        )
        final = ctx.llm(cred, model, [{"role": "user", "content": synth_prompt}],
                        {"temperature": temp, "max_tokens": 1500}).get("text") or ""
        transcript.append({"supervisor": "synthesis", "output": final})
        return {"answer": final, "transcript": transcript}

    def _debate(self, ctx, task, agents):
        temp = float(ctx.config.get("temperature") or 0.7)
        rounds = int(ctx.config.get("rounds") or 1)
        transcript = []
        answers = {}
        for agent in agents:
            name = agent.get("name") or "agent"
            answers[name] = self._ask(ctx, agent, f"Task: {task}\nGive your best answer.", temp)
            transcript.append({"round": 0, "agent": name, "output": answers[name]})
        for rnd in range(1, rounds + 1):
            new_answers = {}
            for agent in agents:
                name = agent.get("name") or "agent"
                others = "\n\n".join(f"## {n}\n{a}" for n, a in answers.items() if n != name)
                prompt = (f"Task: {task}\n\nOther participants said:\n{others}\n\n"
                          "Critique them where wrong, then give your improved answer.")
                new_answers[name] = self._ask(ctx, agent, prompt, temp)
                transcript.append({"round": rnd, "agent": name, "output": new_answers[name]})
            answers = new_answers
        judge_prompt = (
            f"Task: {task}\n\nFinal positions:\n"
            + "\n\n".join(f"## {n}\n{a}" for n, a in answers.items())
            + "\n\nAs an impartial judge, write the single best final answer."
        )
        final = ctx.llm(ctx.config.get("credential"), ctx.config.get("model"),
                        [{"role": "user", "content": judge_prompt}],
                        {"temperature": 0.3, "max_tokens": 1500}).get("text") or ""
        transcript.append({"judge": True, "output": final})
        return {"answer": final, "transcript": transcript}
