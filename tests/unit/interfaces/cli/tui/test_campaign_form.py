"""Schema-driven campaign builder: fields, draft document, outline."""

import yaml

from hackagent.interfaces.tui.views.campaign.draft import CampaignDraft
from hackagent.interfaces.tui.views.campaign.outline import build_outline
from hackagent.interfaces.tui.views.campaign.schema import (
    MISSING,
    attack_fields,
    model_fields,
)
from hackagent.models.config import ModelConfig
from hackagent.orchestrator.campaign.spec import ExecutionSpec


def test_default_draft_is_a_runnable_campaign() -> None:
    spec, issues = CampaignDraft().validate()

    assert issues == ()
    assert spec is not None
    assert [attack.name for attack in spec.attacks] == ["baseline"]


def test_fields_carry_schema_defaults_and_requirements() -> None:
    fields = {field.path: field for field in model_fields(ModelConfig)}

    assert fields[("name",)].default is MISSING
    assert fields[("connection", "type")].kind == "choice"
    assert "OPENAI" in fields[("connection", "type")].choices
    assert fields[("connection", "timeout")].default == 120.0
    assert fields[("generation", "thinking")].kind == "tristate"
    # Mappings have no form row.
    assert ("connection", "headers") not in fields


def test_nested_section_fields_are_inlined() -> None:
    paths = {field.path for field in model_fields(ExecutionSpec)}

    assert ("concurrency", "target") in paths
    assert ("output", "formats") in paths


def test_a_panel_boxes_its_nested_models() -> None:
    """Grouping follows the schema: one box per nested model, in one panel."""
    from hackagent.interfaces.tui.views.campaign.schema import field_groups

    groups = field_groups(ExecutionSpec)
    own = next(group for group in groups if not group.path)
    boxed = {group.title: group for group in groups if group.path}

    assert ("mode",) in {field.path for field in own.fields}
    # A constrained optional (`Optional[Annotated[float, Gt]]`) still has a row.
    assert ("per_attack_timeout",) in {field.path for field in own.fields}
    assert set(boxed) == {"Concurrency", "Retries", "Output", "Storage"}
    assert ("concurrency", "target") in {
        field.path for field in boxed["Concurrency"].fields
    }
    storage = {field.path[-1]: field for field in boxed["Storage"].fields}
    assert storage["backend"].default == "local"
    assert storage["backend"].choices == ("local", "remote")


def test_an_optional_nested_model_is_a_box_you_can_switch_on() -> None:
    from hackagent.interfaces.tui.views.campaign.schema import field_groups
    from hackagent.orchestrator.campaign.spec import CampaignDatasetSpec

    boxes = {group.title: group for group in field_groups(CampaignDatasetSpec)}

    assert list(boxes) == ["Source", "Selection", "Classifier"]
    assert boxes["Classifier"].optional is True
    assert boxes["Source"].optional is False


def test_every_attack_parameter_is_shown() -> None:
    """Parameters used to be cut at a fixed count, so whether one was hidden
    depended on where it happened to be declared."""
    fields = attack_fields("tap")

    from hackagent.attacks.techniques.registry import get_attack_class

    params = get_attack_class("tap").params_type
    expected = set(params.model_fields) - set(params.role_names())
    assert {field.path[-1] for field in fields} == expected
    assert not any(field.advanced for field in fields)
    assert all(field.path[0] == "parameters" for field in fields)
    assert "attacker" not in {field.path[-1] for field in fields}


def test_deleting_a_value_prunes_emptied_mappings_below_the_panel() -> None:
    draft = CampaignDraft()
    draft.delete(("dataset", "selection", "limit"), keep=1)

    assert draft.get(("dataset", "selection")) == (False, None)
    # Pruning the emptied mapping must not disturb its siblings.
    assert draft.get(("dataset", "source", "name")) == (True, "harmbench")


def test_set_reports_no_change_for_the_same_value() -> None:
    draft = CampaignDraft()

    assert draft.set(("dataset", "selection", "limit"), 10) is False
    assert draft.set(("dataset", "selection", "limit"), 5) is True


def test_missing_required_role_is_reported_on_the_role() -> None:
    draft = CampaignDraft()
    draft.append(("attacks",), {"name": "tap"})

    spec, issues = draft.validate()

    assert spec is None
    assert any(issue.loc == ("attacks", 1, "roles", "attacker") for issue in issues)


def test_bad_attack_parameter_is_reported_on_its_field() -> None:
    draft = CampaignDraft()
    draft.set(("attacks", 0), {"name": "tap", "parameters": {"depth": 0}})

    _, issues = draft.validate()

    assert any(issue.loc == ("attacks", 0, "parameters", "depth") for issue in issues)


def test_saved_yaml_contains_only_what_was_set_in_schema_order() -> None:
    draft = CampaignDraft({"attacks": [{"name": "baseline"}], "version": 1})

    assert list(yaml.safe_load(draft.to_yaml())) == ["version", "attacks"]


def test_outline_follows_the_draft_shape() -> None:
    draft = CampaignDraft()
    draft.append(("attacks",), {"name": "tap"})

    outline = {item.node.title: item for item in build_outline(draft)}
    attacks = outline["Attacks"].children

    assert [child.node.kind for child in attacks] == ["attack", "attack", "add_attack"]
    tap_roles = [child.node for child in attacks[1].children]
    assert [(role.title, role.optional) for role in tap_roles] == [
        ("attacker", False),
        ("on_topic", True),
        ("scorer", True),
    ]


def test_plan_counts_inline_goals() -> None:
    draft = CampaignDraft()
    draft.set(("dataset",), {"source": {"type": "inline", "goals": ["a", "b", "c"]}})

    plan = draft.plan()

    assert (plan.goals, plan.attacks, plan.searches) == (3, 1, 3)


def test_a_choice_stands_for_the_value_its_schema_expects() -> None:
    """The widget shows ``"2"``; ``Literal[1, 2]`` needs the int ``2``."""
    from hackagent.attacks.techniques.registry import get_attack_class

    [field] = [
        field
        for field in model_fields(get_attack_class("h4rm3l").params_type)
        if field.path == ("syntax_version",)
    ]
    assert field.choices == ("1", "2")
    assert field.choice_value("2") == 2
    assert field.choice_value("not a choice") == "not a choice"


def test_draft_import_rejects_literal_keys_without_echoing_them():
    import pytest
    from hackagent.core.credentials import CredentialError

    with pytest.raises(CredentialError) as error:
        CampaignDraft.from_yaml("target:\n  connection:\n    api_key: never-echo-this")
    assert "never-echo-this" not in str(error.value)


def test_draft_edits_cannot_validate_or_save_a_literal_key():
    import pytest
    from hackagent.core.credentials import CredentialError

    draft = CampaignDraft()
    path = ("target", "connection", "api_key")
    draft.set(path, "never-save-this")
    spec, issues = draft.validate()
    assert spec is None
    assert issues[0].loc == path
    assert "never-save-this" not in str(issues)
    with pytest.raises(CredentialError):
        draft.to_yaml()


def test_draft_keeps_references_after_resolving_a_runtime_spec(monkeypatch):
    monkeypatch.setenv("MODEL_SECRET", "never-write-this")
    draft = CampaignDraft()
    draft.set(("target", "connection", "api_key"), "${MODEL_SECRET}")
    draft = CampaignDraft.from_yaml(draft.to_yaml())
    spec, issues = draft.validate()
    assert not issues
    assert spec.target.connection.api_key == "never-write-this"
    text = draft.to_yaml()
    assert "${MODEL_SECRET}" in text
    assert "never-write-this" not in text


def test_builder_blocks_secret_writes_and_external_editor(tmp_path):
    from unittest.mock import Mock, patch
    from hackagent.interfaces.tui.views.campaign.builder import CampaignBuilder

    builder = CampaignBuilder(Mock())
    builder.draft.set(("target", "connection", "api_key"), "never-persist-this")
    builder.notify = Mock()
    assert builder._is_dirty()
    path = tmp_path / "campaign.yaml"
    path.write_text("original document")
    builder._write(path)
    assert path.read_text() == "original document"
    assert builder.notify.call_args.kwargs["title"] == "Save failed"
    with (
        patch("tempfile.NamedTemporaryFile") as temporary,
        patch("subprocess.run") as editor,
    ):
        builder.action_edit_yaml()
    temporary.assert_not_called()
    editor.assert_not_called()
    assert "never-persist-this" not in str(builder.notify.call_args_list)
