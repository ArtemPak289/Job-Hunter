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
  Card --> Original[Owner opens source and applies manually]
  Original --> Tracker[Owner confirms outcome]
  Card --> Revision
  Revision --> Outbox
```

The YAML filter handles hard exclusions. Configured weights score stack, seniority, geography, role and skill overlap. Unknown eligibility adds a review warning. The active feed and search require 60 points, a current draft and no skip. Older records remain available by ID. Missing profile triggers manual review without skill claims. Templates use an allowlist of technology names found in the profile. External providers may narrow that list. A cache key includes profile and input content, model, prompt version and length setting.

```mermaid
stateDiagram-v2
  [*] --> PENDING_APPROVAL
  PENDING_APPROVAL --> SUBMITTED: owner confirms manual submission
  PENDING_APPROVAL --> APPROVED: legacy handoff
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
