# Relationships

Open Markdown preview or a Mermaid-capable viewer. Each edge describes one parent and its possible children. The schema reference specifies composite keys and optional actors.

```mermaid
erDiagram
    organizations ||--o{ memberships : contains
    profiles ||--o{ memberships : joins
    organizations ||--o{ documents : owns
    memberships ||--o{ documents : uploads
    documents ||--o{ document_versions : versions
    document_versions ||--o{ document_chunks : splits
    documents ||--o{ document_permissions : grants
    memberships ||--o{ document_permissions : receives
    document_versions ||--o{ ingestion_jobs : processes
    memberships ||--o{ conversations : owns
    conversations ||--o{ messages : contains
    messages ||--o{ citations : supports
    document_chunks o|--o{ citations : references
    organizations ||--o{ audit_logs : records
    memberships o|--o{ audit_logs : acts
    messages ||--o{ feedback : receives
    memberships ||--o{ feedback : rates
```

A profile can be a KB admin in one organization and an employee in another. Grants refer to that organization's membership. A web citation has no chunk. An automated audit event can omit its actor. In Phase 4, profile IDs correspond to Supabase Auth user IDs. No changes to managed tables.

[Schema reference](03-schema-reference.md) · [PostgreSQL foreign keys](https://www.postgresql.org/docs/current/ddl-constraints.html)
