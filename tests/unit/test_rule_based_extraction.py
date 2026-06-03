from __future__ import annotations

from exposure_outcome.methods.rule_based import extract
from exposure_outcome.models import TextUnit


def test_rule_based_extracts_explicit_directional_relation():
    text = "Smoking increases lung cancer risk. Smoking and lung cancer risk were reviewed."
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)

    result = extract(
        [unit],
        config={
            "use_default_terms": False,
            "exposure_terms": ["Smoking"],
            "outcome_terms": ["lung cancer risk"],
        },
    )

    assert len(result.entities) == 2
    assert len(result.relations) == 1
    assert len(result.evidence) == 1
    assert result.relations[0].exposure.entity_text == "Smoking"
    assert result.relations[0].outcome.entity_text == "lung cancer risk"
    assert result.relations[0].effect_sign == "positive"
    assert result.evidence[0].evidence_text == "Smoking increases lung cancer risk."


def test_rule_based_skips_cooccurrence_without_directional_trigger():
    unit = TextUnit(
        literature_id=1,
        section_id=10,
        label="abstract",
        text="Smoking and lung cancer risk were reviewed together.",
    )

    result = extract(
        [unit],
        config={
            "use_default_terms": False,
            "exposure_terms": ["Smoking"],
            "outcome_terms": ["lung cancer risk"],
        },
    )

    assert result.entities == []
    assert result.relations == []
    assert result.evidence == []


def test_rule_based_preserves_offsets_for_entities_and_evidence():
    text = "  Alcohol consumption increases blood pressure.\n"
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)

    result = extract(
        [unit],
        config={
            "use_default_terms": False,
            "exposure_terms": ["Alcohol consumption"],
            "outcome_terms": ["blood pressure"],
        },
    )

    exposure = result.relations[0].exposure
    outcome = result.relations[0].outcome
    evidence = result.evidence[0]

    assert exposure.start_offset == text.index("Alcohol consumption")
    assert exposure.end_offset == exposure.start_offset + len("Alcohol consumption")
    assert outcome.start_offset == text.index("blood pressure")
    assert outcome.end_offset == outcome.start_offset + len("blood pressure")
    assert evidence.start_offset == text.index("Alcohol consumption")
    assert evidence.end_offset == text.index(".") + 1


def test_rule_based_marks_negative_effect_sign():
    unit = TextUnit(
        literature_id=1,
        section_id=10,
        label="abstract",
        text="Coffee consumption decreases fatigue.",
    )

    result = extract(
        [unit],
        config={
            "use_default_terms": False,
            "exposure_terms": ["Coffee consumption"],
            "outcome_terms": ["fatigue"],
        },
    )

    assert len(result.relations) == 1
    assert result.relations[0].effect_sign == "negative"


def test_rule_based_marks_plain_association_effect_sign_unknown():
    unit = TextUnit(
        literature_id=1,
        section_id=10,
        label="abstract",
        text="High LDL cholesterol is associated with coronary artery disease.",
    )

    result = extract(
        [unit],
        config={
            "use_default_terms": False,
            "exposure_terms": ["High LDL cholesterol"],
            "outcome_terms": ["coronary artery disease"],
        },
    )

    assert len(result.relations) == 1
    assert result.relations[0].effect_sign == "unknown"


def test_rule_based_default_terms_cover_example_probiotic_statement():
    text = (
        "Probiotic and prebiotic interventions, such as Lactobacillus fermentum GR-3, "
        "effectively improve uric acid dysregulation via the gut-kidney and gut-liver axes."
    )
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)

    result = extract([unit])

    relation_pairs = {
        (relation.exposure.entity_text.lower(), relation.outcome.entity_text.lower())
        for relation in result.relations
    }
    assert ("lactobacillus fermentum gr-3", "uric acid dysregulation") in relation_pairs
    assert {
        relation.effect_sign
        for relation in result.relations
        if relation.outcome.entity_text.lower() == "uric acid dysregulation"
    } == {"negative"}
