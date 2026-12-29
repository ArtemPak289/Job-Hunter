BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS workflow(
 id INTEGER PRIMARY KEY REFERENCES vacancies ON DELETE CASCADE,
 raw TEXT NOT NULL, canonical TEXT, fingerprint TEXT,
 phase TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
 evaluation TEXT, evaluated REAL, latency REAL,
 delivery TEXT DEFAULT 'idle', tries INTEGER DEFAULT 0, retry REAL DEFAULT 0,
 error TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS canonical_url ON workflow(canonical);
CREATE INDEX IF NOT EXISTS content ON workflow(fingerprint);
CREATE INDEX IF NOT EXISTS processing ON workflow(phase,due);
CREATE INDEX IF NOT EXISTS notifications ON workflow(delivery,retry);
CREATE TABLE IF NOT EXISTS aliases(source TEXT, external TEXT,id INTEGER REFERENCES vacancies ON DELETE CASCADE,PRIMARY KEY(source,external));
CREATE TABLE IF NOT EXISTS letters(
 id INTEGER REFERENCES vacancies, revision INTEGER, content TEXT, language TEXT,
 provider TEXT, model TEXT, prompt TEXT, profile TEXT, created REAL DEFAULT(unixepoch()),
 approved INTEGER DEFAULT 0, PRIMARY KEY(id,revision));
CREATE TABLE IF NOT EXISTS applications(
 id INTEGER PRIMARY KEY REFERENCES vacancies, identity TEXT UNIQUE NOT NULL DEFAULT(hex(randomblob(16))),
 status TEXT DEFAULT 'PENDING_APPROVAL', revision INTEGER, resume TEXT, method TEXT DEFAULT 'manual',
 approved REAL, submitted REAL, confirmation TEXT, error TEXT, attempts INTEGER DEFAULT 0,
 stage TEXT, FOREIGN KEY(id,revision) REFERENCES letters);
CREATE TABLE IF NOT EXISTS reservations(id INTEGER REFERENCES applications,at REAL DEFAULT(unixepoch()));
CREATE INDEX IF NOT EXISTS daily ON reservations(at);
CREATE TRIGGER IF NOT EXISTS reserve AFTER UPDATE OF status ON applications
WHEN NEW.status IN ('SUBMITTING','REQUIRES_MANUAL_ACTION') AND OLD.status='APPROVED'
BEGIN INSERT INTO reservations(id) VALUES(NEW.id); END;
CREATE TABLE IF NOT EXISTS history(id INTEGER REFERENCES applications,status TEXT, at REAL DEFAULT(unixepoch()));
CREATE TRIGGER IF NOT EXISTS track AFTER UPDATE ON applications WHEN OLD.status!=NEW.status OR OLD.stage IS NOT NEW.stage
BEGIN INSERT INTO history VALUES(NEW.id,coalesce(NEW.stage,NEW.status),unixepoch()); END;
CREATE TRIGGER IF NOT EXISTS revision AFTER INSERT ON letters BEGIN
 UPDATE vacancies SET cover_letter=NEW.content WHERE id=NEW.id;
 UPDATE letters SET approved=0 WHERE id=NEW.id AND revision<NEW.revision;
 INSERT INTO applications(id,revision) VALUES(NEW.id,NEW.revision)
 ON CONFLICT(id) DO UPDATE SET revision=NEW.revision,status='PENDING_APPROVAL',approved=NULL,resume=NULL;
 UPDATE workflow SET delivery='pending',tries=0,retry=0,phase='done' WHERE id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS approval AFTER UPDATE OF approved ON applications BEGIN
 UPDATE letters SET approved=NEW.approved IS NOT NULL WHERE id=NEW.id AND revision=NEW.revision;
END;
CREATE TABLE IF NOT EXISTS state(name TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY,requests INTEGER);
CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY,result TEXT);
INSERT OR IGNORE INTO applications(id,status,method) SELECT id,'ALREADY_APPLIED','legacy' FROM vacancies WHERE status='applied';
CREATE VIEW IF NOT EXISTS intake AS SELECT raw,canonical,fingerprint FROM workflow;
CREATE TRIGGER IF NOT EXISTS ingest INSTEAD OF INSERT ON intake BEGIN
 INSERT OR IGNORE INTO vacancies(source,external_id,title,company,salary,url,raw_text,has_test)
 SELECT NEW.raw->>'source',NEW.raw->>'external_id',NEW.raw->>'title',NEW.raw->>'company',
 NEW.raw->>'salary',NEW.raw->>'url',NEW.raw->>'raw_text',NEW.raw->>'has_test'
 WHERE NOT EXISTS(SELECT 1 FROM workflow WHERE canonical=NEW.canonical OR (fingerprint=NEW.fingerprint AND raw->>'source'!=NEW.raw->>'source' AND (canonical IS NULL OR NEW.canonical IS NULL OR canonical LIKE 'https://t.me/%' OR NEW.canonical LIKE 'https://t.me/%')))
 AND NOT EXISTS(SELECT 1 FROM aliases WHERE source=NEW.raw->>'source' AND external=NEW.raw->>'external_id');
 INSERT OR IGNORE INTO workflow(id,raw,canonical,fingerprint)
 SELECT id,NEW.raw,NEW.canonical,NEW.fingerprint FROM vacancies WHERE source=NEW.raw->>'source' AND external_id=NEW.raw->>'external_id' AND status NOT IN ('applied','skipped');
 INSERT OR IGNORE INTO aliases SELECT NEW.raw->>'source',NEW.raw->>'external_id',id FROM workflow
 WHERE canonical=NEW.canonical OR (fingerprint=NEW.fingerprint AND raw->>'source'!=NEW.raw->>'source' AND (canonical IS NULL OR NEW.canonical IS NULL OR canonical LIKE 'https://t.me/%' OR NEW.canonical LIKE 'https://t.me/%')) OR (raw->>'source'=NEW.raw->>'source' AND raw->>'external_id'=NEW.raw->>'external_id')
 ORDER BY canonical=NEW.canonical DESC LIMIT 1;
END;

CREATE TRIGGER IF NOT EXISTS invalidate AFTER UPDATE OF phase ON workflow
WHEN NEW.phase IN ('pending','filtered') AND OLD.phase='done'
BEGIN
 UPDATE applications SET status=CASE WHEN NEW.phase='filtered' THEN 'CANCELLED' ELSE 'PENDING_APPROVAL' END,
 approved=NULL WHERE id=NEW.id AND status IN ('APPROVED','PENDING_APPROVAL');
END;
