from __future__ import annotations

from mr_analysis.models import GWASDataset, GWASSNPAssociation, MRInstrument
from mr_analysis.preparation import (
    clump_instruments,
    fetch_exposure_instruments,
    fetch_outcome_associations,
    harmonize_snp_associations,
    retained_harmonized_snps,
)


def test_fetch_exposure_instruments_converts_top_hits():
    client = FakePreparationClient(
        top_hits=[_association("ieu-a-2", "rs1", "A", "G", beta=0.1, se=0.02, p=1e-8)]
    )

    instruments = fetch_exposure_instruments(
        mr_run_id=3,
        exposure_dataset=GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-a-2",
            trait_name="Body mass index",
        ),
        client=client,
        clump=True,
    )

    assert len(instruments) == 1
    assert instruments[0].mr_run_id == 3
    assert instruments[0].snp == "rs1"
    assert instruments[0].clumping_status == "retained"
    assert client.top_hit_dataset_id == "ieu-a-2"


def test_clump_instruments_returns_retained_snps_and_marks_removed():
    instruments = [
        _instrument("rs1", p=1e-8),
        _instrument("rs2", p=1e-7),
    ]
    client = FakePreparationClient(clumped_rsids=["rs1"])

    retained = clump_instruments(instruments, client=client)

    assert [instrument.snp for instrument in retained] == ["rs1"]
    assert instruments[0].clumping_status == "retained"
    assert instruments[1].clumping_status == "removed"


def test_fetch_outcome_associations_uses_instrument_snps():
    client = FakePreparationClient(
        associations=[
            _association("ieu-b-1", "rs1", "G", "A", beta=-0.2, se=0.05, p=0.001)
        ]
    )

    associations = fetch_outcome_associations(
        outcome_dataset=GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-b-1",
            trait_name="Urate",
        ),
        instruments=[_instrument("rs1")],
        client=client,
    )

    assert associations[0].snp == "rs1"
    assert client.association_variants == ["rs1"]
    assert client.association_dataset_id == "ieu-b-1"


def test_harmonize_snp_associations_flips_outcome_beta_when_alleles_are_reversed():
    instruments = [
        _instrument("rs1", effect_allele="A", other_allele="G", beta=0.1),
        _instrument("rs2", effect_allele="C", other_allele="T", beta=0.2),
        _instrument("rs3", effect_allele="A", other_allele="T", beta=0.3),
    ]
    outcome_associations = [
        _association("ieu-b-1", "rs1", "G", "A", beta=-0.2, se=0.05, p=0.001),
        _association("ieu-b-1", "rs2", "C", "T", beta=0.4, se=0.06, p=0.002),
        _association("ieu-b-1", "rs3", "A", "T", beta=0.5, se=0.07, p=0.003),
    ]

    harmonized = harmonize_snp_associations(
        mr_run_id=5,
        instruments=instruments,
        outcome_associations=outcome_associations,
        remove_palindromic=True,
    )

    assert harmonized[0].snp == "rs1"
    assert harmonized[0].outcome_beta == 0.2
    assert harmonized[0].harmonization_status == "retained"
    assert harmonized[1].outcome_beta == 0.4
    assert harmonized[1].harmonization_status == "retained"
    assert harmonized[2].harmonization_status == "removed"
    assert harmonized[2].remove_reason == "palindromic_alleles"
    assert [snp.snp for snp in retained_harmonized_snps(harmonized)] == ["rs1", "rs2"]


class FakePreparationClient:
    def __init__(
        self,
        *,
        top_hits=None,
        associations=None,
        clumped_rsids=None,
    ):
        self.top_hits = top_hits or []
        self.associations = associations or []
        self.clumped_rsids = clumped_rsids or []
        self.top_hit_dataset_id = None
        self.association_variants = None
        self.association_dataset_id = None

    def fetch_top_hits(self, dataset_id, **kwargs):
        self.top_hit_dataset_id = dataset_id
        return self.top_hits

    def clump_variants(self, variants, p_values, **kwargs):
        return self.clumped_rsids

    def fetch_associations(self, variants, dataset_id, **kwargs):
        self.association_variants = variants
        self.association_dataset_id = dataset_id
        return self.associations


def _instrument(
    snp: str,
    *,
    effect_allele: str = "A",
    other_allele: str = "G",
    beta: float = 0.1,
    se: float = 0.02,
    p: float = 1e-8,
) -> MRInstrument:
    return MRInstrument(
        mr_run_id=1,
        snp=snp,
        effect_allele=effect_allele,
        other_allele=other_allele,
        beta=beta,
        standard_error=se,
        p_value=p,
    )


def _association(
    provider_dataset_id: str,
    snp: str,
    effect_allele: str,
    other_allele: str,
    *,
    beta: float,
    se: float,
    p: float,
) -> GWASSNPAssociation:
    return GWASSNPAssociation(
        provider_dataset_id=provider_dataset_id,
        snp=snp,
        effect_allele=effect_allele,
        other_allele=other_allele,
        beta=beta,
        standard_error=se,
        p_value=p,
    )
