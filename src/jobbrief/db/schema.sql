-- JobBrief 정형 데이터 스키마 (docs/ARCHITECTURE.md 4장)

CREATE TABLE IF NOT EXISTS companies (
  corp_code TEXT PRIMARY KEY,
  corp_name TEXT,
  corp_name_eng TEXT,
  stock_code TEXT,
  ceo_nm TEXT,
  corp_cls TEXT,
  induty_code TEXT,
  est_dt TEXT,
  adres TEXT,
  hm_url TEXT,
  updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_companies_name ON companies(corp_name);

CREATE TABLE IF NOT EXISTS financial_statements (
  corp_code TEXT,
  bsns_year INTEGER,
  reprt_code TEXT,
  fs_div TEXT,            -- CFS(연결) / OFS(별도)
  sj_div TEXT,            -- BS, IS, CIS, CF, SCE
  account_id TEXT,
  account_nm TEXT,
  thstrm_amount INTEGER,
  currency TEXT,
  PRIMARY KEY (corp_code, bsns_year, reprt_code, fs_div, sj_div, account_id, account_nm)
);

CREATE TABLE IF NOT EXISTS disclosures (
  rcept_no TEXT PRIMARY KEY,
  corp_code TEXT,
  report_nm TEXT,
  rcept_dt TEXT,
  flr_nm TEXT,
  fetched_at TEXT
);
