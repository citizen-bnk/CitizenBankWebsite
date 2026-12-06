-- Permit curated OneDrive records alongside Google Drive records.
-- A OneDrive record stays in review until its read-only investor access is verified.
ALTER TABLE data_room_documents DROP CONSTRAINT IF EXISTS data_room_documents_file_url_check;
ALTER TABLE data_room_documents ADD CONSTRAINT data_room_documents_file_url_check
  CHECK (file_url ~ '^https://((drive|docs)[.]google[.]com/|([a-z0-9-]+[.])?sharepoint[.]com/|onedrive[.]live[.]com/|1drv[.]ms/)');
