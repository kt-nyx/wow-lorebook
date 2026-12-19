"""A shared external unlock does not make unrelated stories one note owner."""
from dataclasses import replace

import pytest
from test_guide_correction_assembly import fixture, freeze

from pipeline.research.guide_authoring import WriterGap
from pipeline.research.guide_correction_assembly import TargetedCorrectionProblem
from pipeline.research.guide_correction_output import GapEditPermission
from pipeline.research.guide_stories import EntryPrerequisite
from pipeline.research.models import Question
from pipeline.research.runtime import digest


def test_shared_external_prerequisite_cannot_authorize_one_multi_story_section_note(tmp_path):
    f = fixture(tmp_path, two_notes=False)
    eid = f.f.units[0]["evidence_id"]
    common = f.entries.quests[0].model_copy(update={"key": "quest-common-unlock", "title": "Common unlock",
        "wiki_url": "https://warcraft.wiki.gg/wiki/Common_Unlock"}, deep=True)
    groups = f.entries.story_decisions.groups[-2:]
    assert len({group.key for group in groups}) == 2
    assert len({card.story_family_id for card in f.added}) == 2
    for group in groups:
        group.entries[0].prerequisite_dispositions = [EntryPrerequisite(target_url=common.wiki_url,
            disposition="mandatory", story_relation="external", evidence_ids=[eid],
            reason="An external prerequisite required by two otherwise unrelated stories.")]
    f.entries = replace(f.entries, quests=(*f.entries.quests, common))
    gap = WriterGap(key="shared-note", field_path="/story_invitations", material=True,
        explanation="The external prerequisite remains unresolved.", evidence_ids=[eid])
    f.prior.writer_gaps.append(gap)
    f.policy.prior_draft_sha256 = digest(f.prior.model_dump(mode="json"))
    f.policy.gap_permissions = [GapEditPermission(prior_gap_key=gap.key,
        prior_gap_sha256=digest(gap.model_dump(mode="json")), question_key=gap.key,
        collection="story_invitations", allow_relocation=False)]
    f.questions = [Question(key=gap.key, question="Which common external unlock remains?",
        affected_keys=[common.key], material=True, status="open", evidence_ids=[eid],
        next_discriminating_source_or_null=None, resolution_or_null=None)]
    with pytest.raises(TargetedCorrectionProblem):
        freeze(f)
