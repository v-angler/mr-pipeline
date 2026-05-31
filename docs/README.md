# Documentation Notes

This directory contains project planning documents and UML-style diagrams for the
MR pipeline.

## Diagram Files

- `getting_started.md`: local setup, NCBI configuration, literature retrieval,
  and Datasette database browsing.
- `uml/use_case_diagram.puml`: project-level use case diagram.
- `uml/biomedical_literature_activity.puml`: activity diagram for biomedical
  literature mining.
- `uml/biomedical_literature_component.puml`: component diagram for the
  biomedical literature mining notebook and `src/lit_mining` modules.
- `uml/biomedical_literature_er.puml`: Crow's Foot ER diagram for the
  biomedical literature SQLite schema.

## ER Diagram Conventions

The ER diagrams use a Crow's Foot style in PlantUML.

- Fields above `--` are table identifiers, usually primary keys.
- `<<PK>>` marks a primary key.
- `<<FK>>` marks a foreign key.
- `<<UNIQUE>>` marks a unique field.
- `<<INDEX>>` marks a field that participates in an index.
- `*` marks fields that are unique in this project's ER diagrams, including
  primary keys.
- `UNIQUE(a, b)` marks a composite unique constraint.
- Fields without `*` may still have other constraints if explicitly marked.

Example:

```plantuml
entity "literature_records" as literature_records {
  * id : INTEGER <<PK>>
  --
  * pmid : TEXT <<UNIQUE>>
  * pmcid : TEXT <<UNIQUE>>
  title : TEXT
}
```

In this convention, `id` is the primary key, while `pmid` and `pmcid` are unique
fields.

## Biomedical Literature Storage Notes

`literature_records` stores article-level metadata. Full text is not stored as a
single article-level column. When PMC full text is available, parsed body
sections are stored in `literature_sections` and can be joined or concatenated
when needed.

`pmcid` is optional because not every PubMed article has open-access PMC full
text.

`authors.orcid` is the only strong author deduplication key. Author names are
kept for display and search, but names alone are not used to merge author rows
because common names, transliteration differences, initials, and name-order
variation can otherwise incorrectly combine distinct people.
