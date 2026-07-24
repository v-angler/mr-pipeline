"""MR input preparation helpers."""

from __future__ import annotations

from typing import Protocol

from .models import (
    GWASDataset,
    GWASSNPAssociation,
    MRHarmonizedSNP,
    MRInstrument,
)


class MRPreparationClient(Protocol):
    """Provider client methods needed for MR input preparation."""

    def fetch_top_hits(
        self,
        dataset_id: str,
        *,
        p_value_threshold: float = 5e-8,
        preclumped: bool = True,
        clump: bool = True,
        r2: float = 0.001,
        kb: int = 5000,
        population: str = "EUR",
        use_cache: bool = True,
    ) -> list[GWASSNPAssociation]:
        """Fetch top hits for one exposure GWAS dataset."""

    def clump_variants(
        self,
        variants: list[str],
        p_values: list[float],
        *,
        p_value_threshold: float = 5e-8,
        r2: float = 0.001,
        kb: int = 5000,
        population: str = "EUR",
        use_cache: bool = True,
    ) -> list[str]:
        """Return rsids retained by LD clumping."""

    def fetch_associations(
        self,
        variants: list[str],
        dataset_id: str,
        *,
        proxies: bool = False,
        population: str = "EUR",
        r2: float = 0.8,
        align_alleles: bool = True,
        palindromes: bool = True,
        maf_threshold: float = 0.3,
        use_cache: bool = True,
    ) -> list[GWASSNPAssociation]:
        """Fetch SNP associations for one outcome GWAS dataset."""


def fetch_exposure_instruments(
    *,
    mr_run_id: int,
    exposure_dataset: GWASDataset,
    client: MRPreparationClient,
    p_value_threshold: float = 5e-8,
    clump: bool = True,
    r2: float = 0.001,
    kb: int = 5000,
    population: str = "EUR",
    use_cache: bool = True,
) -> list[MRInstrument]:
    """Fetch exposure top hits and convert them to MR instruments."""
    associations = client.fetch_top_hits(
        exposure_dataset.provider_dataset_id,
        p_value_threshold=p_value_threshold,
        preclumped=clump,
        clump=clump,
        r2=r2,
        kb=kb,
        population=population,
        use_cache=use_cache,
    )
    clumping_status = "retained" if clump else "not_clumped"
    return [
        _instrument_from_association(
            association,
            mr_run_id=mr_run_id,
            clumping_status=clumping_status,
        )
        for association in associations
    ]


def clump_instruments(
    instruments: list[MRInstrument],
    *,
    client: MRPreparationClient,
    p_value_threshold: float = 5e-8,
    r2: float = 0.001,
    kb: int = 5000,
    population: str = "EUR",
    use_cache: bool = True,
) -> list[MRInstrument]:
    """Retain only instruments returned by provider-side LD clumping."""
    if not instruments:
        return []

    retained_snps = set(
        client.clump_variants(
            [instrument.snp for instrument in instruments],
            [instrument.p_value for instrument in instruments],
            p_value_threshold=p_value_threshold,
            r2=r2,
            kb=kb,
            population=population,
            use_cache=use_cache,
        )
    )
    retained = []
    for instrument in instruments:
        if instrument.snp in retained_snps:
            instrument.clumping_status = "retained"
            retained.append(instrument)
        else:
            instrument.clumping_status = "removed"
    return retained


def fetch_outcome_associations(
    *,
    outcome_dataset: GWASDataset,
    instruments: list[MRInstrument],
    client: MRPreparationClient,
    proxies: bool = False,
    population: str = "EUR",
    r2: float = 0.8,
    align_alleles: bool = True,
    palindromes: bool = True,
    maf_threshold: float = 0.3,
    use_cache: bool = True,
) -> list[GWASSNPAssociation]:
    """Fetch outcome associations for the exposure instrument SNPs."""
    return client.fetch_associations(
        [instrument.snp for instrument in instruments],
        outcome_dataset.provider_dataset_id,
        proxies=proxies,
        population=population,
        r2=r2,
        align_alleles=align_alleles,
        palindromes=palindromes,
        maf_threshold=maf_threshold,
        use_cache=use_cache,
    )


def harmonize_snp_associations(
    *,
    mr_run_id: int,
    instruments: list[MRInstrument],
    outcome_associations: list[GWASSNPAssociation],
    remove_palindromic: bool = True,
) -> list[MRHarmonizedSNP]:
    """Align exposure and outcome SNP effects to the exposure allele direction."""
    outcome_by_snp = {
        association.snp: association for association in outcome_associations
    }
    harmonized_snps = []

    for instrument in instruments:
        outcome = outcome_by_snp.get(instrument.snp)
        if outcome is None:
            harmonized_snps.append(
                _removed_harmonized_snp(
                    instrument,
                    mr_run_id=mr_run_id,
                    reason="missing_outcome_association",
                )
            )
            continue

        if remove_palindromic and _is_palindromic(
            instrument.effect_allele, instrument.other_allele
        ):
            harmonized_snps.append(
                _removed_harmonized_snp(
                    instrument,
                    mr_run_id=mr_run_id,
                    outcome=outcome,
                    reason="palindromic_alleles",
                )
            )
            continue

        allele_match = _allele_match_status(instrument, outcome)
        if allele_match == "same":
            outcome_beta = outcome.beta
            status = "retained"
            remove_reason = None
        elif allele_match == "flipped":
            outcome_beta = -outcome.beta
            status = "retained"
            remove_reason = None
        else:
            outcome_beta = outcome.beta
            status = "removed"
            remove_reason = "allele_mismatch"

        harmonized_snps.append(
            MRHarmonizedSNP(
                mr_run_id=mr_run_id,
                snp=instrument.snp,
                exposure_beta=instrument.beta,
                exposure_standard_error=instrument.standard_error,
                outcome_beta=outcome_beta,
                outcome_standard_error=outcome.standard_error,
                effect_allele=instrument.effect_allele,
                other_allele=instrument.other_allele,
                harmonization_status=status,
                exposure_effect_allele_frequency=instrument.effect_allele_frequency,
                outcome_effect_allele_frequency=outcome.effect_allele_frequency,
                remove_reason=remove_reason,
            )
        )

    return harmonized_snps


def retained_harmonized_snps(
    harmonized_snps: list[MRHarmonizedSNP],
) -> list[MRHarmonizedSNP]:
    """Return harmonized SNPs retained for MR estimation."""
    return [
        harmonized_snp
        for harmonized_snp in harmonized_snps
        if harmonized_snp.harmonization_status == "retained"
    ]


def _instrument_from_association(
    association: GWASSNPAssociation,
    *,
    mr_run_id: int,
    clumping_status: str,
) -> MRInstrument:
    return MRInstrument(
        mr_run_id=mr_run_id,
        snp=association.snp,
        effect_allele=association.effect_allele,
        other_allele=association.other_allele,
        beta=association.beta,
        standard_error=association.standard_error,
        p_value=association.p_value,
        effect_allele_frequency=association.effect_allele_frequency,
        clumping_status=clumping_status,
    )


def _removed_harmonized_snp(
    instrument: MRInstrument,
    *,
    mr_run_id: int,
    reason: str,
    outcome: GWASSNPAssociation | None = None,
) -> MRHarmonizedSNP:
    return MRHarmonizedSNP(
        mr_run_id=mr_run_id,
        snp=instrument.snp,
        exposure_beta=instrument.beta,
        exposure_standard_error=instrument.standard_error,
        outcome_beta=outcome.beta if outcome else 0.0,
        outcome_standard_error=outcome.standard_error if outcome else 0.0,
        effect_allele=instrument.effect_allele,
        other_allele=instrument.other_allele,
        harmonization_status="removed",
        exposure_effect_allele_frequency=instrument.effect_allele_frequency,
        outcome_effect_allele_frequency=(
            outcome.effect_allele_frequency if outcome is not None else None
        ),
        remove_reason=reason,
    )


def _allele_match_status(
    instrument: MRInstrument,
    outcome: GWASSNPAssociation,
) -> str:
    exposure_effect = instrument.effect_allele.upper()
    exposure_other = instrument.other_allele.upper()
    outcome_effect = outcome.effect_allele.upper()
    outcome_other = outcome.other_allele.upper()

    if exposure_effect == outcome_effect and exposure_other == outcome_other:
        return "same"
    if exposure_effect == outcome_other and exposure_other == outcome_effect:
        return "flipped"
    return "mismatch"


def _is_palindromic(effect_allele: str, other_allele: str) -> bool:
    pair = {effect_allele.upper(), other_allele.upper()}
    return pair in ({"A", "T"}, {"C", "G"})
