-- Record when a job first occupies GPU time so CU estimates can exclude queue wait.

ALTER TABLE jobs ADD COLUMN started_at TEXT;
