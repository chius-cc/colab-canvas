-- LoRA preview images and pre-cache status. Existing rows keep working with no preview.

ALTER TABLE loras ADD COLUMN preview_path TEXT;
ALTER TABLE loras ADD COLUMN preview_content_type TEXT;
ALTER TABLE loras ADD COLUMN precache INTEGER NOT NULL DEFAULT 0;
ALTER TABLE loras ADD COLUMN cache_status TEXT NOT NULL DEFAULT 'none';
ALTER TABLE loras ADD COLUMN cached_at TEXT;
ALTER TABLE loras ADD COLUMN cache_error TEXT;
