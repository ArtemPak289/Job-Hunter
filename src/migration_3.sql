BEGIN IMMEDIATE;
ALTER TABLE workflow ADD COLUMN generation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE workflow ADD COLUMN failed_at REAL;
ALTER TABLE aliases ADD COLUMN original_url TEXT;
ALTER TABLE aliases ADD COLUMN discovered REAL;
UPDATE aliases SET original_url=(SELECT url FROM vacancies v
 WHERE v.id=aliases.id AND v.source=aliases.source AND v.external_id=aliases.external);
CREATE INDEX alias_identity ON aliases(id);
CREATE INDEX history_by_job ON history(id,status,at);
CREATE INDEX application_status ON applications(status,submitted);
CREATE INDEX letter_dates ON letters(created);

-- Preserve old approvals in history, never on a cancelled or superseded draft.
DROP TRIGGER IF EXISTS invalidate;
CREATE TRIGGER invalidate AFTER UPDATE OF phase ON workflow
WHEN NEW.phase IN ('pending','filtered') AND OLD.phase!='legacy'
BEGIN
 UPDATE applications SET status=CASE WHEN NEW.phase='filtered' THEN 'CANCELLED' ELSE 'PENDING_APPROVAL' END,
 approved=NULL WHERE id=NEW.id AND status IN ('APPROVED','PENDING_APPROVAL');
 UPDATE applications SET approved=NULL WHERE id=NEW.id AND status='REQUIRES_MANUAL_ACTION';
END;
CREATE TRIGGER stop_delivery AFTER UPDATE OF status ON vacancies
WHEN NEW.status IN ('skipped','applied')
BEGIN
 UPDATE workflow SET delivery='idle' WHERE id=NEW.id;
 UPDATE applications SET status='PENDING_APPROVAL',approved=NULL
 WHERE id=NEW.id AND status='APPROVED';
END;
CREATE TRIGGER on_cancel AFTER UPDATE OF status ON applications
WHEN NEW.status='CANCELLED'
BEGIN
 UPDATE workflow SET delivery='idle' WHERE id=NEW.id;
END;
UPDATE applications SET approved=NULL WHERE status='CANCELLED';
UPDATE workflow SET delivery='idle' WHERE id IN (SELECT id FROM vacancies WHERE status IN ('skipped','applied'));
CREATE TRIGGER failure_time AFTER UPDATE OF phase,delivery ON workflow
WHEN NEW.delivery='failed' OR NEW.phase='failed'
BEGIN UPDATE workflow SET failed_at=unixepoch() WHERE id=NEW.id; END;

-- Exact aliases win. Fall back to a unique cross-source fingerprint only when
-- the sources don't present different authoritative job identifiers.
DROP TRIGGER ingest;
CREATE TRIGGER ingest INSTEAD OF INSERT ON intake BEGIN
 INSERT OR IGNORE INTO aliases(source,external,id,original_url,discovered)
 SELECT NEW.raw->>'source',NEW.raw->>'external_id',id,NEW.raw->>'url',unixepoch()
 FROM workflow WHERE canonical=NEW.canonical;
 INSERT OR IGNORE INTO aliases(source,external,id,original_url,discovered)
 SELECT NEW.raw->>'source',NEW.raw->>'external_id',min(id),NEW.raw->>'url',unixepoch()
 FROM workflow w WHERE fingerprint=NEW.fingerprint
 AND (canonical IS NULL OR NEW.canonical IS NULL OR canonical LIKE 'https://t.me/%' OR NEW.canonical LIKE 'https://t.me/%')
 AND NOT EXISTS(SELECT 1 FROM aliases a WHERE a.id=w.id AND a.source=NEW.raw->>'source')
 HAVING count(*)=1;
 INSERT OR IGNORE INTO vacancies(source,external_id,title,company,salary,url,raw_text,has_test)
 SELECT NEW.raw->>'source',NEW.raw->>'external_id',NEW.raw->>'title',NEW.raw->>'company',
 NEW.raw->>'salary',NEW.raw->>'url',NEW.raw->>'raw_text',NEW.raw->>'has_test'
 WHERE NOT EXISTS(SELECT 1 FROM aliases WHERE source=NEW.raw->>'source' AND external=NEW.raw->>'external_id');
 INSERT OR IGNORE INTO workflow(id,raw,canonical,fingerprint)
 SELECT id,NEW.raw,NEW.canonical,NEW.fingerprint FROM vacancies
 WHERE source=NEW.raw->>'source' AND external_id=NEW.raw->>'external_id' AND status NOT IN ('applied','skipped');
 INSERT OR IGNORE INTO aliases(source,external,id,original_url,discovered)
 SELECT NEW.raw->>'source',NEW.raw->>'external_id',id,NEW.raw->>'url',unixepoch()
 FROM vacancies WHERE source=NEW.raw->>'source' AND external_id=NEW.raw->>'external_id';
END;
-- Keep the legacy projection synchronized in the same statement as the claim.
CREATE TRIGGER refresh_vacancy AFTER UPDATE OF generation ON workflow
WHEN NEW.phase='pending'
BEGIN
 UPDATE vacancies SET title=NEW.raw->>'title',company=NEW.raw->>'company',
 raw_text=NEW.raw->>'raw_text',salary=NEW.raw->>'salary',has_test=NEW.raw->>'has_test'
 WHERE id=NEW.id;
END;
CREATE TRIGGER project_delivery AFTER UPDATE OF delivery ON workflow
BEGIN
 UPDATE vacancies SET status='send_failed' WHERE id=NEW.id AND status='new'
 AND OLD.delivery='sending' AND NEW.delivery IN ('pending','failed') AND NEW.error IS NOT NULL;
 UPDATE vacancies SET status='new' WHERE id=NEW.id AND status='send_failed' AND NEW.delivery='sent';
END;
PRAGMA user_version=3;
COMMIT;
