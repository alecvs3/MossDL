CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, source_url TEXT NOT NULL, destination TEXT NOT NULL,
  display_name TEXT, password_ref TEXT, provider TEXT, state TEXT NOT NULL,
  size INTEGER, completed_bytes INTEGER NOT NULL DEFAULT 0, error TEXT,
  retry_count INTEGER NOT NULL DEFAULT 0, resolved_json TEXT NOT NULL DEFAULT '[]', route_profile_id TEXT,
  alternates_json TEXT NOT NULL DEFAULT '[]', priority INTEGER NOT NULL DEFAULT 0,
  queue_id TEXT NOT NULL DEFAULT 'default', queue_order INTEGER NOT NULL DEFAULT 0,
  scheduled_at REAL, paused_reason TEXT, category TEXT, duplicate_strategy TEXT NOT NULL DEFAULT 'skip',
  source_fingerprint TEXT, finished_at REAL, user_action TEXT, user_challenge_json TEXT NOT NULL DEFAULT '{}',
  request_headers_json TEXT NOT NULL DEFAULT '{}', referrer TEXT, browser_context_json TEXT NOT NULL DEFAULT '{}',
  selection_json TEXT NOT NULL DEFAULT 'null',
  account_ref TEXT, revision INTEGER NOT NULL DEFAULT 0, lease_id TEXT,
  heartbeat_at REAL, recovery_reason TEXT, integrity_json TEXT NOT NULL DEFAULT '{}',
  folder_path TEXT, speed_bytes_per_second REAL NOT NULL DEFAULT 0,
  average_speed_bytes_per_second REAL NOT NULL DEFAULT 0, eta_seconds REAL,
  backend TEXT, attempt_count INTEGER NOT NULL DEFAULT 0, started_at REAL,
  telemetry_updated_at REAL, integrity_state TEXT NOT NULL DEFAULT 'unverified',
  package_key TEXT, package_part_number INTEGER, package_part_count INTEGER,
  package_leader_id TEXT,
  created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)), updated_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
  stage TEXT, stage_detail_json TEXT NOT NULL DEFAULT '{}', stage_entered_at REAL, stage_history_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS task_transitions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
  from_state TEXT, to_state TEXT NOT NULL, event_type TEXT NOT NULL, reason TEXT,
  created_at REAL NOT NULL, FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS queues (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  paused INTEGER NOT NULL DEFAULT 0, max_active INTEGER, start_hour INTEGER, end_hour INTEGER,
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS task_items (
  task_id TEXT NOT NULL, item_id TEXT NOT NULL, item_index INTEGER NOT NULL,
  source_url TEXT NOT NULL, display_name TEXT NOT NULL, relative_path TEXT NOT NULL,
  size INTEGER, completed_bytes INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'queued',
  checksum TEXT, metadata_json TEXT NOT NULL DEFAULT '{}', updated_at REAL NOT NULL,
  PRIMARY KEY(task_id, item_id), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_plans (
  task_id TEXT PRIMARY KEY, provider TEXT, destination TEXT NOT NULL,
  expected_bytes INTEGER NOT NULL DEFAULT 0, policy_json TEXT NOT NULL,
  credentials_ref TEXT, plan_json TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS segments (
  task_id TEXT NOT NULL, item_index INTEGER NOT NULL, segment_index INTEGER NOT NULL,
  start_byte INTEGER NOT NULL, end_byte INTEGER, completed INTEGER NOT NULL DEFAULT 0,
  completed_bytes INTEGER NOT NULL DEFAULT 0, validator TEXT,
  state TEXT NOT NULL DEFAULT 'queued', updated_at REAL NOT NULL,
  PRIMARY KEY(task_id, item_index, segment_index), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS transfer_leases (
  lease_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, host TEXT NOT NULL, provider TEXT NOT NULL,
  account_ref TEXT, segment_count INTEGER NOT NULL DEFAULT 0, expires_at REAL NOT NULL,
  released_at REAL, created_at REAL NOT NULL, FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS retry_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, item_index INTEGER,
  category TEXT NOT NULL, status_code INTEGER, delay_seconds REAL NOT NULL DEFAULT 0,
  error TEXT, created_at REAL NOT NULL, FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_files (
  task_id TEXT NOT NULL, path TEXT NOT NULL, created INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(task_id, path), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS archive_jobs (
  id TEXT PRIMARY KEY, task_id TEXT, input_path TEXT NOT NULL, output_directory TEXT NOT NULL,
  format TEXT, password_ref TEXT, policy_json TEXT NOT NULL, state TEXT NOT NULL,
  progress_bytes INTEGER NOT NULL DEFAULT 0, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  package_key TEXT, operation TEXT NOT NULL DEFAULT 'join_verify', part_manifest_json TEXT NOT NULL DEFAULT '[]',
  expected_size INTEGER, observed_size INTEGER, expected_digest TEXT, observed_digest TEXT,
  attempt INTEGER NOT NULL DEFAULT 0, recovery_reason TEXT, revision INTEGER NOT NULL DEFAULT 0,
  staging_path TEXT
);

CREATE TABLE IF NOT EXISTS event_outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL, task_id TEXT,
  payload_json TEXT NOT NULL, dedupe_key TEXT UNIQUE, created_at REAL NOT NULL, published_at REAL
);

CREATE TABLE IF NOT EXISTS quota_usage (
  usage_day TEXT PRIMARY KEY, bytes_reserved INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_attempts (
  task_id TEXT NOT NULL, source_fingerprint TEXT NOT NULL, provider_id TEXT NOT NULL,
  route_profile_id TEXT NOT NULL, outcome TEXT NOT NULL, status_code INTEGER,
  retry_after REAL, started_at REAL NOT NULL, ended_at REAL, error TEXT,
  PRIMARY KEY(task_id, source_fingerprint, provider_id, route_profile_id),
  FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS route_profiles (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, endpoint TEXT, credential_ref TEXT,
  region TEXT, healthcheck_url TEXT, enabled INTEGER NOT NULL DEFAULT 1, config_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS route_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile_id TEXT NOT NULL,
  outcome TEXT NOT NULL, reason TEXT, started_at REAL NOT NULL, ended_at REAL,
  FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS file_hashes (
  task_id TEXT NOT NULL, item_id TEXT NOT NULL, algorithm TEXT NOT NULL, digest TEXT NOT NULL,
  path TEXT NOT NULL, created_at REAL NOT NULL,
  PRIMARY KEY(task_id, item_id, algorithm), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plugin_health (
  plugin_id TEXT PRIMARY KEY, version TEXT, enabled INTEGER NOT NULL DEFAULT 1,
  quarantined INTEGER NOT NULL DEFAULT 0, failure_count INTEGER NOT NULL DEFAULT 0,
  last_error TEXT, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_accounts (
  id TEXT PRIMARY KEY, provider_id TEXT NOT NULL, label TEXT NOT NULL,
  credential_ref TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'unknown', expires_at REAL, quota_bytes INTEGER,
  used_bytes INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at REAL NOT NULL,
  config_json TEXT NOT NULL DEFAULT '{}', account_type TEXT NOT NULL DEFAULT 'credential',
  last_checked_at REAL, quota_reset_at REAL, health_json TEXT NOT NULL DEFAULT '{}',
  refresh_state TEXT NOT NULL DEFAULT 'unknown', scope_json TEXT NOT NULL DEFAULT '[]',
  quarantine_until REAL, priority INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS link_grabber (
  id TEXT PRIMARY KEY, url TEXT NOT NULL, normalized_url TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'clipboard', source_context TEXT,
  state TEXT NOT NULL DEFAULT 'pending', provider_id TEXT,
  title TEXT, error TEXT, selected INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(normalized_url)
);

CREATE TABLE IF NOT EXISTS capture_batches (
  batch_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, protocol_version TEXT NOT NULL,
  extension_origin TEXT NOT NULL, page_origin TEXT NOT NULL, page_url TEXT,
  session_ref TEXT, candidates_json TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'pending',
  acknowledged INTEGER NOT NULL DEFAULT 0, imported_task_ids_json TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS bandwidth_profiles (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'global',
  scope_key TEXT, rate_bytes_per_second INTEGER NOT NULL DEFAULT 0,
  windows_json TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL DEFAULT 1,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_sinks (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, endpoint TEXT NOT NULL,
  credential_ref TEXT, enabled INTEGER NOT NULL DEFAULT 1,
  event_types_json TEXT NOT NULL DEFAULT '[]', updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS event_deliveries (
  event_id INTEGER NOT NULL, sink_id TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'pending', last_error TEXT, delivered_at REAL,
  PRIMARY KEY(event_id, sink_id), FOREIGN KEY(event_id) REFERENCES event_outbox(id) ON DELETE CASCADE,
  FOREIGN KEY(sink_id) REFERENCES notification_sinks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shortlink_chains (
  task_id TEXT NOT NULL, hop INTEGER NOT NULL, url_hash TEXT NOT NULL, host TEXT NOT NULL,
  provider TEXT, state TEXT NOT NULL, error TEXT, updated_at REAL NOT NULL,
  PRIMARY KEY(task_id, hop), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS diagnostic_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, level TEXT NOT NULL,
  stage TEXT NOT NULL, message TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL, FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS download_history (
  task_id TEXT PRIMARY KEY, finished_at REAL NOT NULL, record_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS captcha_challenges (
  id TEXT PRIMARY KEY, task_id TEXT, provider_id TEXT NOT NULL,
  captcha_type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  params_json TEXT NOT NULL DEFAULT '{}', solution_json TEXT, solver_id TEXT,
  error TEXT, timeout_seconds REAL NOT NULL DEFAULT 90.0,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, resolved_at REAL,
  retry_count INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS resolution_cache (
  cache_key TEXT PRIMARY KEY, source_url TEXT NOT NULL, provider_id TEXT, item_id TEXT,
  metadata_json TEXT NOT NULL DEFAULT '{}', expires_at REAL, refresh_policy TEXT NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS collection_plans (
  id TEXT PRIMARY KEY, source_url TEXT NOT NULL, provider_id TEXT, page INTEGER NOT NULL DEFAULT 0,
  cursor TEXT, has_more INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'active',
  plan_json TEXT NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS crawl_nodes (
  crawl_id TEXT NOT NULL, node_id TEXT NOT NULL, parent_id TEXT, depth INTEGER NOT NULL DEFAULT 0,
  source_url TEXT NOT NULL, canonical_url TEXT NOT NULL, page INTEGER NOT NULL DEFAULT 0,
  cursor TEXT, folder_path TEXT NOT NULL DEFAULT '', package_path TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'discovered', outcome TEXT, node_json TEXT NOT NULL DEFAULT '{}',
  revision INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
  PRIMARY KEY(crawl_id, node_id), FOREIGN KEY(crawl_id) REFERENCES collection_plans(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS crawl_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, crawl_id TEXT NOT NULL, revision INTEGER NOT NULL,
  outcome TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL,
  FOREIGN KEY(crawl_id) REFERENCES collection_plans(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS provider_health_snapshots (
  provider_id TEXT PRIMARY KEY, success_rate REAL NOT NULL DEFAULT 0, total_attempts INTEGER NOT NULL DEFAULT 0,
  successes INTEGER NOT NULL DEFAULT 0, failure_categories_json TEXT NOT NULL DEFAULT '{}',
  last_known_version TEXT, quarantined INTEGER NOT NULL DEFAULT 0, last_error TEXT, checked_at REAL
);

CREATE TABLE IF NOT EXISTS api_idempotency (
  client_key TEXT NOT NULL, operation TEXT NOT NULL, request_hash TEXT NOT NULL,
  response_json TEXT NOT NULL, created_at REAL NOT NULL,
  PRIMARY KEY(client_key, operation)
);

CREATE TABLE IF NOT EXISTS workflow_jobs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, steps_json TEXT NOT NULL DEFAULT '[]',
  progress REAL NOT NULL DEFAULT 0, error TEXT, revision INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS workers (
  id TEXT PRIMARY KEY, protocol_version TEXT NOT NULL, capabilities_json TEXT NOT NULL DEFAULT '[]',
  state TEXT NOT NULL DEFAULT 'active', last_seen_at REAL NOT NULL, lease_id TEXT,
  metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS api_clients (
  id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, label TEXT NOT NULL,
  scopes_json TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, revoked_at REAL
);

CREATE TABLE IF NOT EXISTS host_concurrency_profiles (
  host TEXT PRIMARY KEY,
  verified_ceiling INTEGER NOT NULL DEFAULT 1,
  denied_at_ceiling INTEGER,
  cooldown_until REAL NOT NULL DEFAULT 0.0,
  last_probe_at REAL NOT NULL DEFAULT 0.0,
  rejection_reasons_json TEXT NOT NULL DEFAULT '[]',
  updated_at REAL NOT NULL
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_download_history_finished ON download_history(finished_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_archive_jobs_package_key ON archive_jobs(package_key) WHERE package_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_task_transitions_task_id ON task_transitions(task_id);

CREATE INDEX IF NOT EXISTS idx_diagnostic_logs_task_id ON diagnostic_logs(task_id);

CREATE INDEX IF NOT EXISTS idx_event_outbox_published ON event_outbox(published_at);

CREATE INDEX IF NOT EXISTS idx_event_outbox_task ON event_outbox(task_id);

CREATE INDEX IF NOT EXISTS idx_tasks_fingerprint_state ON tasks(source_fingerprint, state);

CREATE INDEX IF NOT EXISTS idx_tasks_queue ON tasks(queue_id, priority DESC, queue_order, created_at);

CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at);

CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);

CREATE INDEX IF NOT EXISTS idx_tasks_package_key ON tasks(package_key);

CREATE INDEX IF NOT EXISTS idx_link_grabber_created ON link_grabber(created_at);

CREATE INDEX IF NOT EXISTS idx_link_grabber_state ON link_grabber(state);

CREATE INDEX IF NOT EXISTS idx_diagnostic_logs_lookup ON diagnostic_logs(task_id, created_at);
