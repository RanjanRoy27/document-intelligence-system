# Evaluation report

## Scope and method

Measured 2026-12-17 using model `gemini-3.5-flash-lite` and prompt
`invoice-extraction-v1`. The labeled set contains five synthetic invoice text
samples. Each sample was sent as already-extracted digital text in one explicit
live Gemini extraction request; the extractor's schema-repair retry, when used,
is included in elapsed time.

This is a small extraction smoke evaluation, not a representative production
benchmark. It does not measure OCR, PDF or spreadsheet processing, upload,
queueing, persistence, or end-to-end document latency. See the [dataset](../data/evaluation_dataset.json)
and complete [metrics](../data/evaluation_results/metrics.json).

## Results

| Metric | Measured result |
|---|---:|
| Documents with exactly one schema-valid invoice | 4 / 5 (80%) |
| Document failure rate | 1 / 5 (20%) |
| Core-field exact accuracy | 31 / 40 (77.5%) |
| Line-item exact-match rate | 4 / 5 (80%) |
| Entire-invoice exact-match rate | 3 / 5 (60%) |
| Mean extraction latency per document | 9.3908 s |
| Median extraction latency per document | 9.2849 s |
| 95th-percentile extraction latency | 14.5876 s |

Core-field accuracy was counted across all eight fields per sample; expected
`null` values count as correct only when the extractor returns `null`. Money is
compared numerically as `Decimal`; strings are compared after whitespace
normalization. A failed extraction counts as incorrect for every field in that
sample. The empirical p95 uses nearest-rank selection, so with five samples it
is the slowest observed sample.

| Core field | Exact matches |
|---|---:|
| Invoice number | 4 / 5 |
| Invoice date | 4 / 5 |
| Supplier | 4 / 5 |
| Customer | 4 / 5 |
| Subtotal | 4 / 5 |
| Tax | 3 / 5 |
| Total | 4 / 5 |
| Currency | 4 / 5 |

One sample (`missing-fields-stay-null`) failed to produce a schema-valid result
after the extractor's single repair retry. In another sample, the model supplied
zero tax even though the source did not state a tax value. These results show
that a structurally valid response and a complete invoice match are not
guaranteed, and missing values still require deterministic review/validation.

## Limitations

All five cases are synthetic, short, single-invoice text samples. The dataset is
too small to estimate production accuracy or reliability, and no confidence
interval is meaningful here. It contains no scanned images, spreadsheets,
multi-page invoices, corrupted documents, or realistic source-document
variation. The reported success rate is extractor-level only; it is not the
full-system document success rate.
