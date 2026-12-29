# SQLite history
Use one process per local database. Foreign keys, WAL and a five-second busy timeout apply to disk connections. Unix seconds are UTC. Local midnight uses APP_TIMEZONE. The legacy ISO created_at remains intact.

```mermaid
erDiagram
  vacancies ||--o| workflow : processing
  vacancies ||--o{ aliases : identifies
  vacancies ||--o{ letters : revisions
  vacancies ||--o| applications : tracks
  applications ||--o{ reservations : limits
  applications ||--o{ history : records
  letters |o--o| applications : selected
```

Back up before upgrading. src/db.py checks user_version and applies src/schema.sql under BEGIN IMMEDIATE. Unversioned databases upgrade via v2. src/migration_3.sql upgrades v2 to v3 under a separate transaction. Stop the older service before upgrading. Version 3 adds workflow generations, failure timestamps, source alias provenance and trigger guards for delivery and cancellation. Versions 0 and 2 were tested with representative data. Existing vacancy IDs, letters and statuses survive. Earlier development v1 gets reservations and updated deduplication. Newer unknown schemas fail closed. Legacy sent cards are not broadcast again. A failed legacy delivery with a letter requeues that revision.

Intake uses source identities, canonical platform links and conservative normalized company, title, location and body fingerprints. Conflicting authoritative IDs remain separate. Workflow JSON holds normalized source fields and evaluation. Conditional UPDATE RETURNING claims jobs. An edited observation increments the generation. Late worker results must match both generation and revision. A letter insert atomically invalidates approval and queues a card. Submission claims record a reservation before external I/O. Notification delivery is at least once across a crash. The state table stores channel checkpoints, source health, pause, digest and heartbeat. Usage counts provider attempts by local day.
