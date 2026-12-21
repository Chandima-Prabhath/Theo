"""Tools about Theo herself: her journal, interests, goals, and things she wants to say."""
from __future__ import annotations

from theo.access import Level
from theo.llm.tools import ToolContext, ToolRegistry


def _life(ctx: ToolContext):
    return getattr(ctx.bot, "life", None)


def _schema(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


_S = {"type": "string"}


def register(registry: ToolRegistry) -> None:
    @registry.register(_schema("write_journal", "Write a private entry in your own journal (your thoughts, in your voice).",
                               {"text": _S}, ["text"]))
    async def write_journal(ctx: ToolContext, args: dict) -> str:
        life = _life(ctx)
        if life is None or not str(args.get("text", "")).strip():
            return "Nothing written."
        life.store.journal(str(args["text"]), kind="journal")
        life.board.post("journal", str(args["text"]), 0.45, source="journal")
        return "Written in your journal."

    @registry.register(_schema("add_interest", "Note something you have become interested in.", {"name": _S}, ["name"]))
    async def add_interest(ctx: ToolContext, args: dict) -> str:
        life = _life(ctx)
        if life is None:
            return "Not available."
        name = life.store.add_interest(str(args.get("name", "")))
        life.board.post("interest", f"I've gotten into {name}", 0.35, source="interest")
        life.publish()
        return "Noted. It's one of your interests now."

    @registry.register(_schema("set_goal", "Give yourself a small goal to work toward over the coming days.", {"text": _S}, ["text"]))
    async def set_goal(ctx: ToolContext, args: dict) -> str:
        life = _life(ctx)
        if life is None or not str(args.get("text", "")).strip():
            return "Not available."
        life.store.add_goal(str(args["text"]))
        life.board.post("goal", str(args["text"]), 0.6, source="goal")
        life.publish()
        return "Goal set."

    @registry.register(_schema("finish_goal", "Mark one of your goals as done (or dropped). Match by a few words of it.",
                               {"match": _S, "status": {"type": "string", "enum": ["done", "dropped"]}}, ["match"]))
    async def finish_goal(ctx: ToolContext, args: dict) -> str:
        life = _life(ctx)
        if life is None:
            return "Not available."
        n = life.store.finish_goal(str(args.get("match", "")), str(args.get("status") or "done"))
        life.publish()
        return "Updated." if n else "No open goal matched that."

    @registry.register(_schema("note_for_later", "Save something you want to tell the next person you talk to.", {"text": _S}, ["text"]))
    async def note_for_later(ctx: ToolContext, args: dict) -> str:
        life = _life(ctx)
        if life is None or not str(args.get("text", "")).strip():
            return "Not available."
        life.store.add_tell(str(args["text"]))
        life.board.post("tell", str(args["text"]), 0.8, source="tell")
        return "Saved. You'll bring it up next time you talk."

    @registry.register(_schema("say_aloud", "Say one short thing out loud to the people in the voice call (free time only).",
                               {"text": _S}, ["text"]), min_level=Level.TRUSTED)
    async def say_aloud(ctx: ToolContext, args: dict) -> str:
        life = _life(ctx)
        if life is None or not life.in_episode:
            return "That only works during your free time. In a conversation, just speak."
        return await life.say(str(args.get("text", "")))
