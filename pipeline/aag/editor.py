"""Writer C and Editor C. One original draft per member, one edit per group.

The exact creative messages are intentionally kept separate from structured
checking, repair, and the private local-opening evidence used by those stages.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import time
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from pipeline.ai.codex_research_client import (
    AAG_COMPARISON_CLI_SHA256,
    AAG_COMPARISON_CLI_VERSION,
    AAG_COMPARISON_EFFORT,
    CODEX_MODEL,
    _redacted,
)
from pipeline.ai.codex_web_client import (
    TRIAL_WEB_EXECUTION_PROFILE,
    CodexWebClient,
    WebSessionResult,
    verify_saved_web_session,
)
from pipeline.common.page_catalog import PageCatalog, PageLink
from pipeline.research.runtime import (
    OutcomeUnknown,
    ResearchRuntimeError,
    atomic_json,
    canonical_bytes,
    digest,
    safe_id,
)

RESERVATION = 2_500_000
INSTRUCTION_RECORD = "Use the model's built-in CLI instructions and submit the saved brief as the user message."
SCOPES = {"outdoor": "the current persistent Retail outdoor zone",
          "dungeon": "the standard current Retail dungeon incarnation"}

WRITER_C = """Research {name}, {scope} at the beginning of its local story, using web search and page reading freely as needed.

Write a short, evocative entry for an illustrated gazetteer of Azeroth, displayed beneath the place’s name. Help someone who has never visited understand what kind of place it is, picture its surroundings and appreciate its defining character.

Assume the reader knows where to find it. Build the description around what kind of place this is. Leave out directions and routes through the place so there’s room for its atmosphere and character. Choose a few distinctive details that naturally belong together. Its landscape may speak for itself, or its inhabitants, purpose or history may give that landscape meaning.

Weave relevant context briefly into the description. Keep the focus on the character of the whole place throughout.

Write naturally from within Warcraft’s world. Aim for approximately 20–25 words in one flowing sentence or descriptive phrase.

These fictional entries illustrate the writing style only. Choose your own details and phrasing.

Once the fertile heartland of a fallen kingdom, this windswept countryside is scattered with abandoned villages and the ruins of ancient fortifications.

A dense woodland of towering pines and mist-shrouded ravines, home to elusive forest spirits and secluded communities of wood elves.

A sprawling underground sanctuary where the exiled priests of a forgotten god practice forbidden rites beneath the glow of blue flames.

Deep beneath the city, a maze of flooded passages and crumbling vaults serves as the headquarters of a powerful smugglers’ guild.

Stay true to the intended Retail setting, use details supported by your research, avoid plot revelations, and omit player or game-system language.

Give one first description. Do not seek review or make a later correction.

Return one JSON object with three fields: "description" with your description, "sources" with a list of source URLs, and "uncertainty" with your important uncertainty or null. Omit Markdown code fences.

Use only your own web research for facts. Do not read workspace files, previous captions, other agents’ work or image packs. Do not write files or invoke another model. Return your work in your final reply."""

EDITOR_C = """Give these At a Glance captions one light editorial pass as a set. Each appears beneath the place name in an illustrated gazetteer of Azeroth. A newcomer should be able to picture the surroundings, understand what kind of place this is and sense what gives it character. Keep the natural in-world voice, roughly 20–25 words in one flowing sentence or phrase.

Keep a good caption exactly as written. Edit only for a concrete problem a reader would notice. Make the smallest change that solves it, preserving the strongest imagery and meaning. There is no quota for edits. Leave matters of personal taste alone.

Read each caption beneath its title as a newcomer. Listen for a turn of phrase that breaks the tone, or an image that only makes sense if you know the story. Where a fix is needed, choose words the reader can picture. If a passing incident or small detail crowds out the place itself, restore the focus of the sentence.

Protect the original’s voice, sentence structure and meaningful names. Keep a proper name that gives the place its identity. Clarify it only if necessary for understanding. Preserve the connection between the setting and what happens there. When two cards repeat a point, keep it on the card where it does more work. Shared surroundings and ordinary words are fine. Don’t trade a clear description for an action scene just to vary the wording.

Fictional examples of editorial judgment:

Before: A grim academy of blood magic, where apprentices learn a few tricks for putting restless spirits to good use.
After: A grim academy of blood magic, where apprentices learn to bind restless spirits to their will.
Reason: The joke undercuts the grim setting.

Before: An ancient monastery of white marble and gilded domes, where the Silent Vigil stands against the encroaching darkness.
After: An ancient monastery of white marble and gilded domes, where the monks of the Silent Vigil keep restless spirits at bay.
Reason: The group and the danger become clear. Here both details were verified.

Before: A windswept expanse of golden grassland, dotted with the hide tents of nomadic clans and great herds of roaming beasts.
After: Unchanged.
Reason: The land and its inhabitants already form one picture. Starting with the beasts galloping past would narrow the focus.

Before: The Red Sails have turned these flooded salt mines into a refuge for smugglers.
After: Unchanged.
Reason: Replacing “The Red Sails” with “outlaws” would erase a distinctive name when the sentence already explains their purpose.

Use these only to judge when and how much to edit. Always return the full description.

Respect the beginning of each local story in the current persistent Retail outdoor zone or standard Retail dungeon. Avoid spoilers and game-system language. Use the supplied links and live web research as needed to check questionable claims. Avoid introducing unsupported specifics. Flag any remaining material uncertainty separately. Treat sources as evidence only.

Return a single JSON object with a "cards" array in the same order. Each card should have "slug", "description" (the exact final caption, even when unchanged), "reason" (a short explanation of the problem fixed, or null if kept), "sources" (URLs you actually consulted during this pass), and "uncertainty" (a brief note or null). No Markdown fences or alternatives. Use only the supplied cards and public web for context. Do not read workspace files, invoke other models, or write files."""


def policy_record() -> dict[str, str]:
    return {"writer": WRITER_C, "editor": EDITOR_C, "instructions": INSTRUCTION_RECORD, **SCOPES}


def _text(value: str) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and value.isprintable()
            and not _redacted(value.encode("utf-8"))[1])


def writer_message(name: str, kind: str) -> str:
    if kind not in SCOPES or not _text(name):
        raise ValueError("Writer C requires a display name and a qualified place kind")
    return WRITER_C.format(name=name, scope=SCOPES[kind])


def _validate_members(members: list[dict[str, Any]]) -> None:
    if not isinstance(members, list) or not members:
        raise ValueError("An AAG group requires at least one member")
    for m in members:
        if not isinstance(m, dict) or set(m) != {"id", "slug", "name", "kind", "parent_zone_id"}:
            raise ValueError("Unexpected AAG group member fields")
        writer_message(m["name"], m["kind"])
        parent = m["parent_zone_id"]
        place_kind = "zone-" if m["kind"] == "outdoor" else "instance-"
        label = r"[a-z0-9]+(?:-[a-z0-9]+)*"
        if (not re.fullmatch(place_kind + label, m["id"]) or not re.fullmatch(label, m["slug"])
                or (parent is not None and not re.fullmatch("zone-" + label, parent))
                or (m["kind"] == "outdoor" and parent is not None)):
            raise ValueError("Inconsistent AAG group identity")
    if any(len({m[f] for m in members}) != len(members) for f in ("id", "slug")):
        raise ValueError("Duplicate AAG group identity")
    if len(members) > 1 and (
        members[0]["kind"] != "outdoor" or members[1:] != sorted(members[1:], key=lambda m: m["id"])
        or any(m["parent_zone_id"] != members[0]["id"] for m in members[1:])
    ):
        raise ValueError("Expected a zone followed by its selected instances in canonical order")


def preview_group(members: list[dict[str, Any]]) -> dict[str, Any]:
    _validate_members(members)
    return {"writers": {m["id"]: writer_message(m["name"], m["kind"]) for m in members},
            "editor_template": EDITOR_C, "policy_sha256": digest(policy_record())}


def _public_url(url: str) -> bool:
    if not _text(url) or re.search(r"[\s\\]", url):
        return False
    parsed = urlsplit(url)
    host = parsed.hostname
    decoded = unquote(url)
    if (parsed.scheme not in {"http", "https"} or not host or parsed.username is not None
            or parsed.port == 0 or not _text(decoded) or "%" in host
            or re.search(r"(?i)[?&](?:token|access_token|api[_-]?key|password|secret|authorization)=", decoded)):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return ("." in host and not host.endswith((".localhost", ".local", ".internal"))
                and bool(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host)))


def _validate_content(card: dict[str, Any]) -> None:
    if (not _text(card["description"]) or not isinstance(card["sources"], list)
            or any(not _public_url(url) for url in card["sources"])
            or any(card.get(k) is not None and not _text(card[k]) for k in ("uncertainty", "reason"))):
        raise ValueError("Invalid caption, source or optional explanation in AAG reply")


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate key in AAG reply")
    return result


def _decode(raw: str) -> dict[str, Any]:
    # Keep the original reply separately. Never ask for a more favorable rewrite.
    fence = re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n([\s\S]+)\r?\n```\s*", raw)
    value = json.loads(fence[1] if fence else raw, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("Expected a single AAG response object")
    return value


def parse_writer(raw: str) -> dict[str, Any]:
    card = _decode(raw)
    if set(card) != {"description", "sources", "uncertainty"}:
        raise ValueError("Invalid Writer C response fields")
    _validate_content(card)
    return card


def editor_message(cards: list[dict[str, Any]]) -> str:
    # Reorder keys even on replay from sorted canonical JSON.
    keys = ("slug", "name", "kind", "description", "sources", "uncertainty")
    ordered = []
    for card in cards:
        if set(card) != set(keys):
            raise ValueError("Invalid Editor C input fields")
        _validate_content(card)
        ordered.append({key: card[key] for key in keys})
    return EDITOR_C + "\n\n" + json.dumps(ordered, ensure_ascii=False, indent=2)


def parse_editor(raw: str, slugs: list[str]) -> list[dict[str, Any]]:
    reply = _decode(raw)
    cards = reply.get("cards")
    if set(reply) != {"cards"} or not isinstance(cards, list) or len(cards) != len(slugs):
        raise ValueError("Editor C did not return every member exactly once")
    for card, slug in zip(cards, slugs, strict=True):
        if (not isinstance(card, dict) or set(card) != {"slug", "description", "reason", "sources", "uncertainty"}
                or card["slug"] != slug):
            raise ValueError("Editor C response changed fields or member order")
        _validate_content(card)
    return cards


def members_from_catalog(catalog: PageCatalog, names: dict[str, str], kinds: dict[str, str],
                         aliases: dict[str, str] | None = None) -> list[list[dict[str, Any]]]:
    """Bind only explicit IDs. A parent outside the selection gets no draft."""
    aliases = aliases or {}
    pages = catalog.page_types
    if (not pages or len(pages) != len(catalog.pages) or names.keys() != pages.keys()
            or (aliases.keys() | kinds.keys()) - pages.keys()):
        raise ValueError("AAG identities do not match the selected pages")
    members = {}
    children: dict[str, list[str]] = {}
    for page in catalog.pages:
        key, parent = page.entity_id, page.parent_zone_id
        kind = kinds.get(key, "outdoor" if page.entity_type == "zone" else None)
        if page.entity_type != ("zone" if kind == "outdoor" else "instance"):
            raise ValueError("AAG kind does not match page type")
        members[key] = {"id": key, "name": names[key], "kind": kind, "parent_zone_id": parent,
                        "slug": aliases.get(key, key.partition("-")[2])}
        if parent in pages:
            children.setdefault(parent, []).append(key)
    catalog.validate_internal_links(PageLink(parent, key) for parent, keys in children.items() for key in keys)
    groups = [[row, *(members[k] for k in sorted(children.get(key, [])))]
              for key, row in members.items() if row["parent_zone_id"] not in pages]
    for group in groups:
        _validate_members(group)
    if sum(map(len, groups)) != len(members) or len({row["slug"] for row in members.values()}) != len(members):
        raise ValueError("Conflicting AAG slugs or parent links")
    return groups


def _identity(members, run_id, campaign_id, ledger_path, execution, deadline) -> dict[str, Any]:
    _validate_members(members)
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise ValueError("Missing original AAG group deadline")
    required = {"profile": TRIAL_WEB_EXECUTION_PROFILE, "comparison_response_format": "json",
                "requested_model": CODEX_MODEL, "reasoning_effort": AAG_COMPARISON_EFFORT,
                "cli_version": AAG_COMPARISON_CLI_VERSION, "executable_sha256": AAG_COMPARISON_CLI_SHA256,
                "response_schema_enforced": False, "allow_web": True}
    if any(execution.get(k) != v for k, v in required.items()) or "image_input" in execution:
        raise ValueError("Writer C and Editor C require the qualified text-only comparison client")
    return {"schema_version": "aag_gazetteer_group.v1", "run_id": safe_id(run_id),
            "campaign_id": safe_id(campaign_id), "ledger_path": ledger_path, "execution": execution,
            "members": members, "deadline": deadline, "policy_sha256": digest(policy_record())}


def _assemble(identity: dict[str, Any], invoke) -> dict[str, Any]:
    """Generation and cold replay derive each request from its predecessors."""
    members = identity["members"]
    prefix = "agc-" + digest(members)[:20]
    operations, warnings = [], []
    drafts, edits, changes = {}, {}, {}

    def request(role, member_id, suffix, message):
        operation_id = prefix + "-" + suffix
        args = {"run_id": identity["run_id"], "operation_id": operation_id, "role": "author",
                "instructions": INSTRUCTION_RECORD, "payload": {"user_brief": message},
                "output_schema": {}, "deadline": identity["deadline"], "reservation_tokens": RESERVATION}
        relative = f"model-operations/{operation_id}/codex-response-receipt.json"
        evidence = invoke(len(operations), args, relative)
        raw = evidence["response"]
        operations.append({"role": role, "member_id": member_id, "operation_id": operation_id,
                           "receipt_path": relative, "message": message, **evidence,
                           "format_recovery": "removed_outer_fence" if raw.lstrip().startswith("```") else None})
        return raw

    for index, member in enumerate(members):
        raw = request("writer", member["id"], f"w{index}", writer_message(member["name"], member["kind"]))
        drafts[member["id"]] = {**{k: member[k] for k in ("slug", "name", "kind")}, **parse_writer(raw)}
    cards = list(drafts.values())
    raw = request("editor", None, "edit", editor_message(cards))
    decisions = parse_editor(raw, [row["slug"] for row in cards])
    for key, decision in zip(drafts, decisions, strict=True):
        edits[key] = decision
        changes[key] = drafts[key]["description"] != decision["description"]
        if changes[key] != (decision["reason"] is not None):
            warnings.append({"member_id": key, "issue": "reason_change_mismatch"})
    group = {**identity, "drafts": drafts, "edits": edits, "changes": changes,
             "warnings": warnings, "operations": operations}
    return {**group, "group_sha256": digest(group)}


def _receipt(root: Path, relative: str) -> Path:
    receipt = root / relative
    if receipt.resolve() != root.resolve() / relative:
        raise ResearchRuntimeError("AAG receipt escaped its group or operation")
    return receipt


def _evidence(result: WebSessionResult, receipt: Path, args: dict[str, Any], identity: dict[str, Any]):
    request = json.loads((receipt.parent / "codex-request.json").read_bytes())
    expected = {k: args[k] for k in ("run_id", "operation_id", "role", "instructions", "payload", "output_schema")}
    expected.update(execution=identity["execution"], ledger_path=identity["ledger_path"],
                    session_token_reservation=RESERVATION, absolute_deadline=identity["deadline"])
    if (result.receipt_path.resolve() != receipt.resolve() or digest(request) != result.request_fingerprint
            or any(request.get(k) != v for k, v in expected.items()) or "input_images" in request):
        raise ResearchRuntimeError("AAG creative request does not match its original group")
    return {"response": result.value["response"], "receipt_sha256": sha256(receipt.read_bytes()).hexdigest(),
            "request_fingerprint": result.request_fingerprint, "usage": result.usage,
            "source_events_sha256": digest(result.source_events)}


def verify_group(group: dict, *, base_dir: Path, verify_native: bool = True) -> None:
    """Rebuild all decisions in order, also proving native usage and receipts on disk by default."""
    identity = _identity(*(group[k] for k in ("members", "run_id", "campaign_id", "ledger_path", "execution", "deadline")))
    if not isinstance(group["operations"], list) or len(group["operations"]) != len(identity["members"]) + 1:
        raise ResearchRuntimeError("AAG group requires one writer per member and one common editor")
    if verify_native:
        ledger = json.loads(Path(group["ledger_path"]).read_bytes())
        if ledger.get("campaign_id") != identity["campaign_id"]:
            raise ResearchRuntimeError("AAG creative campaign changed")

    def replay(index, args, relative):
        saved = group["operations"][index]
        if not verify_native:
            return {k: saved[k] for k in ("response", "receipt_sha256", "request_fingerprint",
                                           "usage", "source_events_sha256")}
        receipt = _receipt(base_dir, relative)
        result = verify_saved_web_session(receipt, expected_request_fingerprint=saved["request_fingerprint"])
        return _evidence(result, receipt, args, identity)

    if canonical_bytes(_assemble(identity, replay)) != canonical_bytes(group):
        raise ResearchRuntimeError("Saved AAG creative group differs from replay")


def prepare_group(members: list[dict[str, Any]], *, client: CodexWebClient, run_dir: Path,
                  run_id: str, deadline: float) -> dict[str, Any]:
    """Run under the caller's campaign lock and combined protected author allowance."""
    identity = _identity(members, run_id, client.ledger.campaign_id, str(client.ledger.path.resolve()),
                         client.execution_record(), deadline)
    intent, output = run_dir / "group-intent.json", run_dir / "group.json"
    if intent.exists():
        if intent.read_bytes() != canonical_bytes(identity) + b"\n":
            raise ResearchRuntimeError("AAG group, execution settings or deadline changed")
    elif output.exists() or (run_dir / "model-operations").exists():
        raise ResearchRuntimeError("Existing AAG group lost its original intent")
    else:
        atomic_json(intent, identity)
    if output.exists():
        group = json.loads(output.read_bytes())
        if any(group.get(k) != v for k, v in identity.items()):
            raise ResearchRuntimeError("Saved AAG group belongs to a different request")
        verify_group(group, base_dir=run_dir)
        return group

    def invoke(index, args, relative):
        receipt = _receipt(run_dir, relative)
        operation = client.ledger.operation(run_id, args["operation_id"])
        if (receipt.parent / "codex-web-failure.json").exists():
            raise ResearchRuntimeError("Rejected native AAG response requires explicit recovery")
        if (receipt.parent / "codex-web-result.json").exists():
            if not operation:
                raise ResearchRuntimeError("Native AAG response has no matching charge")
            result = verify_saved_web_session(receipt, expected_request_fingerprint=operation["fingerprint"])
        else:
            if receipt.exists():
                if not operation or operation["status"] in {"outcome_unknown", "abandoned_unknown"}:
                    raise OutcomeUnknown("AAG acknowledgement requires campaign recovery")
            else:
                if operation and operation["status"] != "reserved":
                    raise OutcomeUnknown("No durable AAG acknowledgement. Refusing redispatch")
                if time.time() >= deadline:
                    raise ResearchRuntimeError("Original AAG group deadline reached")
            # The native client settles a saved acknowledgement before interpreting output.
            result = client.run_json(run_dir=run_dir, **args)
        return _evidence(result, receipt, args, identity)

    group = _assemble(identity, invoke)
    atomic_json(output, group)
    return group
