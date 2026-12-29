# Decisions
- Retain SQLite and one active worker process. Startup takes ownership of unfinished jobs. Concurrent process replicas could prematurely recover active jobs.
- Treat API denial as a stop signal. Keep offline HTML parser fixtures. Remove browser login and submission because permissions and reliable confirmation could not be established.
- Use constrained model selection and local prose. This reduces variation but never forwards a resume, raw posting or arbitrary model text. Request limits bound calls. Configure provider billing limits independently.
- Retain legacy status values for older queries. Queue state and application history are authoritative for retries and submission.
