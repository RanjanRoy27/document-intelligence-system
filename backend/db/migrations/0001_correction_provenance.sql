ALTER TABLE invoice_corrections
    ADD COLUMN IF NOT EXISTS source TEXT;

UPDATE invoice_corrections
SET source = 'user_correction'
WHERE source IS NULL;

ALTER TABLE invoice_corrections
    ALTER COLUMN source SET DEFAULT 'user_correction',
    ALTER COLUMN source SET NOT NULL;
