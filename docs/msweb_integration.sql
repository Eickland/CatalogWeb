-- Связь MassSpectrumWeb с CatalogWeb (вариант A поверх B).
-- Применить один раз к БД msweb (SQLite или PostgreSQL).
-- SQLite не поддерживает ADD COLUMN IF NOT EXISTS — проверьте, что колонок ещё нет.

ALTER TABLE spectra ADD COLUMN raw_run_id      TEXT;
ALTER TABLE spectra ADD COLUMN raw_fid_sha256  TEXT;
ALTER TABLE spectra ADD COLUMN raw_sample_id   TEXT;
ALTER TABLE spectra ADD COLUMN raw_node        TEXT DEFAULT 'home-pc';
ALTER TABLE spectra ADD COLUMN raw_path        TEXT;

CREATE INDEX IF NOT EXISTS ix_spectra_raw_run ON spectra(raw_run_id);
CREATE INDEX IF NOT EXISTS ix_spectra_raw_fid ON spectra(raw_fid_sha256);

-- Пример: связать загрузку с каталогом после ответа /api/upload
-- UPDATE spectra SET
--     raw_run_id = 'R-00026',
--     raw_fid_sha256 = '87e8a909e613df714e6a8e9ca97175db87471ef31768aa142734c728199021d4',
--     raw_sample_id = 'S-0005',
--     raw_path = 'D:\lab\Main_db\raw\R-00026__1LST3-Me_000001.d'
-- WHERE id = 412;

-- Проверка полноты: сколько загрузок уже связано с каталогом
-- SELECT COUNT(*) AS total,
--        SUM(CASE WHEN raw_run_id IS NOT NULL THEN 1 ELSE 0 END) AS linked
-- FROM spectra;
