-- PostgreSQL 15+：C 语言个性化教学系统的第一版业务数据模型。
-- 仅保存教学业务数据；模型权重、视频和导出文件应放对象存储。

CREATE TABLE IF NOT EXISTS students (
  student_id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  class_name TEXT NOT NULL DEFAULT '',
  student_group TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('student','teacher','admin')),
  password_hash TEXT NOT NULL, student_id TEXT REFERENCES students(student_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE(student_id)
);

CREATE TABLE IF NOT EXISTS exam_sessions (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'answer_sheet',
  owner_id TEXT,
  status TEXT NOT NULL CHECK (status IN ('grading','review_pending','diagnosed','rechecked')),
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ
);
-- 原有数据库同样需要归属字段，不能只修改首次建表定义。
ALTER TABLE exam_sessions ADD COLUMN IF NOT EXISTS owner_id TEXT;

CREATE TABLE IF NOT EXISTS grade_reports (
  id BIGSERIAL PRIMARY KEY,
  student_id TEXT NOT NULL REFERENCES students(student_id),
  session_id TEXT REFERENCES exam_sessions(id),
  created_at TIMESTAMPTZ NOT NULL,
  llm_available BOOLEAN NOT NULL DEFAULT false,
  report JSONB NOT NULL
);
-- 同秒可有不同答卷；重复迁移由来源账本识别，不能按时间吞掉真实作答。
ALTER TABLE grade_reports DROP CONSTRAINT IF EXISTS grade_reports_student_id_session_id_created_at_key;
CREATE INDEX IF NOT EXISTS grade_reports_student_idx ON grade_reports(student_id, created_at DESC);
CREATE INDEX IF NOT EXISTS grade_reports_session_idx ON grade_reports(session_id);

CREATE TABLE IF NOT EXISTS practice_records (
  id BIGSERIAL PRIMARY KEY,
  student_id TEXT NOT NULL REFERENCES students(student_id),
  question_id TEXT NOT NULL,
  kp_ids JSONB NOT NULL DEFAULT '[]',
  correct BOOLEAN NOT NULL,
  duration_sec NUMERIC(10,1) NOT NULL DEFAULT 0 CHECK(duration_sec >= 0),
  answered_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS practice_records_student_time_idx ON practice_records(student_id, answered_at DESC);
ALTER TABLE practice_records ADD COLUMN IF NOT EXISTS student_answer TEXT;
ALTER TABLE practice_records ADD COLUMN IF NOT EXISTS submission_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS practice_records_submission_uidx
  ON practice_records(student_id,submission_id) WHERE submission_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS mastery_snapshots (
  id BIGSERIAL PRIMARY KEY, student_id TEXT NOT NULL REFERENCES students(student_id),
  captured_at TIMESTAMPTZ NOT NULL, average_mastery NUMERIC(6,4) NOT NULL, per_kp JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS homeworks (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  question_ids JSONB NOT NULL,
  deadline TEXT NOT NULL DEFAULT '',
  target TEXT NOT NULL DEFAULT 'all',
  created_at TIMESTAMPTZ NOT NULL,
  payload JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS review_items (
  id TEXT PRIMARY KEY,
  student_id TEXT NOT NULL REFERENCES students(student_id),
  session_id TEXT REFERENCES exam_sessions(id),
  question_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','resolved')),
  payload JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL,
  decided_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS review_items_pending_idx ON review_items(status, created_at DESC);

CREATE TABLE IF NOT EXISTS json_migration_records (
  source_key TEXT PRIMARY KEY,
  source_kind TEXT NOT NULL,
  source_fingerprint TEXT NOT NULL,
  target_table TEXT NOT NULL,
  target_id TEXT NOT NULL,
  migrated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
