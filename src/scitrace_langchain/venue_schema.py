"""Additive venue database schema in the workspace's consistently backed-up SQLite."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS venue_catalogs(
 id TEXT PRIMARY KEY, title TEXT NOT NULL, sha256 TEXT NOT NULL,
 provenance TEXT NOT NULL, created TEXT NOT NULL, entry_count INTEGER NOT NULL,
 active INTEGER NOT NULL DEFAULT 1, metadata TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS venues(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL,
 acronym TEXT NOT NULL DEFAULT '', publisher TEXT NOT NULL DEFAULT '',
 official_url TEXT NOT NULL DEFAULT '', bibliography_url TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_venue_name ON venues(kind,name_key);
CREATE TABLE IF NOT EXISTS venue_names(
 venue_id TEXT NOT NULL REFERENCES venues(id), catalog_id TEXT NOT NULL REFERENCES venue_catalogs(id),
 name TEXT NOT NULL, name_key TEXT NOT NULL,
 PRIMARY KEY(venue_id,catalog_id,name_key));
CREATE INDEX IF NOT EXISTS ix_venue_alias ON venue_names(name_key,catalog_id,venue_id);
CREATE TABLE IF NOT EXISTS venue_identifiers(
 venue_id TEXT NOT NULL REFERENCES venues(id), catalog_id TEXT NOT NULL REFERENCES venue_catalogs(id),
 scheme TEXT NOT NULL, value TEXT NOT NULL,
 PRIMARY KEY(venue_id,catalog_id,scheme,value));
CREATE INDEX IF NOT EXISTS ix_venue_identifier ON venue_identifiers(scheme,value,catalog_id,venue_id);
CREATE TABLE IF NOT EXISTS venue_ratings(
 catalog_id TEXT NOT NULL REFERENCES venue_catalogs(id), ordinal INTEGER NOT NULL,
 venue_id TEXT NOT NULL REFERENCES venues(id), scheme TEXT NOT NULL, rank TEXT NOT NULL,
 metric_year INTEGER NOT NULL, release_year INTEGER, category TEXT NOT NULL, category_key TEXT NOT NULL,
 payload TEXT NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(catalog_id,ordinal));
CREATE INDEX IF NOT EXISTS ix_venue_rating ON venue_ratings(venue_id,scheme,metric_year,category_key);
CREATE INDEX IF NOT EXISTS ix_venue_coverage ON venue_ratings(scheme,metric_year,category_key,catalog_id);
CREATE TABLE IF NOT EXISTS venue_papers(
 id TEXT PRIMARY KEY, doi TEXT NOT NULL, title TEXT NOT NULL, venue TEXT NOT NULL,
 publication_type TEXT NOT NULL, payload TEXT NOT NULL, sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_venue_paper_doi ON venue_papers(doi);
CREATE TABLE IF NOT EXISTS venue_checks(
 id TEXT PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES venue_papers(id),
 created TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS venue_search_checks(
 search_id TEXT NOT NULL, check_id TEXT NOT NULL REFERENCES venue_checks(id),
 PRIMARY KEY(search_id,check_id));
"""
