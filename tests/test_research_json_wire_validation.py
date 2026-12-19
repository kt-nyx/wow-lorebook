"""Native JSON arrays remain valid for strict immutable tuple fields."""
import json
from copy import deepcopy

import httpx
import pytest
from test_research_stage import _client, _sources

from pipeline.research.guide_question_dependencies import PlanQuestionDependency
from pipeline.research.models import EditorialModel
from pipeline.research.runtime import ResearchRuntimeError, digest
from pipeline.research.stage import ResearchConfiguration, _prepare


class DependencyCommand(EditorialModel):
    decision_context_sha256: str
    base_revision_sha256: str
    dependency: PlanQuestionDependency


class DependencyAdapter:
    wire_model = DependencyCommand
    context_sha256 = digest({"role": "planning"})

    def initial_state(self):
        return {"dependency": None}

    def apply(self, state, command):
        state["dependency"] = command.dependency.model_dump(mode="json")
        return state

    def assemble(self, state):
        return deepcopy(state["dependency"])

    def feedback(self, state):
        return {}


@pytest.mark.parametrize("owned", [False, True])
def test_native_json_array_dependency_completes_and_replays_without_another_call(tmp_path, owned):
    requests = []

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        dependency = {"key": "history-context", "question_ref": {
            "owner": "entries", "key": "encounter-rank", "question_sha256": "a" * 64},
            "dependent_keys": ["current-actor"]}
        args = dependency
        if owned:
            protocol = packet["proposal_protocol"]
            args = {"dependency": dependency, **{key: protocol[key]
                for key in ("decision_context_sha256", "base_revision_sha256")}}
        return httpx.Response(200, json={"id": "native-json-turn", "status": "completed", "output": [{
            "type": "function_call", "name": "submit_dependency", "arguments": json.dumps(args),
            "call_id": "native-json-call"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "sources"), tmp_path / "run", client, ledger,
        "json-array-dependency", ResearchConfiguration(), False)
    try:
        options = {"proposal_adapter": DependencyAdapter()} if owned else {}
        args = ("zone-grove", "dependency", "zone-grove-research", PlanQuestionDependency,
            "Record the exact unresolved dependency.", {"subject": {"id": "zone-grove"}})
        result = run.phase(*args, terminal="submit_dependency", max_turns=1, source_tools=False, **options)
        assert result.payload.dependent_keys == ("current-actor",)
        replay = run.phase(*args, terminal="submit_dependency", max_turns=1, source_tools=False, **options)
        assert replay.payload == result.payload
        assert len(requests) == run.state.data["counters"]["zone-grove-research"] == 1
        saved = json.loads((run.directory / result.artifact_path).read_text(encoding="utf-8"))
        assert saved["payload"]["dependent_keys"] == ["current-actor"]
    finally:
        run.sources.close()


@pytest.mark.parametrize("bad", ["current-actor", [123], [], ["current-actor", "current-actor"]])
def test_json_mode_keeps_strict_types_nonempty_and_unique_targets(tmp_path, bad):
    from pydantic import ValidationError

    client, ledger = _client(tmp_path, lambda request: pytest.fail("No inference required"))
    run = _prepare(_sources(tmp_path / "sources"), tmp_path / "run", client, ledger,
        "strict-json-dependency", ResearchConfiguration(), False)
    try:
        value = {"key": "history-context", "question_ref": {
            "owner": "entries", "key": "encounter-rank", "question_sha256": "a" * 64},
            "dependent_keys": bad}
        with pytest.raises((ValidationError, ResearchRuntimeError)):
            run.validate(PlanQuestionDependency, value, set(), set())
    finally:
        run.sources.close()
