# Architecture
One asyncio process owns one SQLite database. Main supervises independent polling loops and a durable worker. The bot and pipeline share Applications. Source adapters normalize RawVacancy and await enqueue before acknowledging work. The worker drains bounded batches of 25 with three preparation slots and serialized card delivery. A file lock prevents competing service instances from taking ownership during recovery. Additional public feeds should implement Source.poll_once, use verified URLs and register an interval and shutdown handler in main.

```mermaid
flowchart LR
  HH[HH API] --> P[Pipeline]
  TG[Read-only Telethon] --> P
  Mail[Local alerts] --> P
  P <--> DB[(SQLite)]
  P --> G[Evidence selector and templates]
  DB <--> B[Owner bot]
  B --> A[Applications]
  A --> DB
  A --> M[Manual handoff]
```

```mermaid
flowchart TD
  Normalize --> Intake[Atomic intake and aliases]
  Intake --> Claim
  Claim --> Rank
  Rank --> Filtered
  Rank --> Letter
  Letter --> Outbox
  Outbox --> Card
  Card --> Approval
  Card --> Revision
  Revision --> Outbox
```

The YAML filter handles hard exclusions. Configured weights score stack, seniority, geography, role and skill overlap. Unknown eligibility adds a review warning. Alignment below 60 remains searchable. Missing profile triggers manual review without skill claims. Templates use an allowlist of technology names found in the profile. External providers may narrow that list. A cache key includes profile and input content, model, prompt version and length setting.

```mermaid
stateDiagram-v2
  [*] --> PENDING_APPROVAL
  PENDING_APPROVAL --> APPROVED
  APPROVED --> PENDING_APPROVAL: revision
  APPROVED --> REQUIRES_MANUAL_ACTION
  REQUIRES_MANUAL_ACTION --> SUBMITTED: owner confirms
  APPROVED --> SUBMITTING: injected test connector
  SUBMITTING --> UNKNOWN: interrupted or unconfirmed
  UNKNOWN --> SUBMITTED: owner reconciles
  UNKNOWN --> FAILED: owner verifies nothing was sent
  SUBMITTING --> SUBMITTED: verified receipt
  PENDING_APPROVAL --> CANCELLED
  APPROVED --> CANCELLED
  REQUIRES_MANUAL_ACTION --> CANCELLED
```

The production entry point supplies no submitting connector. Legacy applied entries map to ALREADY_APPLIED. Recruitment stages are owner updates stored separately.
