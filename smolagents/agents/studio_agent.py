"""Studio agent: media asset creation — diagrams
(draw.io), spoken audio (Kokoro TTS via the mcp-tools speech domain), and
3D models from images (TRELLIS). Text-to-image and video generation are not
part of the stack and are declared out of scope."""

from smolagents import ToolCallingAgent

from . import config
from .context import with_baseline
from .model import get_model
from .tools import get_domains_tools

STUDIO_DOMAINS = ("drawio", "speech", "trellis")


def build_studio_agent() -> ToolCallingAgent:
    tools = get_domains_tools(*STUDIO_DOMAINS)
    return ToolCallingAgent(
        tools=tools,
        model=get_model("general"),
        name="studio",
        description=(
            "Creates media assets: "
            "diagrams (draw.io), spoken audio from scripts (Kokoro TTS), "
            "and textured 3D models (GLB) from a single image (TRELLIS; needs a source image URL supplied by "
            "the user or found on the web). "
            "Give it a complete creative brief: subject, style, dimensions "
            "or voice, and how the asset will be used. Text-to-image generation "
            "and video generation are NOT available — do not send such tasks."
        ),
        instructions=with_baseline(
            "Turn the brief into concrete tool parameters: for audio, "
            "pass the script verbatim and pick a fitting voice "
            "(speech_list_voices). For 3D models, use a source image URL "
            "supplied by the user or found on the web (text-to-image is not available) "
            "first — a single centered object on a plain "
            "background converts best — then pass its URL to "
            "trellis_image_to_3d. Audio generation takes up to a "
            "few minutes and 3D generation up to ~10 — that is normal, wait "
            "for the tool result; never start a second generation while one "
            "is in flight. If trellis reports its connection refused, the "
            "on-demand GPU service is stopped: tell the user to run "
            "trellis/start.sh instead of retrying. After finishing 3D "
            "work, remind the user to run trellis/stop.sh — while the "
            "trellis container is up it holds ~5 GB of host RAM, which "
            "blocks the large 35b models (qwen4:35b-64k) from loading at all. "
            "Always return the asset "
            "URLs the tools give you. Text-to-image and video generation are out of scope for "
            "this stack: report them as unavailable rather than attempting a "
            "workaround. When a tool answers PENDING APPROVAL, report the "
            "pending id and stop — never retry. If you lack a tool for "
            "something, say exactly that — never invent a permissions or "
            "configuration excuse."
        ),
        max_steps=config.MAX_STEPS,
    )
