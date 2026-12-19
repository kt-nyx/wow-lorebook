"""Small owned proposals assembled into the existing complete phase artifacts.

Adapters are pure domain operations. The phase still owns source delivery,
whole-result validation, provider history and accounting.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any, Protocol

from pydantic import BaseModel

from pipeline.research.runtime import canonical_bytes, digest


class ProposalReconsiderationRequired(ValueError):
    """A valid owned command found a protected decision that must be reopened."""


class ProposalAdapter(Protocol):
    wire_model: type[BaseModel]
    context_sha256: str

    def initial_state(self) -> dict[str, Any]: ...
    def apply(self, state: dict[str, Any], proposal: BaseModel) -> dict[str, Any]: ...
    def assemble(self, state: dict[str, Any]) -> dict[str, Any]: ...
    def feedback(self, state: dict[str, Any]) -> dict[str, Any]: ...


class ProposalSession:
    """Retain structural drafts, never an approval of their factual decisions."""

    def __init__(self, adapter: ProposalAdapter, complete_model: type[BaseModel]) -> None:
        self.adapter, self.complete_model = adapter, complete_model
        self.state = deepcopy(adapter.initial_state())
        self.initial_revision = digest(self.state)
        self.commands: list[dict[str, Any]] = []

    def wire_model_for_current_state(self) -> type[BaseModel]:
        select = getattr(self.adapter, "wire_model_for", None)
        return select(deepcopy(self.state)) if callable(select) else self.adapter.wire_model

    def feedback(self, *, previous_state: dict[str, Any] | None = None,
                 error: Exception | None = None) -> dict[str, Any]:
        explain = getattr(self.adapter, "error_feedback", None)
        details = (explain(deepcopy(self.state), deepcopy(previous_state), error)
                   if previous_state is not None and callable(explain) else self.adapter.feedback(deepcopy(self.state)))
        return {**details,
                "schema_version": "owned_proposal.v1",
                "decision_context_sha256": self.adapter.context_sha256,
                "base_revision_sha256": digest(self.state)}

    def apply(self, arguments: dict[str, Any], *, operation_id: str, call_id: str,
              reference_validator: Callable[[BaseModel], None] | None = None) -> BaseModel:
        proposal = self.wire_model_for_current_state().model_validate_json(canonical_bytes(arguments))
        bind = getattr(self.adapter, "bind_host_command", None)
        bound = bind(deepcopy(self.state), proposal) if callable(bind) else (proposal, None)
        effective, host_binding = bound
        if getattr(effective, "decision_context_sha256", None) != self.adapter.context_sha256:
            raise ValueError("Proposal decision context changed")
        revision = digest(self.state)
        if getattr(effective, "base_revision_sha256", None) != revision:
            raise ValueError("Proposal provisional revision changed")
        # A small native command has only its own delivered evidence authority.
        # Validate it before locked historical fields are assembled around it.
        if reference_validator is not None:
            reference_validator(proposal)
        candidate = self.adapter.apply(deepcopy(self.state), effective)
        # Assembly/schema failure is atomic. Evidence and semantics are checked
        # by the phase after this point, retaining this draft for a small repair.
        structural_error = None
        try:
            payload = self.complete_model.model_validate_json(canonical_bytes(self.adapter.assemble(deepcopy(candidate))))
        except ValueError as exc:
            if not getattr(self.adapter, "retain_invalid_structure", False):
                raise
            # Explicit new owner adapters may retain a typed but cross-record
            # invalid draft. Its command is still unapproved and fully audited.
            # Old adapters retain their atomic structural-failure behavior.
            structural_error = exc
        self.state = deepcopy(candidate)
        self.commands.append({"operation_id": operation_id, "call_id": call_id,
                              "arguments": deepcopy(arguments), "before_revision_sha256": revision,
                              "after_revision_sha256": digest(self.state)})
        if host_binding is not None:
            self.commands[-1]["host_binding"] = deepcopy(host_binding)
        if structural_error is not None:
            self.commands[-1]["structural_error"] = str(structural_error)
            raise structural_error
        return payload

    def audit(self) -> dict[str, Any]:
        return {"schema_version": "owned_proposal_audit.v1",
                "decision_context_sha256": self.adapter.context_sha256,
                "initial_revision_sha256": self.initial_revision,
                "final_revision_sha256": digest(self.state), "state": deepcopy(self.state),
                "commands": deepcopy(self.commands)}

    def verify_completed(self, audit: dict[str, Any], history: list[dict[str, Any]],
                         *, terminal: str, payload: dict[str, Any],
                         reference_validator: Callable[[BaseModel, list[dict[str, Any]]], None] | None = None) -> None:
        """Bind the assembled saved artifact to its real recorded wire calls."""
        calls = {item["call_id"]: item for item in history
                 if item.get("type") == "function_call" and item.get("name") == terminal}
        for command in audit.get("commands", []):
            call = calls.get(command["call_id"])
            if call is None or json_arguments(call) != command["arguments"]:
                raise ValueError("Saved proposal audit differs from its recorded model call")
            prefix = history[:next(index for index, item in enumerate(history) if item is call)]
            restore = getattr(self.adapter, "restore_control_feedback", None)
            if callable(restore):
                restore(deepcopy(self.state), prefix, terminal=terminal)
            try:
                self.apply(command["arguments"], operation_id=command["operation_id"], call_id=command["call_id"],
                    reference_validator=(lambda proposal: reference_validator(proposal, prefix))
                        if reference_validator is not None else None)
            except ValueError as exc:
                if (not getattr(self.adapter, "retain_invalid_structure", False)
                        or command.get("structural_error") != str(exc)):
                    raise
        if self.audit() != audit:
            raise ValueError("Saved proposal audit changed")
        assembled = self.complete_model.model_validate_json(canonical_bytes(self.adapter.assemble(deepcopy(self.state))))
        if assembled.model_dump(mode="json") != payload:
            raise ValueError("Saved complete payload differs from its owned proposals")


def json_arguments(call: dict[str, Any]) -> Any:
    import json

    return json.loads(call["arguments"])
