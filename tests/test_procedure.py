import json

from commands.legacy_migration_procedure import main as procedure_main
from migration_toolkit.importer import PHASE_ORDER
from migration_toolkit.procedure import (
    MIGRATION_PHASES,
    SAFETY_GATES,
    build_manifest_template,
    render_procedure_json,
    render_procedure_markdown,
)


def test_render_procedure_markdown_contains_safety_gates_and_phases():
    rendered = render_procedure_markdown()

    assert "# Legacy Migration Operator Guide" in rendered
    assert "Read-only audit gate" in rendered
    assert "`00_preflight` Preflight" in rendered
    assert "`11_annotations` Annotations And Graph Details" in rendered
    assert "manuscripts_msdescarea" in rendered
    assert "Target-Only Current Data" in rendered
    assert "No operator-created helper or backup tables remain" in rendered
    assert "migrate_legacy_data" in rendered


def test_render_procedure_json_is_machine_readable():
    rendered = render_procedure_json()
    data = json.loads(rendered)

    assert data["procedure_version"] == "2026-10-20"
    assert data["phases"][0]["key"] == "00_preflight"
    manuscripts_phase = next(phase for phase in data["phases"] if phase["key"] == "05_manuscripts")
    assert "manuscripts_msdescarea" in manuscripts_phase["target_tables"]
    target_only_phase = next(phase for phase in data["phases"] if phase["key"] == "14_target_only")
    assert "common_appsettings" in target_only_phase["target_tables"]
    assert "common_sitelabel" in target_only_phase["target_tables"]
    assert "pages_page" not in target_only_phase["target_tables"]
    assert "publications_event" in target_only_phase["target_tables"]
    assert "publications_partner" in target_only_phase["target_tables"]
    pages_phase = next(phase for phase in data["phases"] if phase["key"] == "13_pages")
    assert pages_phase["target_tables"] == ["pages_menuheading", "pages_page", "common_appsettings"]
    assert any(gate["key"] == "audit_gate" for gate in data["safety_gates"])


def test_hand_descriptions_phase_follows_texts():
    keys = [phase.key for phase in MIGRATION_PHASES]
    phases = {phase.key: phase for phase in MIGRATION_PHASES}

    assert keys[keys.index("08_texts") + 1] == "09_hand_descriptions"
    assert "scribes_handdescription" not in phases["06_scribes_hands"].target_tables
    assert phases["09_hand_descriptions"].source_tables == ("digipal_handdescription", "digipal_hand", "digipal_source")
    assert phases["09_hand_descriptions"].target_tables == ("scribes_handdescription", "scribes_hand")
    assert any("internal_note" in line for line in phases["09_hand_descriptions"].importer_contract)
    assert "`09_hand_descriptions` Hand Descriptions And Notes" in render_procedure_markdown()


def test_manifest_template_tracks_every_phase_and_gate_policy():
    template = build_manifest_template()
    phase_keys = [phase["key"] for phase in template["phases"]]

    assert phase_keys == [phase.key for phase in MIGRATION_PHASES]
    assert template["approval"]["allow_non_empty_target"] is False
    assert template["legacy"]["database_url_env"] == "LEGACY_DATABASE_URL"
    assert len(SAFETY_GATES) >= 8


def test_procedure_cli_writes_guide_and_manifest(tmp_path):
    guide_path = tmp_path / "guide.md"
    manifest_path = tmp_path / "manifest.json"

    assert procedure_main(["--output", str(guide_path), "--manifest-template", str(manifest_path)]) == 0

    assert guide_path.read_text(encoding="utf-8").startswith("# Legacy Migration Operator Guide")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["phases"][0]["key"] == "00_preflight"


def test_every_importer_phase_has_a_procedure_phase_in_the_same_order():
    procedure_phases = [phase.key.split("_", 1)[1] for phase in MIGRATION_PHASES]

    # The publications procedure phase describes publication_tags, and core_vocabularies describes copyright_notices.
    expected = [phase for phase in PHASE_ORDER if phase not in {"publication_tags", "copyright_notices"}]
    assert [phase for phase in procedure_phases if phase in PHASE_ORDER] == expected


def test_the_dates_phase_contract_follows_scribes_and_hands():
    phases = {phase.key: phase for phase in MIGRATION_PHASES}

    assert [phase.key for phase in MIGRATION_PHASES].index("07_dates") == 7
    assert {"manuscripts_historicalitemprobabledate", "scribes_handprobabledate"} <= set(
        phases["07_dates"].target_tables
    )
    assert {"digipal_dateevidence", "digipal_historicalitemdate", "digipal_scribe"} <= set(
        phases["07_dates"].source_tables
    )
    assert any("stored" in rule for rule in phases["03_core_vocabularies"].importer_contract)
    assert any("dates phase" in rule for rule in phases["05_manuscripts"].importer_contract)


def test_the_texts_phase_contract_follows_the_dates_phase():
    keys = [phase.key for phase in MIGRATION_PHASES]
    texts = next(phase for phase in MIGRATION_PHASES if phase.key == "08_texts")

    assert keys.index("08_texts") == keys.index("07_dates") + 1
    assert set(texts.target_tables) >= {"manuscripts_text", "manuscripts_textitempart"}
    assert set(texts.source_tables) >= {"digipal_text", "digipal_textitempart"}


def test_the_texts_phase_contract_keeps_unread_text_dates_in_the_dating_notes():
    texts = next(phase for phase in MIGRATION_PHASES if phase.key == "08_texts")

    assert any('"Date in v2: <label>"' in rule and "dating notes" in rule for rule in texts.importer_contract)
